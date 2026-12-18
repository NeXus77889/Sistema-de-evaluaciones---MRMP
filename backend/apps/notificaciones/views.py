from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .models import Notificacion


@login_required
def lista(request):
    solo_no_leidas = request.GET.get("filtro") == "no_leidas"
    notificaciones = Notificacion.objects.filter(usuario=request.user)
    if solo_no_leidas:
        notificaciones = notificaciones.filter(leida=False)
    pagina = Paginator(notificaciones, 20).get_page(request.GET.get("page"))
    return render(
        request,
        "notificaciones/lista.html",
        {"pagina": pagina, "solo_no_leidas": solo_no_leidas},
    )


@login_required
@require_POST
def abrir(request, notificacion_id):
    """Marca la notificación como leída y lleva al usuario a donde corresponde."""
    notificacion = get_object_or_404(Notificacion, pk=notificacion_id, usuario=request.user)
    notificacion.marcar_leida()
    destino = notificacion.url
    # Solo rutas internas: sin host, así que no se puede redirigir fuera del sitio.
    if destino and url_has_allowed_host_and_scheme(destino, allowed_hosts=None):
        return redirect(destino)
    return redirect("notificaciones:lista")


@login_required
@require_POST
def marcar_todas(request):
    Notificacion.objects.filter(usuario=request.user, leida=False).update(
        leida=True, leida_en=timezone.now()
    )
    return redirect("notificaciones:lista")
