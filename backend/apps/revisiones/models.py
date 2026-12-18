from django.conf import settings
from django.db import models


class HistorialNota(models.Model):
    """Bitácora de cambios de notas.

    Guarda identificadores y nombres como texto (sin claves foráneas) a propósito:
    así el historial se conserva aunque después se borre un insumo o un estudiante,
    y registrar un cambio nunca bloquea un borrado en cascada.
    """

    insumo_ref = models.BigIntegerField(db_index=True)
    insumo_nombre = models.CharField(max_length=150)
    curso_nombre = models.CharField(max_length=100, blank=True)
    materia_nombre = models.CharField(max_length=100, blank=True)
    trimestre = models.PositiveSmallIntegerField(null=True, blank=True)
    parcial = models.PositiveSmallIntegerField(null=True, blank=True)
    estudiante_ref = models.BigIntegerField(db_index=True)
    estudiante_nombre = models.CharField(max_length=200)
    nota_anterior = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)
    nota_nueva = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True)
    usuario_ref = models.BigIntegerField(null=True, blank=True)
    usuario_nombre = models.CharField(max_length=200, blank=True)
    # True cuando el cambio lo hizo el sistema (por ejemplo, una evaluación en línea
    # que se califica sola) y no una persona calificando.
    automatico = models.BooleanField(default=False)
    creado_en = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-creado_en", "-pk"]
        verbose_name = "cambio de nota"
        verbose_name_plural = "historial de notas"

    @property
    def tipo_cambio(self):
        if self.nota_anterior is None:
            return "Registrada"
        if self.nota_nueva is None:
            return "Eliminada"
        return "Modificada"

    def __str__(self):
        return f"{self.estudiante_nombre}: {self.nota_anterior} → {self.nota_nueva} ({self.insumo_nombre})"


class SolicitudRevision(models.Model):
    class Estado(models.TextChoices):
        PENDIENTE = "PENDIENTE", "Pendiente"
        ATENDIDA = "ATENDIDA", "Atendida"

    estudiante = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="solicitudes_revision",
    )
    insumo = models.ForeignKey(
        "evaluaciones.InsumoCalificacion",
        on_delete=models.CASCADE,
        related_name="solicitudes_revision",
    )
    nota_al_solicitar = models.DecimalField(max_digits=4, decimal_places=2)
    motivo = models.TextField(max_length=1000)
    estado = models.CharField(
        max_length=10, choices=Estado.choices, default=Estado.PENDIENTE, db_index=True
    )
    respuesta = models.TextField(blank=True, max_length=1000)
    atendida_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="revisiones_atendidas",
    )
    creada_en = models.DateTimeField(auto_now_add=True)
    atendida_en = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["estado", "-creada_en"]
        verbose_name = "solicitud de revisión"
        verbose_name_plural = "solicitudes de revisión"

    def __str__(self):
        return f"{self.estudiante} — {self.insumo.nombre} ({self.get_estado_display()})"
