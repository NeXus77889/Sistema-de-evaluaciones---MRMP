from django.apps import AppConfig


class RevisionesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.revisiones"
    verbose_name = "Historial y revisión de notas"

    def ready(self):
        from . import signals  # noqa: F401
