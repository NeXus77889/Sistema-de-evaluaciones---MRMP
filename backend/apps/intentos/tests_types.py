from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.evaluaciones.models import AsignacionDocente, Curso, Exam, Materia, Option, Question
from apps.intentos.models import Answer, Attempt, Incident
from apps.intentos.review import build_behavior_summary, build_review
from apps.intentos.services import finish_attempt, grade_open_answers
from apps.reportes.services import build_pdf
from apps.usuarios.models import User


class QuestionTypeTests(TestCase):
    def setUp(self):
        self.teacher = User.objects.create_user(username="t", email="t@e.com", password="StrongPass!234", rol=User.Role.TEACHER)
        self.student = User.objects.create_user(username="s", email="s@e.com", password="StrongPass!234", rol=User.Role.STUDENT)
        materia = Materia.objects.create(nombre="M", codigo="M")
        curso = Curso.objects.create(nombre="C", codigo="C")
        AsignacionDocente.objects.create(docente=self.teacher, materia=materia, curso=curso)
        self.exam = Exam.objects.create(
            teacher=self.teacher, materia=materia, curso=curso, title="Mixta", duration_minutes=30,
            available_from=timezone.now() - timedelta(minutes=1), published=True, aprobada=True,
        )
        self.exam.students.add(self.student)
        T = Question.Type
        self.single = Question.objects.create(exam=self.exam, text="Única", points=1, position=1, question_type=T.SINGLE)
        self.s_ok = Option.objects.create(question=self.single, text="ok", is_correct=True, position=1)
        Option.objects.create(question=self.single, text="no", position=2)
        self.multi = Question.objects.create(exam=self.exam, text="Múltiple", points=2, position=2, question_type=T.MULTIPLE)
        self.m = [Option.objects.create(question=self.multi, text=t, is_correct=c, position=i) for i, (t, c) in enumerate([("a", True), ("b", True), ("c", False)], 1)]
        self.match = Question.objects.create(exam=self.exam, text="Relación", points=2, position=3, question_type=T.MATCHING)
        self.r = [Option.objects.create(question=self.match, text=l, match_text=r, position=i) for i, (l, r) in enumerate([("1", "uno"), ("2", "dos")], 1)]
        self.open = Question.objects.create(exam=self.exam, text="Reflexiona", points=5, position=4, question_type=T.OPEN)
        self.client = APIClient()
        self.client.force_authenticate(self.student)
        self.aid = self.client.post(reverse("attempt-start", args=[self.exam.pk])).data["attempt_id"]

    def save(self, question, **payload):
        return self.client.post(reverse("attempt-answer", args=[self.aid]), {"question_id": question.pk, **payload}, format="json")

    def test_state_hides_answers_and_exposes_types(self):
        data = self.client.get(reverse("attempt-state", args=[self.aid])).data
        self.assertEqual([q["type"] for q in data["questions"]], ["single", "multiple", "matching", "open"])
        self.assertNotIn("is_correct", str(data))
        self.assertEqual({r["text"] for r in data["questions"][2]["match_options"]}, {"uno", "dos"})

    def test_full_grading_and_pending_review(self):
        self.assertEqual(self.save(self.single, option_id=self.s_ok.pk).status_code, 200)
        self.save(self.multi, option_ids=[self.m[0].pk, self.m[1].pk])
        self.save(self.match, pairs={str(self.r[0].pk): self.r[0].pk, str(self.r[1].pk): self.r[0].pk})
        self.assertEqual(self.save(self.match, pairs={str(self.r[0].pk): self.r[0].pk, str(self.r[1].pk): self.r[1].pk}).status_code, 200)
        self.save(self.open, text="Mi reflexión")
        attempt, _ = finish_attempt(self.aid)
        self.assertTrue(attempt.pending_review)
        self.assertEqual(attempt.score, Decimal("5.00"))  # 1 + 2 + 2, abierta pendiente
        statuses = {r.question.pk: r.status for r in build_review(attempt)}
        self.assertEqual(statuses[self.open.pk], "pending")
        grade_open_answers(attempt.pk, {Answer.objects.get(question=self.open).pk: (Decimal("99"), "Bien")})
        attempt.refresh_from_db()
        self.assertFalse(attempt.pending_review)
        self.assertEqual(attempt.score, Decimal("10.00"))  # tope = 5 pts
        self.assertEqual(attempt.percentage, Decimal("100.00"))

    def test_partial_multiple_and_wrong_matching(self):
        self.save(self.multi, option_ids=[self.m[0].pk, self.m[2].pk])  # 1 acierto - 1 error = 0
        self.save(self.match, pairs={str(self.r[0].pk): self.r[0].pk})  # 1 de 2
        attempt, _ = finish_attempt(self.aid)
        self.assertEqual(attempt.score, Decimal("1.00"))
        self.assertFalse(attempt.pending_review)  # abierta sin responder: nada que revisar

    def test_rejects_foreign_options_and_duplicate_pairs(self):
        other = Option.objects.create(question=self.single, text="x", position=3)
        self.assertEqual(self.save(self.multi, option_ids=[other.pk]).status_code, 400)
        self.assertEqual(self.save(self.match, pairs={str(self.r[0].pk): self.r[0].pk, str(self.r[1].pk): self.r[0].pk}).status_code, 400)
        self.assertEqual(self.save(self.open, text="x" * 10001).status_code, 400)

    def test_new_incident_kinds_do_not_strike_and_report_builds(self):
        for kind in ("multiple_screens", "copy_attempt", "capture_attempt", "window_blur"):
            r = self.client.post(reverse("attempt-incident", args=[self.aid]), {"kind": kind, "duration_ms": 4000}, format="json")
            self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get(reverse("attempt-incident-count", args=[self.aid])).data["incident_count"], 1)
        self.save(self.open, text="texto")
        attempt, _ = finish_attempt(self.aid)
        summary = build_behavior_summary(attempt)
        self.assertEqual((summary["multiple_screens"], summary["copy_attempts"], summary["capture_attempts"], summary["away_count"]), (1, 1, 1, 1))
        pdf = build_pdf(attempt)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertEqual(Incident.objects.filter(attempt=attempt).count(), 4)

    def test_teacher_grading_page_and_permissions(self):
        self.save(self.open, text="texto")
        attempt, _ = finish_attempt(self.aid)
        answer = Answer.objects.get(question=self.open)
        from django.test import Client
        User.objects.update(debe_cambiar_password=False)
        c = Client()
        c.force_login(self.student)
        self.assertEqual(c.get(reverse("attempt-grade", args=[attempt.pk])).status_code, 404)
        c.force_login(self.teacher)
        self.assertContains(c.get(reverse("attempt-grade", args=[attempt.pk])), "texto")
        r = c.post(reverse("attempt-grade", args=[attempt.pk]), {f"points_{answer.pk}": "4,5", f"feedback_{answer.pk}": "ok"})
        self.assertEqual(r.status_code, 302)
        attempt.refresh_from_db()
        self.assertEqual(attempt.score, Decimal("4.50"))
        self.assertContains(c.get(reverse("result-detail", args=[attempt.pk])), "Respuestas por pregunta")

    def test_exam_builder_saves_types(self):
        from django.test import Client
        import json
        c = Client(); c.force_login(self.teacher)
        Attempt.objects.all().delete()
        payload = [
            {"type": "multiple", "text": "m", "points": "1", "options": [{"text": "a", "correct": True}, {"text": "b", "correct": True}, {"text": "c", "correct": False}]},
            {"type": "matching", "text": "r", "points": "1", "options": [{"text": "1", "match": "x"}, {"text": "2", "match": "y"}]},
            {"type": "open", "text": "o", "points": "2", "options": []},
        ]
        from apps.core.views import validate_question_data
        out = validate_question_data(json.loads(json.dumps(payload)))
        self.assertEqual([q["type"] for q in out], ["multiple", "matching", "open"])
        for bad in (
            [{"type": "multiple", "text": "m", "points": "1", "options": [{"text": "a", "correct": True}, {"text": "b"}]}],
            [{"type": "matching", "text": "r", "points": "1", "options": [{"text": "1", "match": "x"}, {"text": "2", "match": "X"}]}],
            [{"type": "single", "text": "s", "points": "1", "options": [{"text": "a", "correct": True}, {"text": "b", "correct": True}]}],
        ):
            with self.assertRaises(ValueError):
                validate_question_data(bad)
