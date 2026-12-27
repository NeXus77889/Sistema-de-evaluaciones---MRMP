from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from apps.core.models import TicketAtencion
from apps.notificaciones.models import Notificacion
from apps.usuarios.models import User


class TicketClaveTests(TestCase):
    def setUp(self):
        cache.clear()
        self.alumno = User.objects.create_user(
            username="0900000001", identification="0900000001", email="a@x.ec", password="vieja-123-clave"
        )
        self.secretaria = User.objects.create_user(
            username="sec", email="s@x.ec", password="x", rol=User.Role.ADMINISTRATOR,
            debe_cambiar_password=False,
        )

    def _pedir(self, cedula):
        return self.client.post(reverse("ticket-request"), {"cedula": cedula}).context["codigo"]

    def test_flujo_completo(self):
        codigo = self._pedir("0900000001")
        self.assertEqual(self._pedir("0900000001"), codigo)
        self.assertEqual(TicketAtencion.objects.count(), 1)
        aviso = Notificacion.objects.get(usuario=self.secretaria)
        self.assertIn(codigo, aviso.mensaje)

        self.client.force_login(self.secretaria)
        self.assertContains(self.client.get(aviso.url), codigo)
        respuesta = self.client.post(reverse("ticket-attention"), {"codigo": codigo.lower()})
        ticket = TicketAtencion.objects.get()
        self.assertRedirects(respuesta, reverse("ticket-password", args=[ticket.pk]))
        self.client.post(respuesta.url, {"usar_cedula": "1"})
        self.alumno.refresh_from_db()
        ticket.refresh_from_db()
        self.assertTrue(self.alumno.check_password("0900000001"))
        self.assertTrue(self.alumno.debe_cambiar_password)
        self.assertEqual(ticket.estado, TicketAtencion.Estado.RESUELTO)

    def test_cedula_inexistente_y_admin_no_crean_ticket(self):
        self.secretaria.identification = "0900000009"
        self.secretaria.save()
        self.assertTrue(self._pedir("0911111111").startswith("SEC-PASS-"))
        self.assertTrue(self._pedir("0900000009").startswith("SEC-PASS-"))
        self.assertFalse(TicketAtencion.objects.exists())
