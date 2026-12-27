from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.evaluaciones.models import (
    AsignacionDocente, Curso, EntregaTarea, Materia, RegistroCalificacion, Tarea,
)
from apps.notificaciones.models import Notificacion
from apps.usuarios.models import User


@override_settings(STORAGES={
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
})
class NotasYTareasTests(TestCase):
    def setUp(self):
        def usuario(nombre, rol):
            return User.objects.create_user(
                username=nombre, email=f"{nombre}@x.ec", password="x", rol=rol,
                debe_cambiar_password=False,
            )

        self.docente = usuario("doc", User.Role.TEACHER)
        self.alumno = usuario("alu", User.Role.STUDENT)
        self.curso = Curso.objects.create(nombre="2 BGU Informática", codigo="2INF")
        self.curso.estudiantes.add(self.alumno)
        self.materia = Materia.objects.create(nombre="Filosofía")
        self.asignacion = AsignacionDocente.objects.create(
            docente=self.docente, curso=self.curso, materia=self.materia
        )
        self.tarea = Tarea.objects.create(
            curso=self.curso, materia=self.materia, docente=self.docente, titulo="Ensayo",
            fecha_entrega=timezone.now() + timedelta(days=2), nota_maxima=Decimal("20"),
        )

    def _calificar(self, nota="15"):
        return EntregaTarea.objects.create(
            tarea=self.tarea, estudiante=self.alumno, calificacion=Decimal(nota)
        )

    def _matriz(self):
        return (
            reverse("docente-calificaciones-matrix")
            + f"?curso={self.curso.pk}&materia={self.materia.pk}&trimestre=1&parcial=1"
        )

    def _entregar(self):
        self.client.force_login(self.alumno)
        return self.client.post(
            reverse("estudiante-tarea-entrega", args=[self.tarea.pk]),
            {"archivo": SimpleUploadedFile("t.txt", b"hola")},
        )

    def test_borrar_nota_en_sabana_no_reaparece(self):
        entrega = self._calificar()
        self.client.force_login(self.docente)
        self.client.post(self._matriz(), {
            "action": "save_single_grade", "insumo_id": self.tarea.insumo.pk,
            "estudiante_id": self.alumno.pk, "nota": "",
        })
        self.client.get(self._matriz())
        entrega.refresh_from_db()
        self.assertIsNone(entrega.calificacion)
        self.assertFalse(RegistroCalificacion.objects.filter(insumo=self.tarea.insumo).exists())

    def test_notas_ocultas_siguen_ocultas_al_entregar(self):
        insumo = self.tarea.insumo
        insumo.publicado = False
        insumo.save()
        self._entregar()
        insumo.refresh_from_db()
        self.assertFalse(insumo.publicado)

    def test_entrega_calificada_no_se_reemplaza(self):
        self._calificar()
        self._entregar()
        self.assertFalse(EntregaTarea.objects.get().archivo)

    def test_abrir_la_tarea_no_crea_entrega(self):
        self.client.force_login(self.alumno)
        url = reverse("estudiante-tarea-entrega", args=[self.tarea.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertFalse(EntregaTarea.objects.exists())

    def test_nota_desde_sabana_avisa_al_estudiante(self):
        self._calificar("10")
        self.client.force_login(self.docente)
        self.client.post(self._matriz(), {
            "action": "save_single_grade", "insumo_id": self.tarea.insumo.pk,
            "estudiante_id": self.alumno.pk, "nota": "9",
        })
        self.assertTrue(Notificacion.objects.filter(
            usuario=self.alumno, mensaje__startswith="Tu nota es 18.00"
        ).exists())

    def test_nota_maxima_no_baja_de_lo_calificado(self):
        self._calificar()
        self.tarea.nota_maxima = Decimal("10")
        with self.assertRaises(ValidationError):
            self.tarea.save()

    def test_sin_asignacion_activa_no_califica(self):
        self.asignacion.activo = False
        self.asignacion.save()
        self.client.force_login(self.docente)
        self.client.post(reverse("docente-tarea-detalle", args=[self.tarea.pk]), {
            "calificar_estudiante_id": self.alumno.pk, "calificacion": "12",
        })
        self.assertFalse(EntregaTarea.objects.filter(calificacion__isnull=False).exists())

    def test_filtro_y_por_calificar_en_gestor(self):
        self._entregar()
        self.client.force_login(self.docente)
        html = self.client.get(
            reverse("docente-tareas-list") + f"?curso={self.curso.pk}&por_calificar=1"
        ).content.decode()
        self.assertIn("1 por calificar", html)
        self.assertIn(f'value="{self.curso.pk}" selected', html)
