import logging
import random
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.evaluaciones.models import Exam, Question
from apps.intentos.models import NON_STRIKE_KINDS, Answer, Attempt, Incident, strike_incidents
from apps.intentos.services import finish_attempt
from apps.monitoreo.network import get_client_ip
from apps.core.models import TicketAtencion

logger = logging.getLogger(__name__)


class AnswerInput(serializers.Serializer):
    question_id = serializers.IntegerField(min_value=1)
    option_id = serializers.IntegerField(min_value=1, allow_null=True, required=False)
    option_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False, max_length=12
    )
    pairs = serializers.DictField(
        child=serializers.IntegerField(min_value=1), required=False
    )
    text = serializers.CharField(required=False, allow_blank=True, max_length=10000, trim_whitespace=False)


class IncidentInput(serializers.Serializer):
    kind = serializers.ChoiceField(choices=Incident.Kind.choices)
    duration_ms = serializers.IntegerField(min_value=0, max_value=86_400_000, required=False, allow_null=True)
    client_event_id = serializers.UUIDField(required=False)


def require_student(user):
    if user.rol != user.Role.STUDENT:
        raise PermissionDenied("Solo los estudiantes pueden realizar evaluaciones.")


def require_active(attempt):
    """Valida que el intento siga activo.

    Se llama dentro de bloques atómicos: por eso NO entrega el intento aquí (si se
    entregara y luego se lanzara la excepción, la transacción se revertiría y el
    intento quedaría otra vez "en curso"). La entrega por tiempo la hace
    `expire_attempt_if_needed`, fuera de la transacción.
    """
    if attempt.status != Attempt.Status.IN_PROGRESS:
        raise ValidationError("El intento ya fue entregado.")
    if timezone.now() >= attempt.deadline:
        raise ValidationError("El tiempo terminó y el intento fue entregado automáticamente.")


def expire_attempt_if_needed(attempt):
    """Entrega el intento si ya venció su tiempo. Debe llamarse fuera de transaction.atomic."""
    if attempt.status == Attempt.Status.IN_PROGRESS and timezone.now() >= attempt.deadline:
        finished, changed = finish_attempt(attempt.pk)
        if changed:
            create_report_safely(finished)
        raise ValidationError("El tiempo terminó y el intento fue entregado automáticamente.")


def create_report_safely(attempt):
    try:
        from apps.reportes.services import create_and_email_report

        create_and_email_report(attempt.pk)
    except Exception:
        logger.exception("No se pudo generar o enviar el informe del intento %s", attempt.pk)


def question_is_complete(question, options):
    qtype = question.question_type
    if qtype == Question.Type.OPEN:
        return True
    if qtype == Question.Type.MATCHING:
        rights = [option.match_text.strip().lower() for option in options]
        return len(options) >= 2 and all(rights) and len(set(rights)) == len(rights)
    correct = sum(option.is_correct for option in options)
    if qtype == Question.Type.MULTIPLE:
        return len(options) >= 3 and correct >= 1
    return len(options) >= 2 and correct == 1


def ordered_questions(attempt):
    """Preguntas del intento, con opciones en `ordered_options`.

    Si la evaluación tiene orden aleatorio, la mezcla es distinta para cada intento pero
    estable: se genera con una semilla fija, así que al recargar el estudiante ve lo mismo.
    """
    questions = list(attempt.exam.questions.prefetch_related("options").all())
    for question in questions:
        question.ordered_options = list(question.options.all())
    if attempt.exam.randomize_order:
        rng = random.Random(f"intento-{attempt.pk}-{attempt.exam_id}")
        rng.shuffle(questions)
        for question in questions:
            rng.shuffle(question.ordered_options)
    return questions


class StartAttemptView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, exam_id):
        require_student(request.user)
        now = timezone.now()
        exam = get_object_or_404(Exam, pk=exam_id, published=True)
        if not exam.aprobada:
            raise ValidationError("La evaluación está pendiente de aprobación por la administración.")
        if not exam.is_assigned_to_student(request.user):
            raise PermissionDenied("Esta evaluación no está asignada a tu usuario.")
        # Un intento ya iniciado se puede retomar aunque haya cerrado la ventana de
        # disponibilidad: su propio límite de tiempo (deadline) es el que manda.
        resuming = Attempt.objects.filter(
            exam=exam, student=request.user, status=Attempt.Status.IN_PROGRESS
        ).exists()
        if not resuming and (
            now < exam.available_from or (exam.available_until and now >= exam.available_until)
        ):
            raise ValidationError("La evaluación no está disponible en este momento.")
        if not exam.questions.exists():
            raise ValidationError("La evaluación todavía no tiene preguntas.")
        for question in exam.questions.prefetch_related("options"):
            if not question_is_complete(question, list(question.options.all())):
                raise ValidationError("La evaluación contiene una pregunta incompleta.")

        without_camera = request.data.get("without_camera") is True
        if without_camera:
            if not exam.allows_without_camera(request.user):
                raise PermissionDenied("No estás autorizado para rendir sin cámara.")
            code = str(request.data.get("code", "")).strip().upper()
            if not exam.without_camera_code or code != exam.without_camera_code:
                raise ValidationError("El código no es correcto. Pídelo a tu docente.")

        # La IP solo se registra si el docente activó la detección en esta evaluación.
        client_ip = get_client_ip(request) if exam.detect_nearby_ips else None
        attempt, created = Attempt.objects.get_or_create(
            exam=exam,
            student=request.user,
            defaults={"started_at": now, "ip_address": client_ip, "without_camera": without_camera},
        )
        if attempt.status == Attempt.Status.SUBMITTED:
            raise ValidationError("Ya existe un intento entregado para esta evaluación.")
        if without_camera and not attempt.without_camera:
            attempt.without_camera = True
            attempt.save(update_fields=["without_camera"])
        if client_ip and not attempt.ip_address:
            attempt.ip_address = client_ip
            attempt.save(update_fields=["ip_address"])
        if timezone.now() >= attempt.deadline:
            finished, changed = finish_attempt(attempt.pk)
            if changed:
                create_report_safely(finished)
            raise ValidationError("El tiempo de este intento ya terminó.")
        if created:
            attempt.refresh_from_db()
        return Response(
            {
                "attempt_id": attempt.pk,
                "deadline": attempt.deadline,
                "duration_seconds": exam.duration_minutes * 60,
            },
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class AttemptStateView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, attempt_id):
        require_student(request.user)
        attempt = get_object_or_404(
            Attempt.objects.select_related("exam"), pk=attempt_id, student=request.user
        )
        if attempt.status == Attempt.Status.IN_PROGRESS and timezone.now() >= attempt.deadline:
            attempt, changed = finish_attempt(attempt.pk)
            if changed:
                create_report_safely(attempt)
        questions = ordered_questions(attempt)
        saved = {a.question_id: a for a in Answer.objects.filter(attempt=attempt)}
        payload = []
        for question in questions:
            answer = saved.get(question.pk)
            response = answer.response if answer and isinstance(answer.response, dict) else {}
            item = {
                "id": question.pk,
                "text": question.text,
                "position": question.position,
                "type": question.question_type,
                "selected_option_id": answer.selected_option_id if answer else None,
                "selected_option_ids": response.get("options", []),
                "pairs": response.get("pairs", {}),
                "text_answer": response.get("text", ""),
                "answered": bool(answer and _has_answer(question, answer)),
            }
            if question.question_type == Question.Type.MATCHING:
                item["options"] = [
                    {"id": o.pk, "text": o.text, "position": o.position} for o in question.ordered_options
                ]
                # Columna derecha mezclada de forma estable: no revela el emparejamiento.
                rights = [{"id": o.pk, "text": o.match_text} for o in question.ordered_options]
                random.Random(f"der-{attempt.pk}-{question.pk}").shuffle(rights)
                item["match_options"] = rights
            elif question.question_type == Question.Type.OPEN:
                item["options"] = []
            else:
                item["options"] = [
                    {"id": o.pk, "text": o.text, "position": o.position} for o in question.ordered_options
                ]
            payload.append(item)
        return Response(
            {
                "attempt_id": attempt.pk,
                "exam_title": attempt.exam.title,
                "status": attempt.status,
                "deadline": attempt.deadline,
                # El navegador cuenta desde aquí: el reloj de la computadora puede estar mal.
                "remaining_seconds": max(0, int((attempt.deadline - timezone.now()).total_seconds())),
                "questions": payload,
            }
        )


def _has_answer(question, answer):
    response = answer.response if isinstance(answer.response, dict) else {}
    qtype = question.question_type
    if qtype == Question.Type.SINGLE:
        return answer.selected_option_id is not None
    if qtype == Question.Type.MULTIPLE:
        return bool(response.get("options"))
    if qtype == Question.Type.MATCHING:
        return bool(response.get("pairs"))
    return bool(str(response.get("text", "")).strip())


class AttemptIncidentCountView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, attempt_id):
        require_student(request.user)
        attempt = get_object_or_404(Attempt, pk=attempt_id, student=request.user)
        return Response({
            "attempt_id": attempt.pk,
            "incident_count": strike_incidents(attempt).count(),
            "incident_limit": 3,
            "status": attempt.status,
        })


class SaveAnswerView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, attempt_id):
        require_student(request.user)
        expire_attempt_if_needed(
            get_object_or_404(Attempt, pk=attempt_id, student=request.user)
        )
        serializer = AnswerInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        with transaction.atomic():
            attempt = get_object_or_404(
                Attempt.objects.select_for_update(), pk=attempt_id, student=request.user
            )
            require_active(attempt)
            question = get_object_or_404(
                Question.objects.prefetch_related("options"), pk=values["question_id"], exam=attempt.exam
            )
            options = list(question.options.all())
            ids = {option.pk for option in options}
            defaults = {"selected_option": None, "response": None, "points_awarded": None}
            qtype = question.question_type
            if qtype == Question.Type.SINGLE:
                option_id = values.get("option_id")
                if option_id is not None and option_id not in ids:
                    raise ValidationError("Opción no válida.")
                defaults["selected_option_id"] = option_id
                defaults.pop("selected_option")
            elif qtype == Question.Type.MULTIPLE:
                chosen = list(dict.fromkeys(values.get("option_ids", [])))
                if not set(chosen) <= ids:
                    raise ValidationError("Opción no válida.")
                defaults["response"] = {"options": chosen}
            elif qtype == Question.Type.MATCHING:
                pairs = {}
                for left, right in values.get("pairs", {}).items():
                    if not str(left).isdigit() or int(left) not in ids or right not in ids:
                        raise ValidationError("Relación no válida.")
                    pairs[str(int(left))] = right
                if len(set(pairs.values())) != len(pairs):
                    raise ValidationError("Cada elemento de la derecha solo puede usarse una vez.")
                defaults["response"] = {"pairs": pairs}
            else:
                defaults["response"] = {"text": values.get("text", "")}
            Answer.objects.update_or_create(
                attempt=attempt, question=question, defaults=defaults
            )
        return Response({"saved": True})


class RecordIncidentView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, attempt_id):
        require_student(request.user)
        attempt = get_object_or_404(Attempt, pk=attempt_id, student=request.user)
        if attempt.status == Attempt.Status.IN_PROGRESS:
            expire_attempt_if_needed(attempt)
        with transaction.atomic():
            response = self._record(request, attempt_id)
        if response.data.pop("_finished_attempt", None):
            # El informe se genera y envía después de confirmar la transacción.
            create_report_safely(Attempt.objects.get(pk=attempt_id))
        return response

    def _record(self, request, attempt_id):
        attempt = get_object_or_404(
            Attempt.objects.select_for_update(), pk=attempt_id, student=request.user
        )
        serializer = IncidentInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        kind = values["kind"]
        event_id = values.get("client_event_id")
        if event_id:
            previous_incident = Incident.objects.filter(
                client_event_id=event_id
            ).first()
            if previous_incident:
                if previous_incident.attempt_id != attempt.pk:
                    raise ValidationError("El identificador del evento ya fue utilizado.")
                counts_as_strike = previous_incident.kind not in NON_STRIKE_KINDS
                ticket_code = None
                if counts_as_strike:
                    ticket_code = f"SEC-PROCTOR-{attempt.pk}-{previous_incident.pk}"
                    TicketAtencion.objects.get_or_create(
                        codigo=ticket_code,
                        defaults={
                            "tipo": TicketAtencion.Tipo.PROCTOR,
                            "estudiante": attempt.student,
                            "intento": attempt,
                            "creado_por": request.user,
                        },
                    )
                focus_count = strike_incidents(attempt).count()
                return Response(
                    {
                        "received": True,
                        "duplicate": True,
                        "counts_as_strike": counts_as_strike,
                        "focus_offense_count": focus_count,
                        "incident_count": focus_count,
                        "auto_submitted": False,
                        "security_ticket_code": ticket_code,
                    },
                    status=status.HTTP_200_OK,
                )
        require_active(attempt)
        severity = (
            Incident.Severity.HIGH
            if kind in {
                Incident.Kind.CAMERA_LOST,
                Incident.Kind.MICROPHONE_LOST,
                Incident.Kind.PHONE_DETECTED,
                Incident.Kind.MULTIPLE_PEOPLE,
                Incident.Kind.VIRTUAL_CAMERA,
            }
            else Incident.Severity.MEDIUM
        )
        incident_values = {
            "attempt": attempt,
            "kind": kind,
            "duration_ms": values.get("duration_ms"),
            "description": Incident.Kind(kind).label,
            "severity": severity,
        }
        if event_id:
            incident, created = Incident.objects.get_or_create(
                client_event_id=event_id,
                defaults=incident_values,
            )
        else:
            incident = Incident.objects.create(**incident_values)
            created = True
        if incident.attempt_id != attempt.pk:
            raise ValidationError("El identificador del evento ya fue utilizado.")
        counts_as_strike = kind not in NON_STRIKE_KINDS
        security_ticket_code = None
        if counts_as_strike:
            security_ticket_code = f"SEC-PROCTOR-{attempt.pk}-{incident.pk}"
            TicketAtencion.objects.get_or_create(
                codigo=security_ticket_code,
                defaults={
                    "tipo": TicketAtencion.Tipo.PROCTOR,
                    "estudiante": attempt.student,
                    "intento": attempt,
                    "creado_por": request.user,
                },
            )
        auto_submitted = False
        focus_offense_count = strike_incidents(attempt).count()
        if focus_offense_count >= 3 and attempt.status == Attempt.Status.IN_PROGRESS:
            _finished, auto_submitted = finish_attempt(attempt.pk)
        return Response(
            {
                "_finished_attempt": auto_submitted,
                "received": True,
                "duplicate": not created,
                "counts_as_strike": counts_as_strike,
                "focus_offense_count": focus_offense_count,
                "incident_count": focus_offense_count,
                "auto_submitted": auto_submitted,
                "security_ticket_code": security_ticket_code,
            },
            status=status.HTTP_200_OK,
        )


class SubmitAttemptView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, attempt_id):
        require_student(request.user)
        attempt = get_object_or_404(Attempt, pk=attempt_id, student=request.user)
        finished, changed = finish_attempt(attempt.pk)
        if changed:
            create_report_safely(finished)
        return Response(
            {"submitted": True, "results_visible": finished.exam.results_visible,
             **({"score": str(finished.score), "percentage": str(finished.percentage)}
                if finished.exam.results_visible else {})}
        )
