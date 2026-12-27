from django.test import TestCase
from django.urls import reverse

from apps.core.models import TicketAtencion
from apps.notificaciones.models import Notificacion
from apps.usuarios.models import User


class ContadoresTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("adm", "adm@x.ec", "x")
        self.admin.debe_cambiar_password = False
        self.admin.save()
        self.client.force_login(self.admin)

    def test_abrir_ticket_de_incidencia_baja_el_contador(self):
        ticket = TicketAtencion.objects.create(codigo="P-1", tipo=TicketAtencion.Tipo.PROCTOR)
        clave = TicketAtencion.objects.create(codigo="C-1", tipo=TicketAtencion.Tipo.PASSWORD)
        for t in (ticket, clave):
            self.client.get(reverse("admin:core_ticketatencion_change", args=[t.pk]))
        ticket.refresh_from_db()
        clave.refresh_from_db()
        self.assertEqual(ticket.estado, TicketAtencion.Estado.RESUELTO)
        self.assertEqual(clave.estado, TicketAtencion.Estado.PENDIENTE)

    def test_visitar_la_pagina_del_aviso_lo_marca_leido(self):
        url = reverse("docente-tareas-list")
        aviso = Notificacion.objects.create(
            usuario=self.admin, tipo=Notificacion.Tipo.TAREA_NUEVA, titulo="t", url=url
        )
        self.client.get(url)
        aviso.refresh_from_db()
        self.assertTrue(aviso.leida)
