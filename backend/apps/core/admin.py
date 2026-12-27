from django.contrib import admin
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from .models import TicketAtencion


@admin.register(TicketAtencion)
class TicketAtencionAdmin(admin.ModelAdmin):
    list_display = (
        "codigo",
        "tipo",
        "estado",
        "estudiante",
        "creado_en",
        "atendido_por",
        "atendido_en",
    )
    list_filter = ("tipo", "estado", "creado_en")
    actions = ("marcar_revisados",)
    search_fields = ("codigo", "estudiante__identification", "estudiante__email")
    readonly_fields = (
        "codigo",
        "tipo",
        "estado",
        "correo_contacto",
        "estudiante",
        "intento",
        "informe_asociado",
        "creado_por",
        "creado_en",
        "atendido_por",
        "atendido_en",
    )

    # Los de clave o usuario se cierran al atenderlos; los demás son avisos que basta con leer.
    TIPOS_SOLO_LECTURA = (TicketAtencion.Tipo.PROCTOR, TicketAtencion.Tipo.EXAM)

    def _resolver(self, request, tickets):
        return tickets.filter(estado=TicketAtencion.Estado.PENDIENTE).update(
            estado=TicketAtencion.Estado.RESUELTO,
            atendido_por=request.user,
            atendido_en=timezone.now(),
        )

    def change_view(self, request, object_id, form_url="", extra_context=None):
        ticket = self.get_object(request, object_id)
        if ticket and ticket.tipo in self.TIPOS_SOLO_LECTURA and self.has_change_permission(request, ticket):
            self._resolver(request, TicketAtencion.objects.filter(pk=ticket.pk))
        extra_context = {**(extra_context or {}), "show_save_and_continue": False}
        return super().change_view(request, object_id, form_url, extra_context)

    def response_change(self, request, obj):
        # El ticket es de solo lectura: al guardar se vuelve a la lista.
        return HttpResponseRedirect(reverse("admin:core_ticketatencion_changelist"))

    @admin.action(description="Marcar como revisados (incidencias y consultas)")
    def marcar_revisados(self, request, queryset):
        total = self._resolver(request, queryset.filter(tipo__in=self.TIPOS_SOLO_LECTURA))
        self.message_user(request, f"{total} ticket(s) marcados como revisados.")

    @admin.display(description="Informe de intento")
    def informe_asociado(self, ticket):
        if ticket.intento_id:
            url = reverse("report-download", args=[ticket.intento_id])
            return format_html(
                '<a class="button" href="{}" target="_blank" style="white-space:nowrap;display:inline-flex;align-items:center;justify-content:center;padding:6px 14px;font-size:11px;font-weight:700;line-height:1.2;text-decoration:none;border-radius:8px;">Descargar informe del intento</a>',
                url,
            )
        return "Este ticket no está asociado a un intento de evaluación."

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return request.user.is_superuser or request.user.has_perm("core.view_ticketatencion")

    def has_delete_permission(self, request, obj=None):
        return False