from django.urls import path

from . import views

app_name = "notificaciones"

urlpatterns = [
    path("", views.lista, name="lista"),
    path("<int:notificacion_id>/abrir/", views.abrir, name="abrir"),
    path("marcar-todas/", views.marcar_todas, name="marcar-todas"),
]
