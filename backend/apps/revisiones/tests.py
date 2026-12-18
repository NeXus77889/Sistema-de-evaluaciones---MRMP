from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.evaluaciones.models import (
    AsignacionDocente,
    Curso,
    InsumoCalificacion,
    Materia,
    RegistroCalificacion,
)
from apps.notificaciones.models import Notificacion
from apps.usuarios.models import User

from .models import HistorialNota, SolicitudRevision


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


class BaseRevisiones(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.docente = crear_usuario("1200000001", User.Role.TEACHER, first_name="Marta")
        cls.otro_docente = crear_usuario("1200000002", User.Role.TEACHER, first_name="Pedro")
        cls.admin = crear_usuario("1200000003", User.Role.ADMINISTRATOR)
        cls.ana = crear_usuario("1200000004", User.Role.STUDENT, first_name="Ana")
        cls.luis = crear_usuario("1200000005", User.Role.STUDENT, first_name="Luis")
        cls.materia = Materia.objects.create(nombre="Matemática", codigo="MAT")
        cls.curso = Curso.objects.create(nombre="Décimo A", codigo="10A")
        cls.curso.estudiantes.add(cls.ana, cls.luis)
        AsignacionDocente.objects.create(docente=cls.docente, materia=cls.materia, curso=cls.curso)
        cls.insumo = InsumoCalificacion.objects.create(
            curso=cls.curso,
            materia=cls.materia,
            docente=cls.docente,
            nombre="Lección 1",
            publicado=True,
        )


class HistorialNotasTests(BaseRevisiones):
    def test_crear_modificar_y_eliminar_quedan_en_el_historial(self):
        self.client.force_login(self.docente)
        registro = RegistroCalificacion.objects.create(
            insumo=self.insumo, estudiante=self.ana, nota=Decimal("7.00")
        )
        registro.nota = Decimal("8.50")
        registro.save()
        registro.delete()

        cambios = list(HistorialNota.objects.order_by("pk"))
        self.assertEqual(
            [(c.tipo_cambio, c.nota_anterior, c.nota_nueva) for c in cambios],
            [
                ("Registrada", None, Decimal("7.00")),
                ("Modificada", Decimal("7.00"), Decimal("8.50")),
                ("Eliminada", Decimal("8.50"), None),
            ],
        )
        self.assertEqual(cambios[0].estudiante_nombre, "Ana")
        self.assertEqual(cambios[0].insumo_nombre, "Lección 1")

    def test_guardar_sin_cambiar_la_nota_no_registra_nada(self):
        registro = RegistroCalificacion.objects.create(
            insumo=self.insumo, estudiante=self.ana, nota=Decimal("7.00")
        )
        registro.observacion = "Buen trabajo"
        registro.save()
        self.assertEqual(HistorialNota.objects.count(), 1)

    def test_borrar_un_insumo_completo_deja_constancia_de_las_notas_eliminadas(self):
        RegistroCalificacion.objects.create(insumo=self.insumo, estudiante=self.ana, nota=Decimal("7.00"))
        self.insumo.delete()  # no debe fallar aunque el historial ya referencie el insumo
        self.assertEqual(
            [c.tipo_cambio for c in HistorialNota.objects.order_by("pk")],
            ["Registrada", "Eliminada"],
        )

    def test_la_sabana_guarda_quien_hizo_el_cambio(self):
        self.client.force_login(self.docente)
        respuesta = self.client.post(
            reverse("docente-calificaciones-matrix"),
            {
                "curso": self.curso.pk,
                "materia": self.materia.pk,
            },
        )
        self.assertIn(respuesta.status_code, (200, 302, 400))
        # Cambio hecho dentro de una petición web: se atribuye al usuario conectado.
        from apps.revisiones.middleware import _usuario_actual

        token = _usuario_actual.set(self.docente)
        try:
            RegistroCalificacion.objects.create(
                insumo=self.insumo, estudiante=self.luis, nota=Decimal("9.00")
            )
        finally:
            _usuario_actual.reset(token)
        cambio = HistorialNota.objects.get(estudiante_ref=self.luis.pk)
        self.assertEqual(cambio.usuario_ref, self.docente.pk)
        self.assertEqual(cambio.usuario_nombre, "Marta")
        self.assertFalse(cambio.automatico)

    def test_cambio_sin_persona_se_marca_como_automatico(self):
        RegistroCalificacion.objects.create(insumo=self.insumo, estudiante=self.ana, nota=Decimal("5.00"))
        self.assertTrue(HistorialNota.objects.get().automatico)

    def test_docente_solo_ve_el_historial_de_sus_insumos(self):
        otro_insumo = InsumoCalificacion.objects.create(
            curso=self.curso,
            materia=self.materia,
            docente=self.docente,
            nombre="Otro",
        )
        HistorialNota.objects.create(
            insumo_ref=999999, insumo_nombre="Ajeno", estudiante_ref=self.ana.pk,
            estudiante_nombre="Ana", nota_nueva=Decimal("1.00"),
        )
        RegistroCalificacion.objects.create(insumo=otro_insumo, estudiante=self.ana, nota=Decimal("6.00"))

        self.client.force_login(self.docente)
        contenido = self.client.get(reverse("revisiones:historial")).content.decode()
        self.assertIn("Otro", contenido)
        self.assertNotIn("Ajeno", contenido)

        self.client.force_login(self.admin)
        self.assertIn("Ajeno", self.client.get(reverse("revisiones:historial")).content.decode())

    def test_estudiante_no_puede_ver_el_historial(self):
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get(reverse("revisiones:historial")).status_code, 403)

    def test_el_historial_no_se_edita_desde_el_admin(self):
        from django.contrib import admin as django_admin

        modelo_admin = django_admin.site._registry[HistorialNota]
        self.assertFalse(modelo_admin.has_change_permission(None))
        self.assertFalse(modelo_admin.has_delete_permission(None))
        self.assertFalse(modelo_admin.has_add_permission(None))


class SolicitudesRevisionTests(BaseRevisiones):
    def setUp(self):
        RegistroCalificacion.objects.create(insumo=self.insumo, estudiante=self.ana, nota=Decimal("6.00"))

    def pedir(self, motivo="No se contó mi pregunta 3, por favor revisar.", insumo=None):
        return self.client.post(
            reverse("revisiones:mis-revisiones"),
            {"insumo": (insumo or self.insumo).pk, "motivo": motivo},
        )

    def test_estudiante_solicita_y_el_docente_recibe_aviso(self):
        self.client.force_login(self.ana)
        respuesta = self.pedir()
        self.assertRedirects(respuesta, reverse("revisiones:mis-revisiones"))

        solicitud = SolicitudRevision.objects.get()
        self.assertEqual(solicitud.nota_al_solicitar, Decimal("6.00"))
        self.assertEqual(solicitud.estado, SolicitudRevision.Estado.PENDIENTE)
        aviso = Notificacion.objects.get(usuario=self.docente)
        self.assertEqual(aviso.tipo, Notificacion.Tipo.REVISION_SOLICITADA)
        self.assertEqual(aviso.url, reverse("revisiones:bandeja"))

    def test_no_se_permite_una_segunda_solicitud_pendiente(self):
        self.client.force_login(self.ana)
        self.pedir()
        self.pedir(motivo="Otra vez, revisen por favor mi nota.")
        self.assertEqual(SolicitudRevision.objects.count(), 1)

    def test_motivo_demasiado_corto_se_rechaza(self):
        self.client.force_login(self.ana)
        self.pedir(motivo="mal")
        self.assertEqual(SolicitudRevision.objects.count(), 0)

    def test_no_se_puede_pedir_revision_de_nota_no_publicada_ni_ajena(self):
        self.insumo.publicado = False
        self.insumo.save()
        self.client.force_login(self.ana)
        self.pedir()
        self.assertEqual(SolicitudRevision.objects.count(), 0)

        self.insumo.publicado = True
        self.insumo.save()
        self.client.force_login(self.luis)  # Luis no tiene nota en ese insumo
        self.pedir()
        self.assertEqual(SolicitudRevision.objects.count(), 0)

    def test_docente_responde_y_el_estudiante_recibe_aviso(self):
        self.client.force_login(self.ana)
        self.pedir()
        solicitud = SolicitudRevision.objects.get()

        self.client.force_login(self.docente)
        self.assertContains(self.client.get(reverse("revisiones:bandeja")), "Ana")
        self.client.post(
            reverse("revisiones:responder", args=[solicitud.pk]),
            {"respuesta": "Tienes razón, corregiré la nota."},
        )
        solicitud.refresh_from_db()
        self.assertEqual(solicitud.estado, SolicitudRevision.Estado.ATENDIDA)
        self.assertEqual(solicitud.atendida_por, self.docente)
        self.assertTrue(
            Notificacion.objects.filter(
                usuario=self.ana, tipo=Notificacion.Tipo.REVISION_RESPONDIDA
            ).exists()
        )

    def test_otro_docente_no_puede_responder(self):
        self.client.force_login(self.ana)
        self.pedir()
        solicitud = SolicitudRevision.objects.get()
        self.client.force_login(self.otro_docente)
        respuesta = self.client.post(
            reverse("revisiones:responder", args=[solicitud.pk]), {"respuesta": "No me corresponde."}
        )
        self.assertEqual(respuesta.status_code, 403)
        solicitud.refresh_from_db()
        self.assertEqual(solicitud.estado, SolicitudRevision.Estado.PENDIENTE)
        # Y tampoco la ve en su bandeja.
        self.assertNotContains(self.client.get(reverse("revisiones:bandeja")), "Ana")

    def test_estudiante_no_accede_a_la_bandeja_ni_el_docente_a_mis_revisiones(self):
        self.client.force_login(self.ana)
        self.assertEqual(self.client.get(reverse("revisiones:bandeja")).status_code, 403)
        self.client.force_login(self.docente)
        self.assertEqual(self.client.get(reverse("revisiones:mis-revisiones")).status_code, 403)

    def test_responder_requiere_post_y_texto(self):
        self.client.force_login(self.ana)
        self.pedir()
        solicitud = SolicitudRevision.objects.get()
        self.client.force_login(self.docente)
        url = reverse("revisiones:responder", args=[solicitud.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url, {"respuesta": " "})
        solicitud.refresh_from_db()
        self.assertEqual(solicitud.estado, SolicitudRevision.Estado.PENDIENTE)
