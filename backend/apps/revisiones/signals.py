"""Registra en el historial cada vez que una nota se crea, cambia o se elimina.

Se engancha a ``RegistroCalificacion`` con señales, así queda cubierto sin importar
desde dónde se califique (sábana, tareas, evaluaciones en línea, admin).
"""

import logging

from django.db import transaction
from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from apps.evaluaciones.models import RegistroCalificacion
from apps.usuarios.models import User

from .middleware import obtener_usuario_actual
from .models import HistorialNota

logger = logging.getLogger(__name__)


def _nombre(usuario):
    return (usuario.get_full_name() or usuario.username)[:200]


def _registrar(registro, anterior, nueva):
    try:
        insumo = registro.insumo
        estudiante = registro.estudiante
        actual = obtener_usuario_actual()
        hay_persona = actual is not None and getattr(actual, "is_authenticated", False)
        # Un estudiante nunca califica: si la petición es suya, el cambio fue automático.
        automatico = (not hay_persona) or actual.rol == User.Role.STUDENT
        with transaction.atomic():
            HistorialNota.objects.create(
                insumo_ref=insumo.pk,
                insumo_nombre=insumo.nombre[:150],
                curso_nombre=str(insumo.curso)[:100],
                materia_nombre=str(insumo.materia)[:100],
                trimestre=insumo.trimestre,
                parcial=insumo.parcial,
                estudiante_ref=estudiante.pk,
                estudiante_nombre=_nombre(estudiante),
                nota_anterior=anterior,
                nota_nueva=nueva,
                usuario_ref=actual.pk if hay_persona else None,
                usuario_nombre=_nombre(actual) if hay_persona else "",
                automatico=automatico,
            )
    except Exception:
        # El historial nunca debe impedir que se guarde una nota.
        logger.exception("No se pudo registrar el historial de la nota %s", registro.pk)


@receiver(pre_save, sender=RegistroCalificacion)
def recordar_nota_anterior(sender, instance, raw=False, **kwargs):
    instance._hist_nota_anterior = None
    if raw or not instance.pk:
        return
    instance._hist_nota_anterior = (
        RegistroCalificacion.objects.filter(pk=instance.pk).values_list("nota", flat=True).first()
    )


@receiver(post_save, sender=RegistroCalificacion)
def registrar_cambio_de_nota(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    anterior = getattr(instance, "_hist_nota_anterior", None)
    if created or anterior != instance.nota:
        _registrar(instance, anterior, instance.nota)


@receiver(post_delete, sender=RegistroCalificacion)
def registrar_nota_eliminada(sender, instance, **kwargs):
    # También cubre el borrado de un insumo completo: cada nota que desaparece queda
    # registrada como eliminada. El historial no usa claves foráneas, así que no bloquea
    # ese borrado.
    _registrar(instance, instance.nota, None)
