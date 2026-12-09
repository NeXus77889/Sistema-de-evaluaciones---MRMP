import importlib
import json
from datetime import timedelta

from django.apps import apps
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.evaluaciones.models import AsignacionDocente, Curso, Exam, Materia
from apps.intentos.models import Attempt
from apps.usuarios.models import User

migration = importlib.import_module("apps.core.migrations.0003_claves_a_cedula_y_filosofia")


@override_settings(SECURE_SSL_REDIRECT=False)
class SchoolTestFlowTests(TestCase):
    def make_user(self, cedula, role, **extra):
        return User.objects.create_user(
            username=cedula, identification=cedula, email=f"{cedula}@example.com",
            password="ClaveVieja!2026", rol=role, debe_cambiar_password=False, **extra,
        )

    def setUp(self):
        cache.clear()
        self.root = User.objects.create_superuser("root", "root@example.com", "ClaveRoot!2026")
        self.admin = self.make_user("0900000009", User.Role.ADMINISTRATOR)
        self.teacher = self.make_user(
            "0900000001", User.Role.TEACHER, first_name="Santiago", last_name="Layana"
        )
        self.course = Curso.objects.create(nombre="Segundo Curso Informática A", codigo="2-INF-A")
        self.students = [self.make_user(f"09100000{n:02d}", User.Role.STUDENT) for n in range(27)]
        self.course.estudiantes.add(*self.students)

    def run_migration(self):
        migration.reset_passwords(apps, None)
        migration.assign_philosophy(apps, None)

    def login_and_change(self, user):
        self.client.logout()
        response = self.client.post(
            reverse("login"), {"username": user.identification, "password": user.identification}
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.post(reverse("password-change"), {
            "old_password": user.identification,
            "new_password1": "Nueva!Clave2026", "new_password2": "Nueva!Clave2026",
        })
        self.assertEqual(response.status_code, 302)

    def create_exam(self, **extra):
        philosophy = Materia.objects.get(nombre="Filosofía")
        self.login_and_change(self.teacher)
        response = self.client.post(reverse("exam-create"), {
            "title": "Filosofía 1", "materia": philosophy.pk, "cursos": [self.course.pk],
            "trimestre": 1, "parcial": 1, "duration_minutes": 20,
            "available_from": timezone.localtime(timezone.now() - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M"),
            "published": "on",
            "questions_json": json.dumps([{"text": "¿?", "points": "1", "options": [
                {"text": "a", "correct": True}, {"text": "b", "correct": False}]}]),
            **extra,
        })
        self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
        exam = Exam.objects.get(title="Filosofía 1")
        self.client.force_login(self.root)
        self.client.post(
            reverse("admin-toggle-aprobacion-evaluacion", args=[exam.pk]), {"accion": "aprobar"}
        )
        exam.refresh_from_db()
        return exam

    def start(self, exam, **body):
        return self.client.post(
            reverse("attempt-start", args=[exam.pk]), body, content_type="application/json"
        )

    def test_migration_resets_teachers_and_students_but_never_admins(self):
        self.run_migration()
        for user, password in (
            (self.root, "ClaveRoot!2026"),
            (self.admin, "ClaveVieja!2026"),
            (self.teacher, self.teacher.identification),
            (self.students[0], self.students[0].identification),
        ):
            user.refresh_from_db()
            self.assertTrue(user.check_password(password), user.username)
        self.assertTrue(AsignacionDocente.objects.filter(
            materia__nombre="Filosofía", curso=self.course, docente=self.teacher
        ).exists())

    def test_27_students_take_exam_without_camera(self):
        self.run_migration()
        exam = self.create_exam(allow_without_camera="on")
        self.assertEqual(len(exam.without_camera_code), 6)
        question = exam.questions.get()
        for student in self.students:
            self.login_and_change(student)
            self.assertContains(
                self.client.get(reverse("exam-launch", args=[exam.pk])), "begin-without-camera"
            )
            self.assertEqual(self.start(exam, without_camera=True, code="MAL").status_code, 400)
            started = self.start(exam, without_camera=True, code=exam.without_camera_code.lower())
            self.assertEqual(started.status_code, 201, started.content)
            attempt_id = started.json()["attempt_id"]
            self.client.post(
                reverse("attempt-answer", args=[attempt_id]),
                {"question_id": question.pk, "option_id": question.options.get(is_correct=True).pk},
                content_type="application/json",
            )
            self.assertEqual(self.client.post(reverse("attempt-submit", args=[attempt_id])).status_code, 200)
        self.assertEqual(
            Attempt.objects.filter(exam=exam, status="submitted", score=1, without_camera=True).count(), 27
        )
        self.teacher.refresh_from_db()
        self.client.force_login(self.teacher)
        results = self.client.get(reverse("exam-results", args=[exam.pk]))
        self.assertContains(results, exam.without_camera_code)
        self.assertContains(results, "Sin cámara")

    def test_only_authorized_students_can_skip_camera(self):
        self.run_migration()
        allowed, other = self.students[:2]
        exam = self.create_exam(without_camera_students=[allowed.pk])
        self.login_and_change(other)
        self.assertNotContains(
            self.client.get(reverse("exam-launch", args=[exam.pk])), "begin-without-camera"
        )
        self.assertEqual(
            self.start(exam, without_camera=True, code=exam.without_camera_code).status_code, 403
        )
        self.login_and_change(allowed)
        self.assertEqual(
            self.start(exam, without_camera=True, code=exam.without_camera_code).status_code, 201
        )

    def test_shared_school_ip_is_not_locked_by_a_few_mistakes(self):
        for number in range(40):
            self.client.post(reverse("login"), {"username": f"x{number}", "password": "mala"})
        response = self.client.post(
            reverse("login"),
            {"username": self.students[0].identification, "password": "ClaveVieja!2026"},
        )
        self.assertEqual(response.status_code, 302)

    def test_state_reports_remaining_seconds(self):
        self.run_migration()
        exam = self.create_exam(allow_without_camera="on")
        self.login_and_change(self.students[0])
        attempt_id = self.start(exam, without_camera=True, code=exam.without_camera_code).json()["attempt_id"]
        remaining = self.client.get(reverse("attempt-state", args=[attempt_id])).json()["remaining_seconds"]
        self.assertTrue(1100 < remaining <= 1200, remaining)

    def test_bad_filters_and_inactive_assignment_do_not_crash(self):
        self.run_migration()
        exam = self.create_exam()
        self.teacher.refresh_from_db()
        self.client.force_login(self.teacher)
        for name in ("docente-calificaciones-matrix", "docente-tareas-list"):
            self.assertEqual(self.client.get(reverse(name) + "?curso=abc&materia=zz").status_code, 200)
        AsignacionDocente.objects.update(activo=False)
        self.client.force_login(self.root)
        response = self.client.post(
            reverse("admin-toggle-aprobacion-evaluacion", args=[exam.pk]), {"accion": "desaprobar"}
        )
        self.assertEqual(response.status_code, 302)

    def test_temporary_password_is_not_rehashed_on_login_but_new_one_is_strong(self):
        self.run_migration()
        student = self.students[0]
        student.refresh_from_db()
        before = student.password
        self.client.post(
            reverse("login"), {"username": student.identification, "password": student.identification}
        )
        student.refresh_from_db()
        self.assertEqual(student.password, before)
        self.login_and_change(student)
        student.refresh_from_db()
        self.assertNotEqual(student.password, before)
        self.assertNotIn("$20000$", student.password)
