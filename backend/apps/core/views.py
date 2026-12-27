import json
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.cache import cache
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, LogoutView
from django.contrib.auth.views import PasswordChangeView
from django.core.exceptions import ValidationError
from django.db.models import Prefetch, Q
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.crypto import get_random_string, salted_hmac
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from apps.evaluaciones.forms import ExamForm
from apps.evaluaciones.academic import (
    DASHBOARD_LEVEL_LABELS,
    course_level,
    course_sort_key,
    group_items_by_level,
)
from apps.evaluaciones.docx_import import DocxImportError, parse_docx_questions
from apps.evaluaciones.models import (
    ControlParcial,
    Curso,
    EntregaTarea,
    Exam,
    InsumoCalificacion,
    Materia,
    Option,
    Question,
    RegistroCalificacion,
    Tarea,
)
from apps.mensajeria.models import Mensaje
from apps.intentos.models import Attempt, Incident, IncidentReview
from apps.core.models import TicketAtencion
from apps.notificaciones.models import Notificacion
from apps.notificaciones.services import notificar
from apps.usuarios.models import User, clave_alfabetica


LOGIN_MAX_FAILURES = 5
LOGIN_LOCK_SECONDS = 15 * 60
# En el colegio todos los estudiantes salen por la misma IP pública: el límite por red
# debe tolerar los errores de un curso entero sin bloquearlo.
LOGIN_MAX_IP_FAILURES = 150


def _login_keys(request, username):
    ip = request.META.get("REMOTE_ADDR", "")
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    parts = [p.strip() for p in forwarded.split(",") if p.strip()]
    if parts:
        ip = parts[-3] if len(parts) >= 3 else parts[0]
    username = (username or "").strip().lower()[:150]
    return f"login-fail-user:{username}", f"login-fail-ip:{ip}"


class SignInView(LoginView):
    """Inicio de sesión con bloqueo temporal tras varios intentos fallidos.

    La contraseña inicial es la cédula, así que sin este límite una cuenta se podía
    adivinar por fuerza bruta.
    """

    template_name = "auth/login.html"
    redirect_authenticated_user = True

    def post(self, request, *args, **kwargs):
        user_key, ip_key = _login_keys(request, request.POST.get("username"))
        if cache.get(user_key, 0) >= LOGIN_MAX_FAILURES or cache.get(ip_key, 0) >= LOGIN_MAX_IP_FAILURES:
            form = self.get_form()
            form.add_error(None, "Demasiados intentos fallidos. Espera 15 minutos o contacta a secretaría.")
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        user_key, ip_key = _login_keys(self.request, self.request.POST.get("username"))
        for key in (user_key, ip_key):
            cache.add(key, 0, LOGIN_LOCK_SECONDS)
            try:
                cache.incr(key)
            except ValueError:
                cache.set(key, 1, LOGIN_LOCK_SECONDS)
        return super().form_invalid(form)

    def form_valid(self, form):
        user_key, _ip_key = _login_keys(self.request, self.request.POST.get("username"))
        cache.delete(user_key)
        return super().form_valid(form)


class SignOutView(LogoutView):
    http_method_names = ["post", "options"]


class AccountPasswordChangeView(PasswordChangeView):
    template_name = "auth/password_change.html"
    success_url = reverse_lazy("dashboard")

    def form_valid(self, form):
        response = super().form_valid(form)
        self.request.user.debe_cambiar_password = False
        self.request.user.save(update_fields=["debe_cambiar_password"])
        update_session_auth_hash(self.request, self.request.user)
        messages.success(self.request, "La contraseña se actualizó correctamente.")
        return response


def _is_secretary(user):
    return user.is_authenticated and (
        user.rol == User.Role.ADMINISTRATOR or user.is_staff or user.is_superuser
    )


def _teacher_incident_groups(teacher):
    incidents = list(
        Incident.objects.filter(
            attempt__exam__teacher=teacher,
        ).exclude(reviews__reviewer=teacher)
        .select_related("attempt__student", "attempt__exam__curso")
        .prefetch_related("attempt__student__cursos", "attempt__exam__cursos")
        .order_by("-occurred_at", "-pk")
    )
    ticket_codes = [
        f"SEC-PROCTOR-{incident.attempt_id}-{incident.pk}"
        for incident in incidents
        if incident.kind in {
            Incident.Kind.CAMERA_LOST,
            Incident.Kind.MICROPHONE_LOST,
            Incident.Kind.CAMERA_MUTED,
            Incident.Kind.MICROPHONE_MUTED,
            Incident.Kind.DEVICE_DISABLED,
        }
    ]
    ticket_states = dict(
        TicketAtencion.objects.filter(
            tipo=TicketAtencion.Tipo.PROCTOR,
            codigo__in=ticket_codes,
        ).values_list("codigo", "estado")
    )
    grouped = {}
    for incident in incidents:
        attempt = incident.attempt
        exam = attempt.exam
        courses = list(exam.cursos.all())
        if exam.curso_id and all(course.pk != exam.curso_id for course in courses):
            courses.append(exam.curso)
        enrolled_course_ids = {course.pk for course in attempt.student.cursos.all()}
        matched_courses = [course for course in courses if course.pk in enrolled_course_ids]
        if not matched_courses:
            matched_courses = courses[:1]
        if not matched_courses:
            matched_courses = [None]
        matched_courses = [
            min((course for course in matched_courses if course), key=course_sort_key)
            if any(matched_courses)
            else None
        ]

        ticket_code = f"SEC-PROCTOR-{attempt.pk}-{incident.pk}"
        incident.ticket_code = (
            ticket_code
            if incident.kind in {
                Incident.Kind.CAMERA_LOST,
                Incident.Kind.MICROPHONE_LOST,
                Incident.Kind.CAMERA_MUTED,
                Incident.Kind.MICROPHONE_MUTED,
                Incident.Kind.DEVICE_DISABLED,
            }
            else ""
        )
        ticket_state = ticket_states.get(ticket_code)
        incident.ticket_state = (
            TicketAtencion.Estado(ticket_state).label
            if ticket_state
            else "Registrada" if not incident.ticket_code else "Ticket no encontrado"
        )

        for course in matched_courses:
            course_key = course.pk if course else None
            incident.filter_course_id = str(course_key) if course_key else "none"
            incident.course_name = str(course) if course else "Sin curso asociado"
            incident.filter_date = incident.occurred_at.date().isoformat()
            course_group = grouped.setdefault(
                course_key,
                {
                    "course": course,
                    "course_name": str(course) if course else "Sin curso asociado",
                    "students": {},
                },
            )
            student_group = course_group["students"].setdefault(
                attempt.student_id,
                {
                    "student": attempt.student,
                    "student_name": attempt.student.get_full_name()
                    or attempt.student.username,
                    "incidents": [],
                },
            )
            student_group["incidents"].append(incident)

    course_groups = sorted(
        grouped.values(),
        key=lambda group: course_sort_key(group["course"])
        if group["course"]
        else (99, 99, "", ""),
    )
    for course_group in course_groups:
        course_group["students"] = sorted(
            course_group["students"].values(),
            key=lambda student: clave_alfabetica(student["student_name"]),
        )
        course_group["student_count"] = len(course_group["students"])
    return course_groups


def _course_for_exam_student(exam, student):
    courses = list(exam.cursos.all())
    if exam.curso_id and all(course.pk != exam.curso_id for course in courses):
        courses.append(exam.curso)
    if student and courses:
        enrolled_ids = {course.pk for course in student.cursos.all()}
        enrolled_courses = [course for course in courses if course.pk in enrolled_ids]
        if enrolled_courses:
            courses = enrolled_courses
    return min(courses, key=course_sort_key) if courses else None


def _ticket_groups_by_level(tickets):
    grouped = {key: {} for key in DASHBOARD_LEVEL_LABELS}
    for ticket in tickets:
        student = ticket.estudiante or (
            ticket.intento.student if ticket.intento_id else None
        )
        course = (
            _course_for_exam_student(ticket.intento.exam, student)
            if ticket.intento_id
            else None
        )
        if course is None and student:
            student_courses = list(student.cursos.all())
            course = min(student_courses, key=course_sort_key) if student_courses else None
        level = course_level(course) if course else "other"
        ticket.student_name = (
            (student.get_full_name() or student.username) if student else "Sin identificar"
        )
        ticket.student_identification = student.identification if student else ""
        ticket.type_code = f"SEC-{ticket.tipo}"
        ticket.filter_course_id = str(course.pk) if course else "none"
        ticket.course_name = str(course) if course else "Sin curso asociado"
        ticket.filter_date = ticket.creado_en.date().isoformat()
        course_key = course.pk if course else None
        course_group = grouped[level].setdefault(
            course_key,
            {"course": course, "course_name": ticket.course_name, "students": {}},
        )
        student_key = student.pk if student else None
        student_group = course_group["students"].setdefault(
            student_key,
            {
                "student_name": ticket.student_name,
                "student_identification": ticket.student_identification,
                "tickets": [],
            },
        )
        student_group["tickets"].append(ticket)

    result = []
    for key, label in DASHBOARD_LEVEL_LABELS.items():
        course_groups = []
        tickets_in_level = []
        for course_group in grouped[key].values():
            students = []
            for student_group in course_group["students"].values():
                student_group["tickets"].sort(
                    key=lambda ticket: (ticket.creado_en, ticket.pk), reverse=True
                )
                students.append(student_group)
                tickets_in_level.extend(student_group["tickets"])
            course_group["students"] = sorted(
                students, key=lambda group: clave_alfabetica(group["student_name"])
            )
            course_groups.append(course_group)
        course_groups.sort(
            key=lambda group: course_sort_key(group["course"])
            if group["course"]
            else (99, 99, "", "")
        )
        if course_groups:
            result.append(
                {
                    "key": key,
                    "label": label,
                    "course_groups": course_groups,
                    "items": tickets_in_level,
                }
            )
    return result


def _prepare_incidents(incidents):
    for incident in incidents:
        course = _course_for_exam_student(incident.attempt.exam, incident.attempt.student)
        incident.filter_course_id = str(course.pk) if course else "none"
        incident.course_name = str(course) if course else "Sin curso asociado"
        incident.filter_date = incident.occurred_at.date().isoformat()
    return incidents


def _unreviewed_incidents(user, queryset=None):
    queryset = queryset if queryset is not None else Incident.objects.all()
    return queryset.exclude(reviews__reviewer=user).distinct()


@login_required
@require_POST
def review_incident(request, incident_id):
    incident = get_object_or_404(Incident.objects.select_related("attempt__exam"), pk=incident_id)
    if request.user.rol == User.Role.TEACHER:
        if incident.attempt.exam.teacher_id != request.user.pk:
            return HttpResponseForbidden("No puedes revisar incidencias de otra evaluación.")
    elif not _is_secretary(request.user):
        return HttpResponseForbidden("No tienes permiso para revisar incidencias.")

    IncidentReview.objects.get_or_create(incident=incident, reviewer=request.user)
    messages.success(request, "Incidencia marcada como revisada.")
    return redirect("dashboard")


def _group_by_subject(items, exam_getter=lambda item: item):
    grouped = {}
    for item in items:
        subject = exam_getter(item).materia
        label = subject.nombre if subject else "Sin materia"
        grouped.setdefault(label, []).append(item)
    return [
        {"label": label, "items": grouped[label]}
        for label in sorted(grouped, key=str.casefold)
    ]


# Por red: en el colegio todos salen por la misma IP, así que el margen es amplio.
TICKET_MAX_POR_RED = 60
TICKET_LETRAS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # sin 0/O ni 1/I para dictarlo


def _ticket_de_clave(cedula):
    """Crea (o recupera) el ticket y devuelve su código.

    Si la cédula no corresponde a ninguna cuenta se devuelve igualmente un código,
    para que la página no sirva para averiguar quién está registrado. Las cuentas
    de administración no usan este camino.
    """
    usuario = (
        User.objects.filter(Q(identification=cedula) | Q(username=cedula), is_active=True)
        .exclude(rol=User.Role.ADMINISTRATOR)
        .exclude(is_superuser=True)
        .exclude(is_staff=True)
        .first()
    )
    if usuario is None:
        digest = salted_hmac("ticket-clave", cedula).digest()
        return "SEC-PASS-" + "".join(TICKET_LETRAS[b % len(TICKET_LETRAS)] for b in digest[:6])

    ticket = TicketAtencion.objects.filter(
        tipo=TicketAtencion.Tipo.PASSWORD,
        estado=TicketAtencion.Estado.PENDIENTE,
        estudiante=usuario,
    ).first()
    if ticket is None:
        ticket = TicketAtencion.objects.create(
            codigo="SEC-PASS-" + get_random_string(6, TICKET_LETRAS),
            tipo=TicketAtencion.Tipo.PASSWORD,
            estudiante=usuario,
        )
        notificar(
            User.objects.filter(Q(rol=User.Role.ADMINISTRATOR) | Q(is_superuser=True), is_active=True),
            Notificacion.Tipo.TICKET,
            f"Contraseña olvidada: {usuario.get_full_name() or usuario.username}",
            f"Código {ticket.codigo}. Atiéndelo cuando la persona se acerque a secretaría.",
            f"{reverse('ticket-attention')}?codigo={ticket.codigo}",
        )
    return ticket.codigo


@require_http_methods(["GET", "POST"])
def ticket_request(request):
    """Página pública de "olvidé mi contraseña": entrega el código para secretaría."""
    contexto = {}
    if request.method == "POST":
        cedula = str(request.POST.get("cedula", "")).strip()
        _, ip_key = _login_keys(request, "")
        clave_red = ip_key.replace("login-fail-ip", "ticket-ip")
        if not re.fullmatch(r"\d{6,13}", cedula):
            contexto["error"] = "Escribe tu número de cédula, solo números."
        elif cache.get(clave_red, 0) >= TICKET_MAX_POR_RED:
            contexto["error"] = "Se generaron demasiados tickets desde esta red. Espera 15 minutos o acércate a secretaría."
        else:
            cache.add(clave_red, 0, LOGIN_LOCK_SECONDS)
            try:
                cache.incr(clave_red)
            except ValueError:
                cache.set(clave_red, 1, LOGIN_LOCK_SECONDS)
            contexto["codigo"] = _ticket_de_clave(cedula)
    return render(request, "auth/ticket_request.html", contexto)


@require_http_methods(["GET", "POST"])
@login_required
def ticket_attention(request):
    if not _is_secretary(request.user):
        return HttpResponseForbidden()
    if request.method == "GET":
        return render(request, "secretaria/atender.html", {"codigo": request.GET.get("codigo", "")[:80]})

    code = str(request.POST.get("codigo", "")).strip().upper()
    ticket = TicketAtencion.objects.filter(
        codigo=code,
        estado=TicketAtencion.Estado.PENDIENTE,
    ).order_by("-creado_en", "-pk").first()
    if ticket is None:
        already_resolved = TicketAtencion.objects.filter(
            codigo=code,
            estado=TicketAtencion.Estado.RESUELTO,
        ).exists()
        if already_resolved:
            messages.warning(request, "Ese ticket ya fue resuelto.")
            return redirect("dashboard")
        messages.error(request, "No se encontró un ticket pendiente con ese código.")
        return redirect("dashboard")

    if ticket.tipo == TicketAtencion.Tipo.PASSWORD:
        student = ticket.estudiante
        if student is None and ticket.correo_contacto:
            student = User.objects.filter(
                email__iexact=ticket.correo_contacto,
                rol=User.Role.STUDENT,
            ).first()
        if student is None:
            identification = code.removeprefix("SEC-PASS-")
            student = User.objects.filter(
                Q(identification=identification) | Q(username=identification),
                rol=User.Role.STUDENT,
            ).first()
        if student is None:
            messages.error(request, "No se encontró la cuenta. Verifica la cédula o correo.")
            return redirect("dashboard")
        ticket.estudiante = student
        ticket.save(update_fields=["estudiante"])
        return redirect("ticket-password", ticket_id=ticket.pk)

    if ticket.tipo == TicketAtencion.Tipo.USER:
        return redirect("ticket-user-info", ticket_id=ticket.pk)

    if ticket.tipo == TicketAtencion.Tipo.PROCTOR:
        if ticket.intento_id is None:
            messages.error(request, "El ticket de proctoring no tiene un intento asociado.")
            return redirect("dashboard")
        return redirect(reverse("admin:intentos_attempt_change", args=[ticket.intento_id]))

    attempt = ticket.intento
    if attempt is None:
        match = re.fullmatch(r"SEC-EXAM-(\d+)-(\d{6,40})", code)
        if match:
            exam_id, identification = match.groups()
            attempt = Attempt.objects.filter(
                exam_id=exam_id,
                student__identification=identification,
            ).first()
    if attempt is None:
        messages.error(request, "No se encontró un intento asociado a ese ticket.")
        return redirect("dashboard")
    ticket.intento = attempt
    ticket.estudiante = attempt.student
    ticket.save(update_fields=["intento", "estudiante"])
    return redirect(reverse("admin:intentos_attempt_change", args=[attempt.pk]))


@login_required
@require_http_methods(["GET", "POST"])
def ticket_password(request, ticket_id):
    if not _is_secretary(request.user):
        return HttpResponseForbidden()
    ticket = get_object_or_404(
        TicketAtencion.objects.select_related("estudiante"),
        pk=ticket_id,
        tipo=TicketAtencion.Tipo.PASSWORD,
        estado=TicketAtencion.Estado.PENDIENTE,
    )
    persona = ticket.estudiante
    if persona is None:
        raise Http404
    # Las cuentas de administración nunca se restablecen desde un ticket.
    if persona.rol == User.Role.ADMINISTRATOR or persona.is_superuser or persona.is_staff:
        return HttpResponseForbidden("Esta cuenta no se restablece por ticket.")
    usar_cedula = request.method == "POST" and "usar_cedula" in request.POST
    cedula = persona.identification or persona.username
    form = SetPasswordForm(persona, request.POST if request.method == "POST" and not usar_cedula else None)
    if usar_cedula or (request.method == "POST" and form.is_valid()):
        if usar_cedula:
            persona.set_password(cedula)
            persona.save(update_fields=["password"])
            student = persona
        else:
            student = form.save()
        # Quita el bloqueo por intentos fallidos para que pueda entrar enseguida.
        cache.delete(_login_keys(request, student.username)[0])
        student.debe_cambiar_password = True
        student.save(update_fields=["debe_cambiar_password"])
        ticket.estado = TicketAtencion.Estado.RESUELTO
        ticket.atendido_por = request.user
        ticket.atendido_en = timezone.now()
        ticket.save(update_fields=["estado", "atendido_por", "atendido_en"])
        messages.success(request, "Clave temporal actualizada y ticket resuelto.")
        return redirect("dashboard")
    return render(
        request,
        "admin/secretaria/ticket_password.html",
        {"ticket": ticket, "form": form},
    )


@login_required
@require_http_methods(["GET", "POST"])
def ticket_user_info(request, ticket_id):
    if not _is_secretary(request.user):
        return HttpResponseForbidden()
    ticket = get_object_or_404(
        TicketAtencion.objects.select_related("estudiante"),
        pk=ticket_id,
        tipo=TicketAtencion.Tipo.USER,
    )
    if request.method == "POST" and ticket.estado == TicketAtencion.Estado.PENDIENTE:
        ticket.estado = TicketAtencion.Estado.RESUELTO
        ticket.atendido_por = request.user
        ticket.atendido_en = timezone.now()
        ticket.save(update_fields=["estado", "atendido_por", "atendido_en"])
        messages.success(request, "Ticket marcado como resuelto.")
        return redirect("dashboard")
    courses = ticket.estudiante.cursos.all() if ticket.estudiante else []
    return render(
        request,
        "admin/secretaria/ticket_user_info.html",
        {"ticket": ticket, "courses": courses},
    )


@login_required
@require_POST
def admin_toggle_parcial(request):
    if not (request.user.rol == User.Role.ADMINISTRATOR or request.user.is_superuser):
        return HttpResponseForbidden("Solo los administradores pueden gestionar la finalización y apertura de parciales.")

    trimestre = request.POST.get("trimestre")
    parcial = request.POST.get("parcial")
    accion = request.POST.get("accion")

    try:
        trim_num = int(trimestre)
        parc_num = int(parcial)
        if trim_num not in (1, 2, 3) or parc_num not in (1, 2):
            messages.error(request, "Trimestre o parcial no válido.")
            return redirect("administracion")
    except (ValueError, TypeError):
        messages.error(request, "Valores de periodo no válidos.")
        return redirect("administracion")

    if accion not in ("habilitar", "finalizar"):
        messages.error(request, "Acción no válida.")
        return redirect("administracion")

    control, _ = ControlParcial.objects.get_or_create(
        trimestre=trim_num,
        parcial=parc_num,
        defaults={"habilitado": False},
    )

    if accion == "habilitar":
        control.habilitado = True
        control.finalizado_en = None
        control.actualizado_por = request.user
        control.save(update_fields=["habilitado", "finalizado_en", "actualizado_por", "updated_at"])
        messages.success(
            request,
            f"El Trimestre {trim_num} - Parcial {parc_num} ha sido HABILITADO. Los docentes ahora pueden registrar calificaciones.",
        )
    elif accion == "finalizar":
        control.habilitado = False
        control.finalizado_en = timezone.now()
        control.actualizado_por = request.user
        control.save(update_fields=["habilitado", "finalizado_en", "actualizado_por", "updated_at"])
        messages.info(
            request,
            f"El Trimestre {trim_num} - Parcial {parc_num} ha sido FINALIZADO. Las calificaciones han quedado cerradas para docentes.",
        )

    next_url = request.POST.get("next")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect("administracion")


@login_required
@require_POST
def admin_toggle_aprobacion_evaluacion(request, exam_id):
    if not (request.user.rol == User.Role.ADMINISTRATOR or request.user.is_superuser):
        return HttpResponseForbidden("Solo los administradores pueden aprobar o desaprobar evaluaciones.")
    exam = get_object_or_404(Exam, pk=exam_id)
    accion = request.POST.get("accion")
    try:
        if accion == "aprobar":
            exam.aprobada = True
            exam.save(update_fields=["aprobada", "updated_at"])
            messages.success(request, f'La evaluación "{exam.title}" ha sido APROBADA por el administrador.')
        elif accion == "desaprobar":
            exam.aprobada = False
            exam.save(update_fields=["aprobada", "updated_at"])
            messages.info(request, f'La evaluación "{exam.title}" ha sido marcada como PENDIENTE de aprobación.')
    except ValidationError as error:
        messages.error(request, f"No se pudo cambiar el estado: {' '.join(error.messages)}")
    next_url = request.POST.get("next") or request.META.get("HTTP_REFERER")
    if next_url and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return redirect(next_url)
    return redirect("administracion")



@login_required
def dashboard(request):
    user = request.user
    if user.rol == User.Role.ADMINISTRATOR:
        exams = list(
            Exam.objects.select_related("teacher", "materia", "curso")
            .prefetch_related("cursos")[:12]
        )
        cursos_todos = sorted(Curso.objects.all(), key=course_sort_key)

        # 1. Auditoría de Calificaciones por Curso
        cursos_calificaciones = []
        for c in cursos_todos:
            estudiantes = list(c.estudiantes.filter(is_active=True).order_by("last_name", "first_name"))
            if not estudiantes:
                continue
            insumos_curso = list(InsumoCalificacion.objects.filter(curso=c).select_related("materia"))
            insumos_map = {i.pk: i for i in insumos_curso}
            regs = list(
                RegistroCalificacion.objects.filter(insumo_id__in=insumos_map.keys())
                .select_related("insumo", "insumo__materia", "estudiante")
            )
            est_con_notas = {}
            for r in regs:
                est_con_notas.setdefault(r.estudiante_id, []).append(r)

            estudiantes_data = []
            for est in estudiantes:
                notas_est = est_con_notas.get(est.pk, [])
                materias_calificadas = {r.insumo.materia.nombre for r in notas_est if r.insumo.materia}
                prom = round(sum(r.nota for r in notas_est) / len(notas_est), 2) if notas_est else None
                estudiantes_data.append({
                    "estudiante": est,
                    "total_notas": len(notas_est),
                    "materias_calificadas": sorted(list(materias_calificadas)),
                    "promedio_general": prom,
                    "tiene_calificaciones": len(notas_est) > 0,
                })

            con_calif_count = sum(1 for ed in estudiantes_data if ed["tiene_calificaciones"])
            materias_curso = Materia.objects.filter(asignaciones__curso=c, asignaciones__activo=True).distinct()

            cursos_calificaciones.append({
                "curso": c,
                "estudiantes": estudiantes_data,
                "total_estudiantes": len(estudiantes),
                "con_calificaciones": con_calif_count,
                "materias": materias_curso,
            })

        # 2. Auditoría de Tareas por Curso
        cursos_tareas = []
        for c in cursos_todos:
            tareas_curso = list(
                Tarea.objects.filter(curso=c)
                .select_related("materia", "docente")
                .order_by("-fecha_entrega")
            )
            total_alumnos = c.estudiantes.filter(is_active=True).count()
            if not tareas_curso and total_alumnos == 0:
                continue
            tareas_detalle = []
            for t in tareas_curso:
                entregas_qs = t.entregas.all()
                entregados = entregas_qs.filter(
                    estado__in=[EntregaTarea.ESTADO_ENTREGADO, EntregaTarea.ESTADO_ATRASADO]
                ).count()
                calificados = entregas_qs.filter(calificacion__isnull=False).count()
                pendientes = max(0, total_alumnos - entregados)
                tareas_detalle.append({
                    "tarea": t,
                    "entregados": entregados,
                    "pendientes": pendientes,
                    "calificados": calificados,
                    "total_alumnos": total_alumnos,
                })
            cursos_tareas.append({
                "curso": c,
                "tareas": tareas_detalle,
                "total_tareas": len(tareas_curso),
                "total_alumnos": total_alumnos,
            })

        # 3. Supervisión de Mensajería / Comunicados por Curso
        cursos_mensajes = []
        for c in cursos_todos:
            mensajes_curso = list(
                Mensaje.objects.filter(curso=c)
                .select_related("remitente")
                .order_by("-fecha")[:10]
            )
            mensajes_detalle = []
            for m in mensajes_curso:
                total_dest = m.lecturas.count()
                leidos = m.lecturas.filter(leido=True).count()
                mensajes_detalle.append({
                    "mensaje": m,
                    "total_dest": total_dest,
                    "leidos": leidos,
                })
            cursos_mensajes.append({
                "curso": c,
                "mensajes": mensajes_detalle,
                "total_mensajes": len(mensajes_curso),
            })

        # 4. Revisión de Evaluaciones Agrupadas por Curso (Admin)
        umbral_nueva = timezone.now() - timedelta(days=7)
        cursos_evaluaciones = []
        for c in cursos_todos:
            exams_curso = list(
                Exam.objects.filter(Q(curso=c) | Q(cursos=c))
                .distinct()
                .select_related("teacher", "materia", "curso")
                .prefetch_related("cursos")
                .order_by("-created_at")
            )
            if not exams_curso:
                continue
            exams_data = []
            nuevas_curso_count = 0
            for ex in exams_curso:
                is_nueva = bool(ex.created_at and ex.created_at >= umbral_nueva)
                if is_nueva:
                    nuevas_curso_count += 1
                exams_data.append({
                    "exam": ex,
                    "is_nueva": is_nueva,
                })
            cursos_evaluaciones.append({
                "curso": c,
                "evaluaciones": exams_data,
                "total_evaluaciones": len(exams_data),
                "nuevas_count": nuevas_curso_count,
            })

        context = {
            "user_count": User.objects.count(),
            "teacher_count": User.objects.filter(rol=User.Role.TEACHER, is_active=True).count(),
            "student_count": User.objects.filter(rol=User.Role.STUDENT, is_active=True).count(),
            "exam_count": Exam.objects.count(),
            "attempt_count": Attempt.objects.count(),
            "incident_count": _unreviewed_incidents(user).count(),
            "recent_incidents": _prepare_incidents(
                _unreviewed_incidents(user, Incident.objects.select_related(
                    "attempt__student", "attempt__exam__curso"
                ).prefetch_related(
                    "attempt__student__cursos", "attempt__exam__cursos"
                ).order_by("-occurred_at"))
            ),
            "filter_courses": cursos_todos,
            "ticket_groups": _ticket_groups_by_level(
                TicketAtencion.objects.select_related(
                    "estudiante", "atendido_por", "intento__student", "intento__exam__curso"
                ).prefetch_related(
                    "estudiante__cursos", "intento__student__cursos", "intento__exam__cursos"
                )
            ),
            "exam_groups": group_items_by_level(exams),
            "parciales_control": ControlParcial.obtener_todos(),
            "cursos_calificaciones": cursos_calificaciones,
            "cursos_tareas": cursos_tareas,
            "cursos_mensajes": cursos_mensajes,
            "cursos_evaluaciones": cursos_evaluaciones,
        }
        return render(request, "admin/dashboard.html", context)
    if user.rol == User.Role.TEACHER:
        exams = list(
            Exam.objects.filter(teacher=user)
            .select_related("curso", "materia")
            .prefetch_related("students", "cursos")[:12]
        )
        attempts = Attempt.objects.filter(exam__teacher=user).select_related("exam", "student")
        context = {
            "exams": exams,
            "exam_groups": group_items_by_level(exams),
            "attempt_count": attempts.count(),
            "completed_count": attempts.filter(status=Attempt.Status.SUBMITTED).count(),
            "incident_count": _unreviewed_incidents(
                user, Incident.objects.filter(attempt__exam__teacher=user)
            ).count(),
            "recent_attempts": attempts.order_by("-started_at")[:8],
            "recent_incidents": Incident.objects.filter(attempt__exam__teacher=user)
            .select_related("attempt__student", "attempt__exam")[:8],
            "incidence_groups": _teacher_incident_groups(user),
            "filter_courses": sorted(Curso.objects.all(), key=course_sort_key),
        }
        return render(request, "docente/dashboard.html", context)
    now = timezone.now()
    exams = Exam.objects.filter(
        Q(students=user) | Q(curso__estudiantes=user) | Q(cursos__estudiantes=user),
        published=True,
        available_from__lte=now,
    ).filter(Q(available_until__isnull=True) | Q(available_until__gt=now)).prefetch_related(
        Prefetch("attempts", queryset=Attempt.objects.filter(student=user), to_attr="my_attempts")
    )
    exams = list(
        exams.distinct()
        .select_related("teacher", "materia", "curso")
        .prefetch_related("cursos")
    )
    attempts = list(
        Attempt.objects.filter(student=user)
        .select_related("exam", "exam__curso", "exam__teacher", "exam__materia")
        .prefetch_related("exam__cursos")
    )
    return render(
        request,
        "estudiante/dashboard.html",
        {
            "exams": exams,
            "exam_groups": group_items_by_level(exams),
            "subject_groups": _group_by_subject(exams),
            "attempts": attempts,
            "attempt_groups": group_items_by_level(attempts, lambda attempt: attempt.exam),
            "attempt_subject_groups": _group_by_subject(
                attempts, lambda attempt: attempt.exam
            ),
        },
    )


@login_required
def exam_edit(request, exam_id=None):
    if request.user.rol != User.Role.TEACHER:
        messages.warning(request, "Los administradores supervisan y auditan las evaluaciones; su creación y edición corresponde a los docentes.")
        return redirect("administracion")
    exam = get_object_or_404(Exam, pk=exam_id, teacher=request.user) if exam_id else None
    if exam and exam.attempts.exists():
        messages.error(request, "Esta evaluación ya tiene intentos y no se puede modificar.")
        return redirect("dashboard")
    questions = list(exam.questions.prefetch_related("options")) if exam else []
    if request.method == "POST":
        form = ExamForm(request.POST, instance=exam, docente=request.user)
        try:
            question_data = json.loads(request.POST.get("questions_json", "[]"))
            validated_questions = validate_question_data(question_data)
        except (json.JSONDecodeError, ValueError, TypeError) as error:
            validated_questions = None
            form.add_error(None, str(error))
        if form.is_valid() and validated_questions is not None:
            with transaction.atomic():
                saved_exam = form.save(commit=False)
                saved_exam.teacher = request.user
                saved_exam.full_clean()
                saved_exam.save()
                form.save_m2m()
                saved_exam.questions.all().delete()
                for position, question_data in enumerate(validated_questions, start=1):
                    question = Question.objects.create(
                        exam=saved_exam,
                        text=question_data["text"],
                        points=question_data["points"],
                        position=position,
                        question_type=question_data["type"],
                    )
                    Option.objects.bulk_create([
                        Option(
                            question=question,
                            text=option["text"],
                            match_text=option["match"],
                            is_correct=option["correct"],
                            position=option_position,
                        )
                        for option_position, option in enumerate(question_data["options"], start=1)
                    ])
            messages.success(request, "La evaluación se guardó correctamente.")
            return redirect("dashboard")
    else:
        form = ExamForm(instance=exam, docente=request.user)
    question_data = [
        {
            "text": question.text,
            "points": str(question.points),
            "type": question.question_type,
            "options": [
                {"text": option.text, "correct": option.is_correct, "match": option.match_text}
                for option in question.options.all()
            ],
        }
        for question in questions
    ]
    return render(request, "docente/exam_form.html", {"form": form, "exam": exam, "question_data": question_data})


@require_POST
@login_required
def exam_import_preview(request):
    if request.user.rol != User.Role.TEACHER:
        raise Http404
    uploaded_file = request.FILES.get("archivo")
    if uploaded_file is None:
        return JsonResponse({"detail": "Selecciona un documento .docx."}, status=400)
    if not uploaded_file.name.lower().endswith(".docx"):
        return JsonResponse({"detail": "El archivo debe tener formato .docx."}, status=400)
    if uploaded_file.size > 10 * 1024 * 1024:
        return JsonResponse({"detail": "El documento no puede superar 10 MB."}, status=400)
    try:
        questions = parse_docx_questions(uploaded_file)
    except DocxImportError as error:
        return JsonResponse({"detail": str(error)}, status=400)
    return JsonResponse({"questions": questions})


def validate_question_data(data):
    if not isinstance(data, list) or not data:
        raise ValueError("Agrega al menos una pregunta.")
    if len(data) > 100:
        raise ValueError("Una evaluación admite hasta 100 preguntas.")
    validated = []
    for question in data:
        if not isinstance(question, dict):
            raise ValueError("Formato de pregunta inválido.")
        text = str(question.get("text", "")).strip()
        if not text or len(text) > 5000:
            raise ValueError("Cada pregunta requiere texto de hasta 5000 caracteres.")
        try:
            points = Decimal(str(question.get("points", "1")))
        except InvalidOperation as error:
            raise ValueError("El puntaje debe ser numérico.") from error
        if not points.is_finite() or points <= 0 or points > 99999:
            raise ValueError("El puntaje debe ser mayor que cero y menor que 100000.")
        qtype = str(question.get("type", "single"))
        if qtype not in Question.Type.values:
            raise ValueError("Tipo de pregunta no válido.")
        if qtype == Question.Type.OPEN:
            validated.append({"text": text, "points": points, "type": qtype, "options": []})
            continue
        options = question.get("options")
        minimum = 3 if qtype == Question.Type.MULTIPLE else 2
        if not isinstance(options, list) or not minimum <= len(options) <= 12:
            raise ValueError(f"Cada pregunta de este tipo requiere entre {minimum} y 12 opciones.")
        clean_options = []
        for option in options:
            if not isinstance(option, dict):
                raise ValueError("Formato de opción inválido.")
            option_text = str(option.get("text", "")).strip()
            if not option_text or len(option_text) > 1000:
                raise ValueError("Cada opción requiere texto de hasta 1000 caracteres.")
            match_text = ""
            if qtype == Question.Type.MATCHING:
                match_text = str(option.get("match", "")).strip()
                if not match_text or len(match_text) > 1000:
                    raise ValueError("Cada pareja de la pregunta de relación requiere ambos textos.")
            clean_options.append({
                "text": option_text,
                "match": match_text,
                "correct": option.get("correct") is True and qtype != Question.Type.MATCHING,
            })
        correct = sum(option["correct"] for option in clean_options)
        if qtype == Question.Type.SINGLE and correct != 1:
            raise ValueError("Cada pregunta de selección única debe tener exactamente una respuesta correcta.")
        if qtype == Question.Type.MULTIPLE and correct < 1:
            raise ValueError("Cada pregunta de selección múltiple debe tener al menos una respuesta correcta.")
        if qtype == Question.Type.MATCHING:
            rights = [option["match"].lower() for option in clean_options]
            if len(set(rights)) != len(rights):
                raise ValueError("En una pregunta de relación, los elementos de la derecha no pueden repetirse.")
        validated.append({"text": text, "points": points, "type": qtype, "options": clean_options})
    return validated


@require_POST
@login_required
def exam_delete(request, exam_id):
    if request.user.rol != User.Role.TEACHER:
        raise Http404
    exam = get_object_or_404(Exam, pk=exam_id, teacher=request.user)
    if exam.attempts.exists():
        messages.error(request, "No se puede eliminar una evaluación que ya tiene intentos.")
    else:
        exam.delete()
        messages.success(request, "La evaluación fue eliminada.")
    return redirect("dashboard")


@login_required
def exam_results(request, exam_id):
    if request.user.rol == User.Role.TEACHER:
        exam = get_object_or_404(Exam, pk=exam_id, teacher=request.user)
    elif request.user.rol == User.Role.ADMINISTRATOR:
        exam = get_object_or_404(Exam, pk=exam_id)
    else:
        raise Http404
    attempts = (
        exam.attempts.select_related("student")
        .prefetch_related("incidents")
        .order_by("student__last_name", "student__first_name", "-started_at")
    )
    return render(request, "docente/results.html", {"exam": exam, "attempts": attempts})


@login_required
def exam_launch(request, exam_id):
    if request.user.rol != User.Role.STUDENT:
        raise Http404
    exam = get_object_or_404(
        Exam.objects.select_related("teacher", "materia", "curso").prefetch_related(
            "cursos",
            "students",
        ),
        pk=exam_id,
    )
    now = timezone.now()
    launch_error = None
    if not exam.published:
        launch_error = "Esta evaluación todavía no ha sido publicada."
    elif not exam.aprobada:
        launch_error = "Esta evaluación se encuentra en revisión y está pendiente de aprobación por la administración."
    elif not exam.is_assigned_to_student(request.user):
        launch_error = "Esta evaluación no está asignada a tu curso ni a tu usuario."
    elif now < exam.available_from:
        launch_error = "La evaluación todavía no está disponible."
    elif (
        exam.available_until
        and now >= exam.available_until
        and not Attempt.objects.filter(
            exam=exam, student=request.user, status=Attempt.Status.IN_PROGRESS
        ).exists()
    ):
        launch_error = "El período disponible para esta evaluación terminó."
    return render(
        request,
        "estudiante/launch.html",
        {
            "exam": exam,
            "launch_error": launch_error,
            "can_skip_camera": exam.allows_without_camera(request.user),
        },
    )


@login_required
def exam_runner(request, attempt_id):
    if request.user.rol != User.Role.STUDENT:
        raise Http404
    attempt = get_object_or_404(Attempt.objects.select_related("exam"), pk=attempt_id, student=request.user)
    # La evaluación se rinde desde la pantalla de inicio (launch.html), que retoma el intento.
    return redirect("exam-launch", exam_id=attempt.exam_id)


@login_required
def result_detail(request, attempt_id):
    attempt = get_object_or_404(
        Attempt.objects.select_related("exam", "student", "exam__teacher"), pk=attempt_id
    )
    is_admin = request.user.rol == User.Role.ADMINISTRATOR
    is_teacher = request.user == attempt.exam.teacher
    is_visible_student = (
        request.user == attempt.student
        and attempt.exam.results_visible
        and attempt.status == Attempt.Status.SUBMITTED
    )
    if not (is_admin or is_teacher or is_visible_student):
        raise Http404
    incidents = attempt.incidents.all()
    from apps.intentos.review import build_behavior_summary, build_review

    show_behavior = is_admin or is_teacher
    return render(
        request,
        "estudiante/result.html",
        {
            "attempt": attempt,
            "incidents": incidents,
            "review": build_review(attempt),
            "behavior": build_behavior_summary(attempt),
            "show_behavior": show_behavior,
            "can_grade": is_teacher and attempt.status == Attempt.Status.SUBMITTED,
        },
    )


@login_required
def attempt_grade(request, attempt_id):
    """El docente califica manualmente las preguntas de criterio/reflexivas."""
    attempt = get_object_or_404(
        Attempt.objects.select_related("exam", "student", "exam__teacher"),
        pk=attempt_id,
        exam__teacher=request.user,
        status=Attempt.Status.SUBMITTED,
    )
    from apps.intentos.review import build_review
    from apps.intentos.services import grade_open_answers

    open_items = [item for item in build_review(attempt) if item.question.question_type == "open" and item.answer]
    if request.method == "POST":
        grades = {}
        for item in open_items:
            raw = request.POST.get(f"points_{item.answer.pk}", "").strip().replace(",", ".")
            if raw == "":
                continue
            try:
                value = Decimal(raw)
            except InvalidOperation:
                messages.error(request, f"Puntaje no válido en la pregunta {item.number}.")
                return redirect("attempt-grade", attempt_id=attempt.pk)
            if not value.is_finite() or value < 0 or value > item.max_points:
                messages.error(request, f"El puntaje de la pregunta {item.number} debe estar entre 0 y {item.max_points:g}.")
                return redirect("attempt-grade", attempt_id=attempt.pk)
            grades[item.answer.pk] = (value, request.POST.get(f"feedback_{item.answer.pk}", "").strip())
        grade_open_answers(attempt.pk, grades)
        try:
            from django.core.files.base import ContentFile
            from apps.reportes.models import AttemptReport
            from apps.reportes.services import build_pdf

            attempt.refresh_from_db()
            report, _ = AttemptReport.objects.get_or_create(attempt=attempt)
            report.pdf.save(f"informe_intento_{attempt.pk}.pdf", ContentFile(build_pdf(attempt)), save=True)
        except Exception:
            pass
        messages.success(request, "Calificaciones guardadas. El informe se actualizó.")
        return redirect("result-detail", attempt_id=attempt.pk)
    return render(request, "docente/attempt_grade.html", {"attempt": attempt, "items": open_items})


@login_required
def report_download(request, attempt_id):
    attempt = get_object_or_404(
        Attempt.objects.select_related("exam", "exam__teacher", "student"), pk=attempt_id
    )
    can_access = (
        request.user.rol == User.Role.ADMINISTRATOR
        or request.user == attempt.exam.teacher
        or (
            request.user == attempt.student
            and attempt.exam.results_visible
            and attempt.status == Attempt.Status.SUBMITTED
        )
    )
    if not can_access:
        messages.error(
            request,
            "No tienes permiso para descargar este informe o los resultados aún no están disponibles.",
        )
        return redirect("dashboard")

    # Con la detección de IPs cercanas activa el PDF se genera en cada descarga: así
    # incluye a quienes rindieron después y el estudiante nunca ve datos de otros.
    if attempt.exam.detect_nearby_ips or attempt.status != Attempt.Status.SUBMITTED:
        try:
            from apps.reportes.services import build_pdf

            pdf_data = build_pdf(attempt, include_network=request.user.pk != attempt.student_id)
        except Exception as exc:
            messages.error(request, f"No se pudo generar el informe PDF: {exc}")
            if request.user.pk == attempt.student_id:
                return redirect("result-detail", attempt_id=attempt.pk)
            return redirect("dashboard")
        response = HttpResponse(pdf_data, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="informe_intento_{attempt.pk}.pdf"'
        return response

    # Generar el informe bajo demanda si falta o si no tiene archivo PDF
    if not hasattr(attempt, "report") or not attempt.report.pdf:
        try:
            from apps.reportes.services import create_and_email_report

            create_and_email_report(attempt.pk)
            attempt.refresh_from_db()
        except Exception:
            try:
                from django.core.files.base import ContentFile
                from apps.reportes.models import AttemptReport
                from apps.reportes.services import build_pdf

                pdf_data = build_pdf(attempt)
                report, _ = AttemptReport.objects.get_or_create(attempt=attempt)
                report.pdf.save(
                    f"informe_intento_{attempt.pk}.pdf",
                    ContentFile(pdf_data),
                    save=True,
                )
                attempt.refresh_from_db()
            except Exception as exc:
                messages.error(request, f"No se pudo generar el informe PDF: {exc}")
                if request.user == attempt.student:
                    return redirect("result-detail", attempt_id=attempt.pk)
                return redirect("dashboard")

    if not hasattr(attempt, "report") or not attempt.report.pdf:
        messages.error(request, "El intento no cuenta con un informe PDF disponible.")
        return redirect("dashboard")

    try:
        return FileResponse(
            attempt.report.pdf.open("rb"),
            as_attachment=True,
            filename=f"informe_intento_{attempt.pk}.pdf",
            content_type="application/pdf",
        )
    except OSError:
        # El disco de Render se borra en cada despliegue: se genera de nuevo.
        from apps.reportes.services import build_pdf

        response = HttpResponse(build_pdf(attempt), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="informe_intento_{attempt.pk}.pdf"'
        return response
