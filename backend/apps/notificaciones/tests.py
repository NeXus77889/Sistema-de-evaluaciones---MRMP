import tempfile
from datetime import timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.evaluaciones.models import AsignacionDocente, Curso, EntregaTarea, Exam, Materia, Tarea
from apps.intentos.models import Attempt, Incident
from apps.usuarios.models import User

from .models import Notificacion
from .services import notificar

MEDIA_TEMPORAL = tempfile.mkdtemp()


def crear_usuario(cedula, rol, **extra):
    return User.objects.create_user(
        username=cedula,
        identification=cedula,
        email=f"{cedula}@colegio.test",
        password="clave-segura-123",
        rol=rol,
        debe_cambiar_password=False,
        **extra,
    )


@override_settings(MEDIA_ROOT=MEDIA_TEMPORAL)
class NotificacionesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.docente = crear_usuario("1100000001", User.Role.TEACHER)
        cls.admin = crear_usuario("1100000002", User.Role.ADMINISTRATOR)
        cls.ana = crear_usuario("1100000003", User.Role.STUDENT, first_name="Ana")
        cls.luis = crear_usuario("1100000004", User.Role.STUDENT, first_name="Luis")
        cls.materia = Materia.objects.create(nombre="Matemática", codigo="MAT")
        cls.curso = Curso.objects.create(nombre="Décimo A", codigo="10A")
        cls.curso.estudiantes.add(cls.ana, cls.luis)
        AsignacionDocente.objects.create(docente=cls.docente, materia=cls.materia, curso=cls.curso)

    def crear_tarea(self):
        return Tarea.objects.create(
            curso=self.curso,
            materia=self.materia,
            docente=self.docente,
            titulo="Ejercicios de álgebra",
            fecha_entrega=timezone.now() + timedelta(days=3),
        )

    def test_tarea_nueva_avisa_a_los_estudiantes_del_curso(self):
        tarea = self.crear_tarea()
        for estudiante in (self.ana, self.luis):
            aviso = Notificacion.objects.get(usuario=estudiante, tipo=Notificacion.Tipo.TAREA_NUEVA)
            self.assertIn("álgebra", aviso.titulo)
            self.assertEqual(aviso.url, reverse("estudiante-tarea-entrega", args=[tarea.pk]))
        self.assertFalse(Notificacion.objects.filter(usuario=self.docente).exists())

    def test_entrega_avisa_al_docente_y_calificar_avisa_al_estudiante(self):
        tarea = self.crear_tarea()
        entrega = EntregaTarea(tarea=tarea, estudiante=self.ana)
        entrega.archivo = SimpleUploadedFile("tarea.pdf", b"%PDF-1.4 prueba")
        entrega.save()

        aviso_docente = Notificacion.objects.get(usuario=self.docente)
        self.assertEqual(aviso_docente.tipo, Notificacion.Tipo.TAREA_ENTREGADA)
        self.assertIn("Ana", aviso_docente.mensaje)

        # Guardar de nuevo sin cambiar archivo ni nota no genera avisos nuevos.
        entrega.comentario = "Listo profe"
        entrega.save()
        self.assertEqual(Notificacion.objects.filter(usuario=self.docente).count(), 1)
        self.assertFalse(
            Notificacion.objects.filter(usuario=self.ana, tipo=Notificacion.Tipo.TAREA_CALIFICADA).exists()
        )

        entrega.calificacion = Decimal("9.50")
        entrega.save()
        aviso_alumna = Notificacion.objects.get(usuario=self.ana, tipo=Notificacion.Tipo.TAREA_CALIFICADA)
        self.assertIn("9.50", aviso_alumna.mensaje)

        # Reguardar la misma nota no repite el aviso.
        entrega.save()
        self.assertEqual(
            Notificacion.objects.filter(usuario=self.ana, tipo=Notificacion.Tipo.TAREA_CALIFICADA).count(), 1
        )

    def crear_evaluacion(self):
        return Exam.objects.create(
            teacher=self.docente,
            materia=self.materia,
            curso=self.curso,
            title="Quiz de fracciones",
            duration_minutes=30,
            available_from=timezone.now(),
            published=True,
        )

    def test_aprobar_evaluacion_avisa_al_docente_y_a_los_estudiantes(self):
        exam = self.crear_evaluacion()
        self.assertEqual(Notificacion.objects.count(), 0)

        exam.aprobada = True
        exam.save(update_fields=["aprobada", "updated_at"])

        self.assertTrue(
            Notificacion.objects.filter(
                usuario=self.docente, tipo=Notificacion.Tipo.EVALUACION_APROBADA
            ).exists()
        )
        for estudiante in (self.ana, self.luis):
            self.assertTrue(
                Notificacion.objects.filter(
                    usuario=estudiante, tipo=Notificacion.Tipo.EVALUACION_DISPONIBLE
                ).exists()
            )

    def test_evaluacion_sin_publicar_no_avisa_a_estudiantes(self):
        exam = self.crear_evaluacion()
        exam.published = False
        exam.save()
        exam.aprobada = True
        exam.save()
        self.assertFalse(
            Notificacion.objects.filter(tipo=Notificacion.Tipo.EVALUACION_DISPONIBLE).exists()
        )

    def test_tres_incidencias_avisan_una_sola_vez_a_docente_y_administrador(self):
        exam = self.crear_evaluacion()
        intento = Attempt.objects.create(exam=exam, student=self.ana, started_at=timezone.now())
        for _ in range(2):
            Incident.objects.create(
                attempt=intento, kind=Incident.Kind.TAB_HIDDEN, description="x", severity="high"
            )
        self.assertFalse(Notificacion.objects.filter(tipo=Notificacion.Tipo.EVALUACION_RETIRO).exists())

        for _ in range(2):
            Incident.objects.create(
                attempt=intento, kind=Incident.Kind.WINDOW_BLUR, description="x", severity="high"
            )
        avisos = Notificacion.objects.filter(tipo=Notificacion.Tipo.EVALUACION_RETIRO)
        self.assertEqual(avisos.count(), 2)
        self.assertEqual({a.usuario_id for a in avisos}, {self.docente.pk, self.admin.pk})

    def test_incidencias_automaticas_no_cuentan_para_el_retiro(self):
        exam = self.crear_evaluacion()
        intento = Attempt.objects.create(exam=exam, student=self.ana, started_at=timezone.now())
        for _ in range(4):
            Incident.objects.create(
                attempt=intento, kind=Incident.Kind.FACE_MISSING, description="x", severity="low"
            )
        self.assertFalse(Notificacion.objects.filter(tipo=Notificacion.Tipo.EVALUACION_RETIRO).exists())

    def test_notificar_no_duplica_con_la_misma_clave_y_ignora_inactivos(self):
        self.luis.is_active = False
        self.luis.save()
        creadas = notificar([self.ana, self.luis], Notificacion.Tipo.GENERAL, "Hola", clave="k1")
        self.assertEqual(creadas, 1)
        self.assertEqual(notificar([self.ana], Notificacion.Tipo.GENERAL, "Hola", clave="k1"), 0)

    def test_lista_abrir_y_marcar_todas(self):
        propia = Notificacion.objects.create(
            usuario=self.ana, titulo="Aviso propio", url=reverse("estudiante-tareas-list")
        )
        ajena = Notificacion.objects.create(usuario=self.luis, titulo="Aviso ajeno")
        self.client.force_login(self.ana)

        respuesta = self.client.get(reverse("notificaciones:lista"))
        self.assertContains(respuesta, "Aviso propio")
        self.assertNotContains(respuesta, "Aviso ajeno")

        # Otro usuario no puede abrir mi aviso, ni yo el suyo.
        self.assertEqual(
            self.client.post(reverse("notificaciones:abrir", args=[ajena.pk])).status_code, 404
        )
        # Abrir requiere POST.
        self.assertEqual(
            self.client.get(reverse("notificaciones:abrir", args=[propia.pk])).status_code, 405
        )

        respuesta = self.client.post(reverse("notificaciones:abrir", args=[propia.pk]))
        self.assertRedirects(respuesta, reverse("estudiante-tareas-list"), fetch_redirect_response=False)
        propia.refresh_from_db()
        self.assertTrue(propia.leida)

        otra = Notificacion.objects.create(usuario=self.ana, titulo="Otra")
        self.client.post(reverse("notificaciones:marcar-todas"))
        otra.refresh_from_db()
        ajena.refresh_from_db()
        self.assertTrue(otra.leida)
        self.assertFalse(ajena.leida)

    def test_abrir_no_redirige_a_sitios_externos(self):
        aviso = Notificacion.objects.create(
            usuario=self.ana, titulo="Peligroso", url="https://sitio-malicioso.example/robar"
        )
        self.client.force_login(self.ana)
        respuesta = self.client.post(reverse("notificaciones:abrir", args=[aviso.pk]))
        self.assertRedirects(respuesta, reverse("notificaciones:lista"), fetch_redirect_response=False)

    def test_contador_en_el_menu(self):
        Notificacion.objects.create(usuario=self.ana, titulo="Uno")
        Notificacion.objects.create(usuario=self.ana, titulo="Dos", leida=True)
        self.client.force_login(self.ana)
        respuesta = self.client.get(reverse("notificaciones:lista"))
        self.assertEqual(respuesta.context["notificaciones_no_leidas"], 1)

    def test_requiere_iniciar_sesion(self):
        respuesta = self.client.get(reverse("notificaciones:lista"))
        self.assertEqual(respuesta.status_code, 302)
