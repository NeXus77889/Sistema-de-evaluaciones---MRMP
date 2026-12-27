from django.conf import settings
from django.core.validators import MaxValueValidator
from django.db import models
from django.db.models import Q


class Attempt(models.Model):
    class Status(models.TextChoices):
        IN_PROGRESS = "in_progress", "En curso"
        SUBMITTED = "submitted", "Entregado"

    exam = models.ForeignKey("evaluaciones.Exam", on_delete=models.PROTECT, related_name="attempts")
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="attempts",
        limit_choices_to={"rol": "ESTUDIANTE"},
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.IN_PROGRESS)
    started_at = models.DateTimeField()
    submitted_at = models.DateTimeField(null=True, blank=True)
    score = models.DecimalField(max_digits=9, decimal_places=2, null=True, blank=True)
    percentage = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    suspicion_score = models.PositiveSmallIntegerField(null=True, blank=True)
    suspicion_level = models.CharField(max_length=8, blank=True)
    # Solo se llena cuando la evaluación tiene activada la detección de IPs cercanas.
    ip_address = models.GenericIPAddressField(null=True, blank=True, verbose_name="IP al iniciar")
    without_camera = models.BooleanField(default=False, verbose_name="Rendido sin cámara")
    # True mientras haya respuestas abiertas (criterio/reflexiva) sin calificar por el docente.
    pending_review = models.BooleanField(default=False, verbose_name="Pendiente de revisión del docente")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-started_at"]
        verbose_name = "intento de evaluación"
        verbose_name_plural = "intentos de evaluación"
        constraints = [
            models.UniqueConstraint(fields=["exam", "student"], name="one_attempt_per_exam_student"),
            models.CheckConstraint(
                condition=Q(suspicion_score__isnull=True) | Q(suspicion_score__lte=100),
                name="attempt_suspicion_score_lte_100",
            ),
        ]

    @property
    def deadline(self):
        from datetime import timedelta

        return self.started_at + timedelta(minutes=self.exam.duration_minutes)

    def __str__(self):
        return f"{self.student} - {self.exam}"


class Answer(models.Model):
    attempt = models.ForeignKey(Attempt, on_delete=models.CASCADE, related_name="answers")
    question = models.ForeignKey("evaluaciones.Question", on_delete=models.PROTECT, related_name="answers")
    selected_option = models.ForeignKey(
        "evaluaciones.Option",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="selected_answers",
    )
    # Selección múltiple: {"options": [ids]}; relación: {"pairs": {"<id izq>": <id der>}};
    # criterio/reflexiva: {"text": "..."}. La selección única usa `selected_option`.
    response = models.JSONField(null=True, blank=True)
    points_awarded = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    teacher_feedback = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["attempt", "question"], name="one_answer_per_question")]

    def __str__(self):
        return f"{self.attempt}: {self.question}"


class Incident(models.Model):
    class Kind(models.TextChoices):
        TAB_HIDDEN = "tab_hidden", "Pestaña no visible"
        WINDOW_BLUR = "window_blur", "Pérdida de foco"
        CAMERA_LOST = "camera_lost", "Cámara desconectada"
        MICROPHONE_LOST = "microphone_lost", "Micrófono desconectado"
        CAMERA_MUTED = "camera_muted", "Cámara desactivada"
        MICROPHONE_MUTED = "microphone_muted", "Micrófono desactivado"
        FULLSCREEN_EXIT = "fullscreen_exit", "Salida de pantalla completa"
        DEVICE_DISABLED = "device_disabled", "Cámara o micrófono desactivado"
        FACE_MISSING = "face_missing", "Rostro no detectado"
        PHONE_DETECTED = "phone_detected", "Teléfono detectado"
        MULTIPLE_SCREENS = "multiple_screens", "Varias pantallas conectadas"
        COPY_ATTEMPT = "copy_attempt", "Intento de copiar, pegar o abrir menú"
        CAPTURE_ATTEMPT = "capture_attempt", "Intento de captura de pantalla"
        MULTIPLE_PEOPLE = "multiple_people", "Más de una persona en cámara"
        LOOKING_AWAY = "looking_away", "Mirada fuera de la pantalla"
        NOTES_DETECTED = "notes_detected", "Libro o apuntes detectados"
        CAMERA_BLOCKED = "camera_blocked", "Cámara tapada o sin luz"
        CAMERA_FROZEN = "camera_frozen", "Imagen de cámara congelada"
        VOICE_DETECTED = "voice_detected", "Voces detectadas"
        VIRTUAL_CAMERA = "virtual_camera", "Cámara virtual"
        MONITOR_UNAVAILABLE = "monitor_unavailable", "Detección por cámara no disponible"

    class Severity(models.TextChoices):
        LOW = "low", "Baja"
        MEDIUM = "medium", "Media"
        HIGH = "high", "Alta"

    attempt = models.ForeignKey(Attempt, on_delete=models.CASCADE, related_name="incidents")
    kind = models.CharField(max_length=24, choices=Kind.choices)
    occurred_at = models.DateTimeField(auto_now_add=True)
    duration_ms = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MaxValueValidator(86_400_000)],
    )
    description = models.CharField(max_length=240)
    severity = models.CharField(max_length=8, choices=Severity.choices)
    client_event_id = models.UUIDField(null=True, blank=True, unique=True)

    class Meta:
        ordering = ["occurred_at", "id"]
        indexes = [models.Index(fields=["attempt", "kind"])]

    def __str__(self):
        return f"{self.get_kind_display()} ({self.occurred_at:%Y-%m-%d %H:%M:%S})"


# Detecciones automáticas por cámara: se registran y puntúan en el informe, pero no suman
# a las 3 infracciones que retiran al estudiante ni generan tickets, porque pueden dar
# falsos positivos.
NON_STRIKE_KINDS = frozenset({
    Incident.Kind.PHONE_DETECTED,
    Incident.Kind.FACE_MISSING,
    Incident.Kind.MULTIPLE_SCREENS,
    Incident.Kind.COPY_ATTEMPT,
    Incident.Kind.CAPTURE_ATTEMPT,
    Incident.Kind.MULTIPLE_PEOPLE,
    Incident.Kind.LOOKING_AWAY,
    Incident.Kind.NOTES_DETECTED,
    Incident.Kind.CAMERA_BLOCKED,
    Incident.Kind.CAMERA_FROZEN,
    Incident.Kind.VOICE_DETECTED,
    Incident.Kind.VIRTUAL_CAMERA,
    Incident.Kind.MONITOR_UNAVAILABLE,
})


def strike_incidents(attempt):
    """Incidencias que cuentan para el límite de 3 infracciones."""
    return Incident.objects.filter(attempt=attempt).exclude(kind__in=NON_STRIKE_KINDS)


class IncidentReview(models.Model):
    incident = models.ForeignKey(Incident, on_delete=models.CASCADE, related_name="reviews")
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="reviewed_incidents",
    )
    reviewed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["incident", "reviewer"], name="one_incident_review_per_user")
        ]
        ordering = ["-reviewed_at"]

    def __str__(self):
        return f"Incidencia {self.incident_id} revisada por {self.reviewer_id}"
