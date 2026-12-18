import logging

from django.db import transaction

from .models import Notificacion

logger = logging.getLogger(__name__)


def notificar(usuarios, tipo, titulo, mensaje="", url="", clave=""):
    """Crea una notificación para cada usuario activo de ``usuarios``.

    Nunca lanza excepciones: un fallo al avisar no debe romper una calificación,
    una entrega o una evaluación. Devuelve cuántas notificaciones se crearon.
    Si se indica ``clave``, no se repite el aviso a quien ya lo recibió.
    """
    try:
        destinatarios = {}
        for usuario in usuarios:
            if usuario is not None and getattr(usuario, "pk", None) and usuario.is_active:
                destinatarios[usuario.pk] = usuario
        if not destinatarios:
            return 0

        if clave:
            ya_avisados = set(
                Notificacion.objects.filter(
                    usuario_id__in=destinatarios.keys(), tipo=tipo, clave=clave
                ).values_list("usuario_id", flat=True)
            )
            for pk in ya_avisados:
                destinatarios.pop(pk, None)
            if not destinatarios:
                return 0

        registros = [
            Notificacion(
                usuario_id=pk,
                tipo=tipo,
                titulo=str(titulo)[:200],
                mensaje=mensaje or "",
                url=(url or "")[:300],
                clave=(clave or "")[:120],
            )
            for pk in destinatarios
        ]
        # Savepoint propio: si falla, no deja rota la transacción de quien nos llamó.
        with transaction.atomic():
            Notificacion.objects.bulk_create(registros, batch_size=500)
        return len(registros)
    except Exception:
        logger.exception("No se pudo crear la notificación '%s'", titulo)
        return 0
