"""Cambios de datos que se aplican una sola vez al desplegar (no borra nada).

1. Devuelve a la cédula las contraseñas de docentes y estudiantes (con cambio obligatorio).
   No toca superusuarios, cuentas con rol Administrador ni cuentas de staff.
2. Asigna Filosofía de segundo de Informática al docente Santiago Layana, si ya existe.
   No crea usuarios.
"""

import unicodedata

from django.contrib.auth.hashers import PBKDF2PasswordHasher
from django.db import migrations

from apps.evaluaciones.academic import format_course_name

# Pocas iteraciones para que el despliegue sea rápido; Django vuelve a cifrar con la
# fortaleza normal cuando cada persona inicia sesión.
ITERATIONS = 20_000


def _plain(text):
    decomposed = unicodedata.normalize("NFKD", text or "")
    return decomposed.encode("ascii", "ignore").decode().lower().strip()


def reset_passwords(apps, schema_editor):
    User = apps.get_model("usuarios", "User")
    hasher = PBKDF2PasswordHasher()
    users = list(
        User.objects.filter(
            rol__in=["DOCENTE", "ESTUDIANTE"], is_superuser=False, is_staff=False
        ).exclude(identification="")
    )
    for user in users:
        user.password = hasher.encode(user.identification, hasher.salt(), iterations=ITERATIONS)
        user.debe_cambiar_password = True
    User.objects.bulk_update(users, ["password", "debe_cambiar_password"], batch_size=100)
    if users:
        print(f"\n  Contraseñas restablecidas a la cédula: {len(users)}")


def assign_philosophy(apps, schema_editor):
    User = apps.get_model("usuarios", "User")
    Curso = apps.get_model("evaluaciones", "Curso")
    Materia = apps.get_model("evaluaciones", "Materia")
    AsignacionDocente = apps.get_model("evaluaciones", "AsignacionDocente")

    courses = [
        course for course in Curso.objects.all()
        if _plain(format_course_name(course)).startswith("2o bgu informatica")
    ]
    if not courses:
        if Curso.objects.exists():
            print("\n  AVISO: no se encontró segundo de Informática; asigna Filosofía en el Admin.")
        return

    materia = next(
        (item for item in Materia.objects.all() if _plain(item.nombre) == "filosofia"), None
    )
    if materia is None:
        code, number = "FILO", 2
        while Materia.objects.filter(codigo=code).exists():
            code, number = f"FILO{number}", number + 1
        materia = Materia.objects.create(nombre="Filosofía", codigo=code)

    matches = [
        user for user in User.objects.filter(rol="DOCENTE", is_active=True)
        if "layana" in _plain(f"{user.first_name} {user.last_name}")
    ]
    if len(matches) > 1:
        matches = [user for user in matches if "santiago" in _plain(user.first_name + " " + user.last_name)]
    if len(matches) != 1:
        print("\n  AVISO: no se encontró un único docente Santiago Layana; asigna Filosofía en el Admin.")
        return

    for course in courses:
        AsignacionDocente.objects.filter(materia=materia, curso=course).exclude(
            docente=matches[0]
        ).update(activo=False)
        AsignacionDocente.objects.update_or_create(
            docente=matches[0], materia=materia, curso=course, defaults={"activo": True}
        )
    print(f"\n  Filosofía asignada a {matches[0].first_name} {matches[0].last_name} en {len(courses)} curso(s).")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0002_ticket_proctor_type"),
        ("usuarios", "0003_username_matches_identification"),
        ("evaluaciones", "0017_remove_exam_demo_mode"),
    ]

    operations = [
        migrations.RunPython(reset_passwords, migrations.RunPython.noop),
        migrations.RunPython(assign_philosophy, migrations.RunPython.noop),
    ]
