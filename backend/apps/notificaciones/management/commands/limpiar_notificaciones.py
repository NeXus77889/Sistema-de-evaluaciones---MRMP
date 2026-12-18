from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.notificaciones.models import Notificacion


class Command(BaseCommand):
    help = "Borra las notificaciones ya leídas con más de N días (por defecto 60)."

    def add_arguments(self, parser):
        parser.add_argument("--dias", type=int, default=60)

    def handle(self, *args, **options):
        limite = timezone.now() - timedelta(days=options["dias"])
        borradas, _ = Notificacion.objects.filter(leida=True, creada_en__lt=limite).delete()
        self.stdout.write(f"Notificaciones leídas eliminadas: {borradas}")
