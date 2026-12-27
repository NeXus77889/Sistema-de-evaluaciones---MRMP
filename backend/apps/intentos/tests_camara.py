from django.test import SimpleTestCase

from apps.intentos.models import NON_STRIKE_KINDS, Incident
from apps.monitoreo.services import EVENT_WEIGHTS


class SenalesDeCamaraTests(SimpleTestCase):
    def test_todas_las_incidencias_puntuan_y_las_de_camara_no_retiran(self):
        self.assertEqual(set(EVENT_WEIGHTS), set(Incident.Kind.values))
        for kind in ("multiple_people", "looking_away", "notes_detected", "camera_blocked",
                     "camera_frozen", "voice_detected", "virtual_camera", "monitor_unavailable"):
            self.assertIn(kind, NON_STRIKE_KINDS)
