"""Reinicio de datos para una prueba del sistema.

Borra la actividad (evaluaciones, intentos, tareas, notas, mensajes y tickets),
devuelve las contraseñas a la cédula y asigna Filosofía. Conserva usuarios, cursos,
materias y asignaciones docentes. No toca a los superusuarios.
"""

import logging
import unicodedata

from django.contrib.admin.models import LogEntry
from django.contrib.auth.hashers import PBKDF2PasswordHasher
from django.contrib.sessions.models import Session
from django.db import transaction

from apps.core.models import TicketAtencion
from apps.evaluaciones.academic import format_course_name
from apps.evaluaciones.models import (
    AsignacionDocente,
    Curso,
    EntregaTarea,
    Exam,
    InsumoCalificacion,
    Materia,
    RegistroCalificacion,
    Tarea,
)
from apps.intentos.models import Attempt
from apps.mensajeria.models import Mensaje
from apps.reportes.models import AttemptReport
from apps.usuarios.models import User

logger = logging.getLogger(__name__)

# El orden importa: primero lo que apunta a otros registros (relaciones PROTECT).
ACTIVITY_MODELS = (
    ("Informes de intentos", AttemptReport),
    ("Tickets", TicketAtencion),
    ("Intentos (con respuestas e incidencias)", Attempt),
    ("Calificaciones", RegistroCalificacion),
    ("Entregas de tareas", EntregaTarea),
    ("Insumos de calificación", InsumoCalificacion),
    ("Tareas", Tarea),
    ("Evaluaciones (con preguntas)", Exam),
    ("Mensajes", Mensaje),
    ("Historial del administrador", LogEntry),
)

# Pocas iteraciones para que restablecer cientos de cuentas no agote el tiempo de la
# petición. Django vuelve a cifrar con la fortaleza normal en el siguiente ingreso.
RESET_HASH_ITERATIONS = 20_000


def _plain(text):
    decomposed = unicodedata.normalize("NFKD", text or "")
    return decomposed.encode("ascii", "ignore").decode().lower().strip()


def activity_counts():
    return [(label, model.objects.count()) for label, model in ACTIVITY_MODELS]


def users_to_reset():
    return User.objects.filter(is_superuser=False).exclude(identification="")


def users_without_identification():
    return User.objects.filter(is_superuser=False, identification="")


def teachers():
    return User.objects.filter(rol=User.Role.TEACHER, is_active=True)


def suggested_teacher():
    matches = [
        user for user in teachers()
        if "layana" in _plain(f"{user.first_name} {user.last_name}")
    ]
    return matches[0] if len(matches) == 1 else None


def suggested_courses():
    return [
        course for course in Curso.objects.all()
        if _plain(format_course_name(course)).startswith("2o bgu informatica")
    ]


def assign_philosophy(teacher, courses):
    materia = next(
        (item for item in Materia.objects.all() if _plain(item.nombre) == "filosofia"),
        None,
    )
    if materia is None:
        code, number = "FILO", 2
        while Materia.objects.filter(codigo=code).exists():
            code, number = f"FILO{number}", number + 1
        materia = Materia.objects.create(nombre="Filosofía", codigo=code)
    for course in courses:
        # Un solo docente de Filosofía por curso.
        AsignacionDocente.objects.filter(materia=materia, curso=course).exclude(
            docente=teacher
        ).update(activo=False)
        AsignacionDocente.objects.update_or_create(
            docente=teacher, materia=materia, curso=course, defaults={"activo": True}
        )
    return materia


def reset_passwords():
    hasher = PBKDF2PasswordHasher()
    users = list(users_to_reset())
    for user in users:
        user.password = hasher.encode(
            user.identification, hasher.salt(), iterations=RESET_HASH_ITERATIONS
        )
        user.username = user.identification
        user.debe_cambiar_password = True
    User.objects.bulk_update(
        users, ["password", "username", "debe_cambiar_password"], batch_size=100
    )
    return len(users)


def _delete_files(files):
    for storage, name in files:
        try:
            storage.delete(name)
        except Exception:
            logger.warning("No se pudo borrar el archivo %s", name, exc_info=True)


def run(teacher, courses, keep_session_key=None):
    with transaction.atomic():
        files = [
            (field.storage, field.name)
            for model, attribute in (
                (AttemptReport, "pdf"),
                (Tarea, "archivo_adjunto"),
                (EntregaTarea, "archivo"),
                (Mensaje, "adjunto"),
            )
            for instance in model.objects.all()
            if (field := getattr(instance, attribute))
        ]
        deleted = activity_counts()
        for _label, model in ACTIVITY_MODELS:
            model.objects.all().delete()
        passwords = reset_passwords()
        assign_philosophy(teacher, courses)
        sessions = Session.objects.all()
        if keep_session_key:
            sessions = sessions.exclude(session_key=keep_session_key)
        sessions.delete()
        transaction.on_commit(lambda: _delete_files(files))
    return {"deleted": deleted, "passwords": passwords}
