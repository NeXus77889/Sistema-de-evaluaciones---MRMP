import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Notificacion",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "tipo",
                    models.CharField(
                        choices=[
                            ("TAREA_NUEVA", "Nueva tarea"),
                            ("TAREA_ENTREGADA", "Tarea entregada"),
                            ("TAREA_CALIFICADA", "Tarea calificada"),
                            ("EVALUACION_APROBADA", "Evaluación aprobada"),
                            ("EVALUACION_DISPONIBLE", "Evaluación disponible"),
                            ("EVALUACION_RETIRO", "Retiro por incidencias"),
                            ("GENERAL", "General"),
                        ],
                        default="GENERAL",
                        max_length=24,
                    ),
                ),
                ("titulo", models.CharField(max_length=200)),
                ("mensaje", models.TextField(blank=True)),
                ("url", models.CharField(blank=True, max_length=300)),
                ("clave", models.CharField(blank=True, db_index=True, max_length=120)),
                ("leida", models.BooleanField(default=False)),
                ("creada_en", models.DateTimeField(auto_now_add=True)),
                ("leida_en", models.DateTimeField(blank=True, null=True)),
                (
                    "usuario",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="notificaciones",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "verbose_name": "notificación",
                "verbose_name_plural": "notificaciones",
                "ordering": ["-creada_en", "-pk"],
                "indexes": [
                    models.Index(fields=["usuario", "leida", "-creada_en"], name="notif_usuario_leida_idx"),
                ],
            },
        ),
    ]
