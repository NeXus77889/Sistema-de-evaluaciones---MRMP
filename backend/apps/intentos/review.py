"""Datos de revisión de un intento: respuestas por pregunta y resumen de conducta.

Los usan el informe PDF, el detalle de resultado y la pantalla de calificación del docente.
"""
from dataclasses import dataclass, field
from decimal import Decimal

from apps.intentos.models import Answer, Incident


@dataclass
class QuestionReview:
    number: int
    question: object
    type_label: str
    student_answer: str
    correct_answer: str
    points: Decimal | None
    max_points: Decimal
    status: str  # correct | partial | wrong | unanswered | pending
    feedback: str = ""
    answer: object = None
    details: list = field(default_factory=list)

    @property
    def status_label(self):
        return {
            "correct": "Correcta",
            "partial": "Parcial",
            "wrong": "Incorrecta",
            "unanswered": "Sin responder",
            "pending": "Pendiente de revisión",
        }[self.status]


def _chosen_ids(response, key):
    values = response.get(key, []) if isinstance(response, dict) else []
    return [int(v) for v in values if str(v).isdigit()]


def build_review(attempt):
    answers = {a.question_id: a for a in Answer.objects.filter(attempt=attempt).select_related("selected_option")}
    rows = []
    questions = attempt.exam.questions.prefetch_related("options")
    for number, question in enumerate(questions, start=1):
        options = list(question.options.all())
        by_id = {o.pk: o for o in options}
        answer = answers.get(question.pk)
        response = answer.response if answer and isinstance(answer.response, dict) else {}
        qtype = question.question_type
        details = []
        if qtype == question.Type.SINGLE:
            chosen = answer.selected_option if answer else None
            student = chosen.text if chosen else ""
            correct = "; ".join(o.text for o in options if o.is_correct)
        elif qtype == question.Type.MULTIPLE:
            student = "; ".join(by_id[i].text for i in _chosen_ids(response, "options") if i in by_id)
            correct = "; ".join(o.text for o in options if o.is_correct)
        elif qtype == question.Type.MATCHING:
            pairs = response.get("pairs", {}) if isinstance(response.get("pairs", {}), dict) else {}
            parts = []
            for o in options:
                chosen_right = by_id.get(int(pairs[str(o.pk)])) if str(o.pk) in pairs and str(pairs[str(o.pk)]).isdigit() else None
                shown = chosen_right.match_text if chosen_right else "(sin pareja)"
                parts.append(f"{o.text} → {shown}")
                details.append((o.text, shown, o.match_text, chosen_right is not None and chosen_right.pk == o.pk))
            student = "; ".join(parts) if pairs else ""
            correct = "; ".join(f"{o.text} → {o.match_text}" for o in options)
        else:
            student = str(response.get("text", "")).strip()
            correct = "Respuesta de criterio: la califica el docente."
        points = answer.points_awarded if answer else Decimal("0")
        if not student:
            status = "unanswered"
            points = Decimal("0") if points is None else points
        elif qtype == question.Type.OPEN and (answer is None or answer.points_awarded is None):
            status = "pending"
        elif points is None:
            status = "wrong"
        elif points >= question.points:
            status = "correct"
        elif points > 0:
            status = "partial"
        else:
            status = "wrong"
        rows.append(QuestionReview(
            number=number, question=question, type_label=question.get_question_type_display(),
            student_answer=student, correct_answer=correct, points=points,
            max_points=question.points, status=status,
            feedback=answer.teacher_feedback if answer else "", answer=answer, details=details,
        ))
    return rows


def _fmt(ms):
    seconds = int(round(ms / 1000))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes} min {seconds} s"
    if minutes:
        return f"{minutes} min {seconds} s"
    return f"{seconds} s"


def build_behavior_summary(attempt):
    incidents = list(attempt.incidents.all())
    away = [i for i in incidents if i.kind in (Incident.Kind.TAB_HIDDEN, Incident.Kind.WINDOW_BLUR)]
    total_ms = sum(i.duration_ms or 0 for i in away)
    longest = max((i.duration_ms or 0 for i in away), default=0)
    count = lambda kind: sum(1 for i in incidents if i.kind == kind)  # noqa: E731
    exam_ms = None
    if attempt.submitted_at:
        exam_ms = max(0, int((attempt.submitted_at - attempt.started_at).total_seconds() * 1000))
    return {
        "away_count": len(away),
        "away_total": _fmt(total_ms),
        "away_longest": _fmt(longest),
        "away_percent": round(total_ms * 100 / exam_ms, 1) if exam_ms else None,
        "exam_time": _fmt(exam_ms) if exam_ms is not None else "En curso",
        "multiple_screens": count(Incident.Kind.MULTIPLE_SCREENS),
        "copy_attempts": count(Incident.Kind.COPY_ATTEMPT),
        "capture_attempts": count(Incident.Kind.CAPTURE_ATTEMPT),
        "fullscreen_exits": count(Incident.Kind.FULLSCREEN_EXIT),
        "device_events": sum(
            count(k) for k in (
                Incident.Kind.CAMERA_LOST, Incident.Kind.MICROPHONE_LOST, Incident.Kind.CAMERA_MUTED,
                Incident.Kind.MICROPHONE_MUTED, Incident.Kind.DEVICE_DISABLED,
            )
        ),
        "phone_detected": count(Incident.Kind.PHONE_DETECTED),
        "face_missing": count(Incident.Kind.FACE_MISSING),
    }
