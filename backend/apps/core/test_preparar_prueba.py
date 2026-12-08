import json
from datetime import timedelta

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.evaluaciones.models import AsignacionDocente, Curso, Exam, Materia
from apps.intentos.models import Attempt
from apps.usuarios.models import User


@override_settings(SECURE_SSL_REDIRECT=False)
class PrepareTestFlowTests(TestCase):
    def make_user(self, cedula, role, **extra):
        return User.objects.create_user(
            username=cedula, identification=cedula, email=f"{cedula}@example.com",
            password="ClaveVieja!2026", rol=role, debe_cambiar_password=False, **extra,
        )

    def setUp(self):
        cache.clear()
        self.root = User.objects.create_superuser("root", "root@example.com", "ClaveRoot!2026")
        self.teacher = self.make_user(
            "0900000001", User.Role.TEACHER, first_name="Santiago", last_name="Layana"
        )
        self.course = Curso.objects.create(nombre="Segundo Curso Informática A", codigo="2-INF-A")
        self.other_course = Curso.objects.create(nombre="Primero Ciencias A", codigo="1-CIEN-A")
        self.students = [self.make_user(f"09100000{n:02d}", User.Role.STUDENT) for n in range(27)]
        self.course.estudiantes.add(*self.students)
        subject = Materia.objects.create(nombre="Historia", codigo="HIS")
        AsignacionDocente.objects.create(docente=self.teacher, materia=subject, curso=self.course)
        self.old_exam = Exam.objects.create(
            teacher=self.teacher, materia=subject, curso=self.course, title="Vieja",
            duration_minutes=10, available_from=timezone.now(),
        )
        Attempt.objects.create(exam=self.old_exam, student=self.students[0], started_at=timezone.now())

    def prepare(self, confirmation="BORRAR"):
        self.client.force_login(self.root)
        return self.client.post(reverse("prepare-test"), {
            "docente": self.teacher.pk, "cursos": [self.course.pk], "confirmacion": confirmation,
        })

    def test_page_suggests_teacher_and_course(self):
        self.client.force_login(self.root)
        response = self.client.get(reverse("prepare-test"))
        self.assertEqual(response.context["selected_teacher"], self.teacher.pk)
        self.assertEqual(response.context["selected_courses"], {self.course.pk})

    def test_requires_superuser_and_confirmation(self):
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(reverse("prepare-test")).status_code, 403)
        self.prepare(confirmation="no")
        self.assertEqual(Exam.objects.count(), 1)

    def test_full_flow_after_reset_with_27_students(self):
        self.assertEqual(self.prepare().status_code, 200)
        self.assertFalse(Exam.objects.exists())
        self.assertFalse(Attempt.objects.exists())
        self.assertEqual(self.course.estudiantes.count(), 27)
        philosophy = Materia.objects.get(nombre="Filosofía")
        self.assertTrue(AsignacionDocente.objects.filter(
            materia=philosophy, curso=self.course, docente=self.teacher, activo=True
        ).exists())
        self.root.refresh_from_db()
        self.assertTrue(self.root.check_password("ClaveRoot!2026"))

        # El docente entra con su cédula, cambia la clave y crea la evaluación.
        self.client.logout()
        self.login_and_change(self.teacher)
        response = self.client.post(reverse("exam-create"), {
            "title": "Filosofía 1", "materia": philosophy.pk, "cursos": [self.course.pk],
            "trimestre": 1, "parcial": 1, "duration_minutes": 20,
            "available_from": timezone.localtime(timezone.now() - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M"),
            "published": "on",
            "questions_json": json.dumps([{"text": "¿?", "points": "1", "options": [
                {"text": "a", "correct": True}, {"text": "b", "correct": False}]}]),
        })
        self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
        exam = Exam.objects.get(title="Filosofía 1")

        self.client.force_login(self.root)
        self.client.post(
            reverse("admin-toggle-aprobacion-evaluacion", args=[exam.pk]), {"accion": "aprobar"}
        )

        question = exam.questions.get()
        for student in self.students:
            self.client.logout()
            self.login_and_change(student)
            start = self.client.post(reverse("attempt-start", args=[exam.pk]))
            self.assertEqual(start.status_code, 201, start.content)
            attempt_id = start.json()["attempt_id"]
            self.client.post(
                reverse("attempt-answer", args=[attempt_id]),
                {"question_id": question.pk, "option_id": question.options.get(is_correct=True).pk},
                content_type="application/json",
            )
            finish = self.client.post(reverse("attempt-submit", args=[attempt_id]))
            self.assertEqual(finish.status_code, 200, finish.content)
        self.assertEqual(Attempt.objects.filter(exam=exam, status="submitted", score=1).count(), 27)

    def login_and_change(self, user):
        response = self.client.post(
            reverse("login"), {"username": user.identification, "password": user.identification}
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.post(reverse("password-change"), {
            "old_password": user.identification,
            "new_password1": "Nueva!Clave2026", "new_password2": "Nueva!Clave2026",
        })
        self.assertEqual(response.status_code, 302)

    def test_shared_school_ip_is_not_locked_by_a_few_mistakes(self):
        for number in range(40):
            self.client.post(reverse("login"), {"username": f"x{number}", "password": "mala"})
        user = self.students[0]
        response = self.client.post(
            reverse("login"), {"username": user.identification, "password": "ClaveVieja!2026"}
        )
        self.assertEqual(response.status_code, 302)
