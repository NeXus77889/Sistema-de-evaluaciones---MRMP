import contextvars

_usuario_actual = contextvars.ContextVar("usuario_actual", default=None)


def obtener_usuario_actual():
    """Usuario de la petición en curso (None fuera de una petición web)."""
    return _usuario_actual.get()


class UsuarioActualMiddleware:
    """Guarda quién hace la petición para que el historial de notas sepa quién cambió qué.

    Debe ir después de AuthenticationMiddleware.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _usuario_actual.set(getattr(request, "user", None))
        try:
            return self.get_response(request)
        finally:
            _usuario_actual.reset(token)
