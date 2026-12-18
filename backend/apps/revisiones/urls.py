from django.urls import path

from . import views

app_name = "revisiones"

urlpatterns = [
    path("historial/", views.historial_notas, name="historial"),
    path("revisiones/", views.bandeja_revisiones, name="bandeja"),
    path("revisiones/<int:solicitud_id>/responder/", views.responder_revision, name="responder"),
    path("mis-revisiones/", views.mis_revisiones, name="mis-revisiones"),
]
