from django.conf import settings
from django.db import models
from django.utils import timezone


class Notificacion(models.Model):
    class Tipo(models.TextChoices):
        TAREA_NUEVA = "TAREA_NUEVA", "Nueva tarea"
        TAREA_ENTREGADA = "TAREA_ENTREGADA", "Tarea entregada"
        TAREA_CALIFICADA = "TAREA_CALIFICADA", "Tarea calificada"
        EVALUACION_APROBADA = "EVALUACION_APROBADA", "Evaluación aprobada"
        EVALUACION_DISPONIBLE = "EVALUACION_DISPONIBLE", "Evaluación disponible"
        EVALUACION_RETIRO = "EVALUACION_RETIRO", "Retiro por incidencias"
        REVISION_SOLICITADA = "REVISION_SOLICITADA", "Revisión de nota solicitada"
        REVISION_RESPONDIDA = "REVISION_RESPONDIDA", "Revisión de nota respondida"
        TICKET = "TICKET", "Ticket de atención"
        GENERAL = "GENERAL", "General"

    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notificaciones",
    )
    tipo = models.CharField(max_length=24, choices=Tipo.choices, default=Tipo.GENERAL)
    titulo = models.CharField(max_length=200)
    mensaje = models.TextField(blank=True)
    # Ruta interna (relativa) a la que lleva la notificación; nunca una URL externa.
    url = models.CharField(max_length=300, blank=True)
    # Evita duplicar el mismo aviso para el mismo usuario (por ejemplo, un retiro por incidencias).
    clave = models.CharField(max_length=120, blank=True, db_index=True)
    leida = models.BooleanField(default=False)
    creada_en = models.DateTimeField(auto_now_add=True)
    leida_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-creada_en", "-pk"]
        indexes = [
            models.Index(fields=["usuario", "leida", "-creada_en"], name="notif_usuario_leida_idx"),
        ]
        verbose_name = "notificación"
        verbose_name_plural = "notificaciones"

    def marcar_leida(self):
        if not self.leida:
            self.leida = True
            self.leida_en = timezone.now()
            self.save(update_fields=["leida", "leida_en"])

    def __str__(self):
        return f"{self.usuario}: {self.titulo}"
