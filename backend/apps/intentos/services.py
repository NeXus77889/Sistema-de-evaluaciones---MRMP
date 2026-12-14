import logging
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from apps.monitoreo.services import assess_attempt
from apps.intentos.models import Answer, Attempt

logger = logging.getLogger(__name__)


def _round(value):
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def grade_answer(question, answer, options):
    """Puntos obtenidos en una pregunta de corrección automática.

    Devuelve None para las preguntas abiertas (las califica el docente).
    `options` son las opciones de la pregunta ya cargadas.
    """
    qtype = question.question_type
    if qtype == question.Type.OPEN:
        return None
    if answer is None:
        return Decimal("0")
    if qtype == question.Type.SINGLE:
        chosen = answer.selected_option
        ok = bool(chosen and chosen.question_id == question.pk and chosen.is_correct)
        return question.points if ok else Decimal("0")
    response = answer.response if isinstance(answer.response, dict) else {}
    if qtype == question.Type.MULTIPLE:
        valid = {option.pk: option.is_correct for option in options}
        chosen = {int(x) for x in response.get("options", []) if str(x).isdigit() and int(x) in valid}
        correct_total = sum(valid.values())
        if not correct_total:
            return Decimal("0")
        hits = sum(1 for pk in chosen if valid[pk])
        wrong = len(chosen) - hits
        ratio = max(0, hits - wrong) / correct_total
        return _round(question.points * Decimal(str(ratio)))
    if qtype == question.Type.MATCHING:
        pairs = response.get("pairs", {})
        if not isinstance(pairs, dict) or not options:
            return Decimal("0")
        hits = sum(1 for option in options if str(pairs.get(str(option.pk))) == str(option.pk))
        return _round(question.points * Decimal(hits) / Decimal(len(options)))
    return Decimal("0")


def recalculate_attempt(attempt):
    """Suma los puntos de cada respuesta y actualiza nota, porcentaje y estado de revisión."""
    total_points = attempt.exam.questions.aggregate(total=Sum("points"))["total"] or Decimal("0")
    # Una pregunta abierta sin texto no necesita revisión: vale 0.
    pending_exists = any(
        answer.points_awarded is None
        and isinstance(answer.response, dict)
        and str(answer.response.get("text", "")).strip()
        for answer in Answer.objects.filter(attempt=attempt, question__question_type="open")
    )
    earned = Answer.objects.filter(attempt=attempt).aggregate(t=Sum("points_awarded"))["t"] or Decimal("0")
    attempt.score = _round(earned)
    attempt.percentage = _round(earned * Decimal("100") / total_points) if total_points else Decimal("0.00")
    attempt.pending_review = pending_exists
    return attempt


@transaction.atomic
def finish_attempt(attempt_id):
    attempt = Attempt.objects.select_for_update().select_related("exam").get(pk=attempt_id)
    if attempt.status == Attempt.Status.SUBMITTED:
        return attempt, False

    answers = {
        answer.question_id: answer
        for answer in Answer.objects.filter(attempt=attempt).select_related("selected_option")
    }
    for question in attempt.exam.questions.prefetch_related("options"):
        answer = answers.get(question.pk)
        points = grade_answer(question, answer, list(question.options.all()))
        if (
            points is None
            and answer is not None
            and not (isinstance(answer.response, dict) and str(answer.response.get("text", "")).strip())
        ):
            points = Decimal("0")  # pregunta abierta sin texto: no hay nada que revisar
        if answer is not None and points is not None:
            answer.points_awarded = points
            answer.save(update_fields=["points_awarded", "updated_at"])
    recalculate_attempt(attempt)
    assessment = assess_attempt(attempt)
    attempt.suspicion_score = assessment.score
    attempt.suspicion_level = assessment.level
    attempt.status = Attempt.Status.SUBMITTED
    attempt.submitted_at = timezone.now()
    attempt.save(
        update_fields=[
            "score",
            "percentage",
            "pending_review",
            "suspicion_score",
            "suspicion_level",
            "status",
            "submitted_at",
        ]
    )
    from apps.evaluaciones.grading import sync_online_exam_attempt

    # Con respuestas abiertas pendientes la nota aún no es definitiva: no se envía a la
    # sábana hasta que el docente califique (ver `grade_open_answers`).
    if not attempt.pending_review:
        try:
            with transaction.atomic():
                sync_online_exam_attempt(attempt)
        except Exception:
            logger.exception("No se pudo sincronizar la nota del intento %s", attempt.pk)
    return attempt, True


@transaction.atomic
def grade_open_answers(attempt_id, grades):
    """Guarda la calificación del docente a respuestas abiertas.

    `grades` es {answer_id: (puntos, comentario)}. Los puntos no pueden superar el valor
    de la pregunta. Cuando ya no queda nada pendiente, la nota se envía a la sábana.
    """
    attempt = Attempt.objects.select_for_update().select_related("exam").get(pk=attempt_id)
    answers = Answer.objects.filter(
        attempt=attempt, pk__in=list(grades), question__question_type="open"
    ).select_related("question")
    for answer in answers:
        points, feedback = grades[answer.pk]
        points = max(Decimal("0"), min(Decimal(points), answer.question.points))
        answer.points_awarded = _round(points)
        answer.teacher_feedback = (feedback or "")[:2000]
        answer.save(update_fields=["points_awarded", "teacher_feedback", "updated_at"])
    # Respuestas abiertas vacías: 0 puntos para que el total quede completo.
    recalculate_attempt(attempt)
    attempt.save(update_fields=["score", "percentage", "pending_review"])
    if not attempt.pending_review and attempt.status == Attempt.Status.SUBMITTED:
        from apps.evaluaciones.grading import sync_online_exam_attempt

        try:
            with transaction.atomic():
                sync_online_exam_attempt(attempt)
        except Exception:
            logger.exception("No se pudo sincronizar la nota del intento %s", attempt.pk)
    return attempt
