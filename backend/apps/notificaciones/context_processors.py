from .models import Notificacion


def notificaciones_no_leidas(request):
    """Cantidad de notificaciones sin leer para la campana del menú."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"notificaciones_no_leidas": 0}
    try:
        total = Notificacion.objects.filter(usuario=user, leida=False).count()
    except Exception:
        total = 0
    return {"notificaciones_no_leidas": total}
