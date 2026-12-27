"""Avisos automáticos del sistema.

Se enganchan a los modelos existentes con señales para no tocar la lógica de
tareas, calificaciones y proctoring. Todos pasan por ``notificar``, que nunca
lanza excepciones.
"""

from django.db.models import Q
from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver
from django.urls import reverse
from django.utils import timezone

from apps.evaluaciones.models import EntregaTarea, Exam, Tarea
from apps.intentos.models import NON_STRIKE_KINDS, Incident, strike_incidents
from apps.usuarios.models import User

from .models import Notificacion
from .services import notificar

LIMITE_INCIDENCIAS = 3


# --- Tareas ------------------------------------------------------------------


@receiver(post_save, sender=Tarea)
def avisar_tarea_nueva(sender, instance, created, raw=False, **kwargs):
    if raw or not created or not instance.activo:
        return
    estudiantes = instance.curso.estudiantes.filter(is_active=True)
    fecha = timezone.localtime(instance.fecha_entrega).strftime("%d/%m/%Y %H:%M")
    notificar(
        estudiantes,
        Notificacion.Tipo.TAREA_NUEVA,
        f"Nueva tarea: {instance.titulo}",
        f"{instance.materia.nombre} · Entrega hasta el {fecha}.",
        reverse("estudiante-tarea-entrega", args=[instance.pk]),
    )


@receiver(pre_save, sender=EntregaTarea)
def recordar_estado_entrega(sender, instance, raw=False, **kwargs):
    instance._notif_prev = None
    if raw or not instance.pk:
        return
    instance._notif_prev = (
        EntregaTarea.objects.filter(pk=instance.pk).values("calificacion", "archivo").first()
    )


@receiver(post_save, sender=EntregaTarea)
def avisar_entrega_y_calificacion(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    prev = getattr(instance, "_notif_prev", None)
    tarea = instance.tarea

    # El estudiante entregó (o cambió) su archivo -> avisa al docente.
    archivo = instance.archivo.name if instance.archivo else ""
    archivo_previo = (prev or {}).get("archivo") or ""
    if archivo and archivo != archivo_previo and instance.estado in (
        EntregaTarea.ESTADO_ENTREGADO,
        EntregaTarea.ESTADO_ATRASADO,
    ):
        atrasada = " (fuera de plazo)" if instance.estado == EntregaTarea.ESTADO_ATRASADO else ""
        notificar(
            [tarea.docente],
            Notificacion.Tipo.TAREA_ENTREGADA,
            f"Nueva entrega: {tarea.titulo}",
            f"{instance.estudiante} entregó la tarea{atrasada}.",
            reverse("docente-tarea-detalle", args=[tarea.pk]),
            clave=f"entrega-{instance.pk}-{archivo}",
        )

    # El docente calificó (o cambió la nota) -> avisa al estudiante.
    if instance.calificacion is not None:
        nota_previa = (prev or {}).get("calificacion")
        if prev is None or nota_previa != instance.calificacion:
            avisar_tarea_calificada(instance)


def avisar_tarea_calificada(entrega):
    tarea = entrega.tarea
    nota = f"{entrega.calificacion:.2f}"
    notificar(
        [entrega.estudiante],
        Notificacion.Tipo.TAREA_CALIFICADA,
        f"Tarea calificada: {tarea.titulo}",
        f"Tu nota es {nota} sobre {tarea.nota_maxima}.",
        reverse("estudiante-tarea-entrega", args=[tarea.pk]),
        clave=f"calificacion-{entrega.pk}-{nota}",
    )


# --- Evaluaciones ------------------------------------------------------------


@receiver(pre_save, sender=Exam)
def recordar_estado_evaluacion(sender, instance, raw=False, **kwargs):
    instance._notif_prev = None
    if raw or not instance.pk:
        return
    instance._notif_prev = (
        Exam.objects.filter(pk=instance.pk).values("aprobada", "published").first()
    )


def _estudiantes_de_evaluacion(exam):
    ids = set(exam.students.values_list("pk", flat=True))
    if exam.curso_id:
        ids.update(exam.curso.estudiantes.values_list("pk", flat=True))
    for curso in exam.cursos.all():
        ids.update(curso.estudiantes.values_list("pk", flat=True))
    return User.objects.filter(pk__in=ids, is_active=True, rol=User.Role.STUDENT)


@receiver(post_save, sender=Exam)
def avisar_aprobacion_evaluacion(sender, instance, created, raw=False, **kwargs):
    prev = getattr(instance, "_notif_prev", None)
    if raw or created or prev is None:
        return

    if instance.aprobada and not prev["aprobada"]:
        notificar(
            [instance.teacher],
            Notificacion.Tipo.EVALUACION_APROBADA,
            f"Evaluación aprobada: {instance.title}",
            "El administrador aprobó tu evaluación.",
            reverse("exam-results", args=[instance.pk]),
        )

    ya_estaba_disponible = prev["aprobada"] and prev["published"]
    if instance.aprobada and instance.published and not ya_estaba_disponible:
        desde = timezone.localtime(instance.available_from).strftime("%d/%m/%Y %H:%M")
        notificar(
            _estudiantes_de_evaluacion(instance),
            Notificacion.Tipo.EVALUACION_DISPONIBLE,
            f"Nueva evaluación: {instance.title}",
            f"Disponible desde el {desde}. Duración: {instance.duration_minutes} minutos.",
            reverse("exam-launch", args=[instance.pk]),
        )


@receiver(post_save, sender=Incident)
def avisar_retiro_por_incidencias(sender, instance, created, raw=False, **kwargs):
    if raw or not created or instance.kind in NON_STRIKE_KINDS:
        return
    attempt = instance.attempt
    if strike_incidents(attempt).count() < LIMITE_INCIDENCIAS:
        return
    exam = attempt.exam
    administradores = User.objects.filter(is_active=True).filter(
        Q(rol=User.Role.ADMINISTRATOR) | Q(is_superuser=True)
    )
    notificar(
        [exam.teacher, *administradores],
        Notificacion.Tipo.EVALUACION_RETIRO,
        f"Estudiante retirado: {attempt.student}",
        f"{attempt.student} acumuló {LIMITE_INCIDENCIAS} incidencias en «{exam.title}» y fue retirado.",
        reverse("exam-results", args=[exam.pk]),
        clave=f"retiro-{attempt.pk}",
    )
