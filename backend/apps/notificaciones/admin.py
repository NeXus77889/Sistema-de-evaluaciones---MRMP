from django.contrib import admin

from .models import Notificacion


@admin.register(Notificacion)
class NotificacionAdmin(admin.ModelAdmin):
    list_display = ("usuario", "tipo", "titulo", "leida", "creada_en")
    list_filter = ("tipo", "leida")
    search_fields = ("usuario__username", "usuario__first_name", "usuario__last_name", "titulo")
    raw_id_fields = ("usuario",)
    date_hierarchy = "creada_en"
