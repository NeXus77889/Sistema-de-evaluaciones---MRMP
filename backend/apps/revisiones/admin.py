from django.contrib import admin

from .models import HistorialNota, SolicitudRevision


@admin.register(HistorialNota)
class HistorialNotaAdmin(admin.ModelAdmin):
    """Bitácora de solo lectura: nadie puede editar ni borrar el historial desde el Admin."""

    list_display = (
        "creado_en", "estudiante_nombre", "insumo_nombre", "materia_nombre",
        "nota_anterior", "nota_nueva", "usuario_nombre", "automatico",
    )
    list_filter = ("automatico", "trimestre", "parcial")
    search_fields = ("estudiante_nombre", "insumo_nombre", "usuario_nombre")
    date_hierarchy = "creado_en"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SolicitudRevision)
class SolicitudRevisionAdmin(admin.ModelAdmin):
    list_display = ("creada_en", "estudiante", "insumo", "nota_al_solicitar", "estado")
    list_filter = ("estado",)
    search_fields = ("estudiante__first_name", "estudiante__last_name", "insumo__nombre")
    raw_id_fields = ("estudiante", "insumo", "atendida_por")
