from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.evaluaciones.models import InsumoCalificacion, RegistroCalificacion
from apps.notificaciones.models import Notificacion
from apps.notificaciones.services import notificar
from apps.usuarios.models import User

from .models import HistorialNota, SolicitudRevision

MOTIVO_MIN = 10
MOTIVO_MAX = 1000
RESPUESTA_MIN = 3
RESPUESTA_MAX = 1000


def _es_personal(user):
    """Docente, administrador o superusuario (quienes gestionan calificaciones)."""
    return user.is_authenticated and (
        user.rol in (User.Role.TEACHER, User.Role.ADMINISTRATOR) or user.is_superuser
    )


def _ve_todo(user):
    return user.is_superuser or user.rol == User.Role.ADMINISTRATOR


def _exigir_personal(user):
    if not _es_personal(user):
        raise PermissionDenied("Acceso restringido a docentes y administradores.")


def _nombre(usuario):
    return usuario.get_full_name() or usuario.username


# --- Historial de notas ------------------------------------------------------


@login_required
def historial_notas(request):
    _exigir_personal(request.user)
    cambios = HistorialNota.objects.all()
    if not _ve_todo(request.user):
        # El docente solo ve los cambios de sus propios insumos.
        propios = InsumoCalificacion.objects.filter(docente=request.user).values("pk")
        cambios = cambios.filter(insumo_ref__in=propios)

    q = request.GET.get("q", "").strip()
    if q:
        cambios = cambios.filter(
            Q(estudiante_nombre__icontains=q) | Q(insumo_nombre__icontains=q)
        )
    pagina = Paginator(cambios, 50).get_page(request.GET.get("page"))
    return render(request, "revisiones/historial.html", {"pagina": pagina, "q": q})


# --- Estudiante: pedir revisión ----------------------------------------------


@login_required
def mis_revisiones(request):
    user = request.user
    if user.rol != User.Role.STUDENT:
        raise PermissionDenied("Acceso exclusivo para estudiantes.")

    # Solo se puede pedir revisión de notas ya publicadas por el docente.
    registros = list(
        RegistroCalificacion.objects.filter(estudiante=user, insumo__publicado=True)
        .select_related("insumo", "insumo__materia", "insumo__curso")
        .order_by("insumo__materia__nombre", "insumo__trimestre", "insumo__parcial", "insumo__nombre")
    )
    pendientes = set(
        SolicitudRevision.objects.filter(
            estudiante=user, estado=SolicitudRevision.Estado.PENDIENTE
        ).values_list("insumo_id", flat=True)
    )

    if request.method == "POST":
        motivo = request.POST.get("motivo", "").strip()
        try:
            insumo_id = int(request.POST.get("insumo", ""))
        except ValueError:
            insumo_id = None
        registro = next((r for r in registros if r.insumo_id == insumo_id), None)

        if registro is None:
            messages.error(request, "Elige una calificación publicada de tus materias.")
        elif registro.insumo_id in pendientes:
            messages.error(request, "Ya tienes una solicitud pendiente para esa calificación.")
        elif not (MOTIVO_MIN <= len(motivo) <= MOTIVO_MAX):
            messages.error(
                request,
                f"Explica el motivo con entre {MOTIVO_MIN} y {MOTIVO_MAX} caracteres.",
            )
        else:
            insumo = registro.insumo
            with transaction.atomic():
                SolicitudRevision.objects.create(
                    estudiante=user,
                    insumo=insumo,
                    nota_al_solicitar=registro.nota,
                    motivo=motivo,
                )
            notificar(
                [insumo.docente],
                Notificacion.Tipo.REVISION_SOLICITADA,
                f"Solicitud de revisión: {_nombre(user)}",
                f"{insumo.nombre} ({insumo.materia.nombre}) · nota {registro.nota}. {motivo[:150]}",
                reverse("revisiones:bandeja"),
            )
            messages.success(request, "Tu solicitud fue enviada al docente.")
            return redirect("revisiones:mis-revisiones")

    solicitudes = SolicitudRevision.objects.filter(estudiante=user).select_related(
        "insumo", "insumo__materia", "atendida_por"
    )
    return render(
        request,
        "revisiones/mis_revisiones.html",
        {
            "registros": [r for r in registros if r.insumo_id not in pendientes],
            "solicitudes": solicitudes,
            "motivo_min": MOTIVO_MIN,
            "motivo_max": MOTIVO_MAX,
        },
    )


# --- Docente / administrador: bandeja y respuesta ------------------------------


@login_required
def bandeja_revisiones(request):
    _exigir_personal(request.user)
    solicitudes = SolicitudRevision.objects.select_related(
        "estudiante", "insumo", "insumo__materia", "insumo__curso", "atendida_por"
    )
    if not _ve_todo(request.user):
        solicitudes = solicitudes.filter(insumo__docente=request.user)
    pagina = Paginator(solicitudes, 30).get_page(request.GET.get("page"))
    return render(
        request,
        "revisiones/bandeja.html",
        {"pagina": pagina, "respuesta_max": RESPUESTA_MAX},
    )


@login_required
@require_POST
def responder_revision(request, solicitud_id):
    _exigir_personal(request.user)
    solicitud = get_object_or_404(
        SolicitudRevision.objects.select_related("insumo", "insumo__materia", "estudiante"),
        pk=solicitud_id,
    )
    if not _ve_todo(request.user) and solicitud.insumo.docente_id != request.user.pk:
        raise PermissionDenied("Esta solicitud corresponde a otro docente.")
    if solicitud.estado != SolicitudRevision.Estado.PENDIENTE:
        messages.info(request, "Esa solicitud ya fue atendida.")
        return redirect("revisiones:bandeja")

    respuesta = request.POST.get("respuesta", "").strip()
    if not (RESPUESTA_MIN <= len(respuesta) <= RESPUESTA_MAX):
        messages.error(request, "Escribe una respuesta para el estudiante.")
        return redirect("revisiones:bandeja")

    solicitud.estado = SolicitudRevision.Estado.ATENDIDA
    solicitud.respuesta = respuesta
    solicitud.atendida_por = request.user
    solicitud.atendida_en = timezone.now()
    solicitud.save(update_fields=["estado", "respuesta", "atendida_por", "atendida_en"])

    notificar(
        [solicitud.estudiante],
        Notificacion.Tipo.REVISION_RESPONDIDA,
        f"Respondieron tu revisión: {solicitud.insumo.nombre}",
        respuesta[:200],
        reverse("revisiones:mis-revisiones"),
    )
    messages.success(request, "Respuesta enviada al estudiante.")
    return redirect("revisiones:bandeja")
