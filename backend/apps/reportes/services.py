from io import BytesIO
from xml.sax.saxutils import escape

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.mail import EmailMessage
from django.db import transaction
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.intentos.models import Attempt
from apps.intentos.review import build_behavior_summary, build_review
from apps.monitoreo.network import find_nearby_attempts, network_of
from apps.monitoreo.services import assess_attempt
from apps.reportes.models import AttemptReport


def _network_section(attempt, styles):
    """Sección "Direcciones IP cercanas" del informe (solo para docente/administración)."""
    story = [Paragraph("Direcciones IP cercanas", styles["SectionHeading"])]
    if not attempt.ip_address:
        story.append(Paragraph("No se registró la IP de este intento.", styles["BodyText"]))
        return story
    network = network_of(attempt.ip_address)
    nearby = find_nearby_attempts(attempt)
    story.append(Paragraph(
        f"IP registrada al iniciar: <b>{escape(attempt.ip_address)}</b> "
        f"(red {escape(str(network))}).",
        styles["BodyText"],
    ))
    if nearby:
        rows = [["Estudiante", "Identificación", "IP", "Coincidencia"]]
        for item in nearby:
            student = item.attempt.student
            rows.append([
                Paragraph(escape(student.get_full_name() or student.username), styles["SmallCell"]),
                Paragraph(escape(student.identification or "No registrada"), styles["SmallCell"]),
                Paragraph(escape(item.attempt.ip_address), styles["SmallCell"]),
                Paragraph(item.relation, styles["SmallCell"]),
            ])
        table = Table(rows, colWidths=[60 * mm, 38 * mm, 40 * mm, 36 * mm], repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#173b35")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, 0), 8),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f8f6")]),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d4ddd9")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.extend([Spacer(1, 3 * mm), table])
    else:
        story.append(Paragraph(
            "No se encontraron otros estudiantes con la misma IP o red en esta evaluación.",
            styles["BodyText"],
        ))
    story.append(Paragraph(
        "Compartir red puede ser legítimo (mismo hogar, mismo Wi-Fi o red móvil) y no prueba "
        "colaboración. Solo se comparan los intentos registrados hasta el momento de generar "
        "este informe.",
        styles["SmallCell"],
    ))
    return story


def build_pdf(attempt, include_network=None):
    """Genera el PDF del intento.

    include_network: None = usar la opción de la evaluación; False = omitir siempre la
    sección de IPs (por ejemplo, para el propio estudiante, que no debe ver a otros).
    """
    if include_network is None:
        include_network = attempt.exam.detect_nearby_ips
    include_network = bool(include_network and attempt.exam.detect_nearby_ips)
    assessment = assess_attempt(attempt)
    events = list(attempt.incidents.all())
    output = BytesIO()
    document = SimpleDocTemplate(
        output,
        pagesize=A4,
        rightMargin=18 * mm,
        leftMargin=18 * mm,
        topMargin=22 * mm,
        bottomMargin=20 * mm,
        title=f"Informe de {attempt.exam.title}",
        author="Sistema de evaluaciones",
    )
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(name="ReportTitle", parent=styles["Title"], textColor=colors.HexColor("#173b35"), alignment=TA_LEFT, fontSize=20, leading=24, spaceAfter=8))
    styles.add(ParagraphStyle(name="SmallCell", parent=styles["BodyText"], fontSize=8, leading=10))
    styles.add(ParagraphStyle(name="SectionHeading", parent=styles["Heading2"], textColor=colors.HexColor("#173b35"), fontSize=12, leading=15, spaceBefore=12, spaceAfter=6))

    def page_footer(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(colors.HexColor("#d4ddd9"))
        canvas.line(18 * mm, 15 * mm, A4[0] - 18 * mm, 15 * mm)
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#566660"))
        canvas.drawString(18 * mm, 10 * mm, "Informe confidencial de evaluación")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Página {doc.page}")
        canvas.restoreState()

    teacher_name = attempt.exam.teacher.get_full_name() or attempt.exam.teacher.username
    student_name = attempt.student.get_full_name() or attempt.student.username
    started = timezone.localtime(attempt.started_at).strftime("%d/%m/%Y %H:%M:%S")
    submitted = timezone.localtime(attempt.submitted_at).strftime("%d/%m/%Y %H:%M:%S") if attempt.submitted_at else "En curso"
    summary = (
        f"Se registraron {assessment.incident_count} incidencias. "
        f"El nivel calculado es {assessment.level} ({assessment.score}/100). "
        "Este indicador describe señales observadas por el navegador; no demuestra plagio "
        "ni modifica la calificación académica. La revisión docente debe considerar el contexto."
    )
    story = [
        Paragraph("Informe de intento", styles["ReportTitle"]),
        Paragraph(escape(attempt.exam.title), styles["Heading2"]),
        Spacer(1, 5 * mm),
    ]
    details = [
        ["Estudiante", student_name, "Identificación", attempt.student.identification or "No registrada"],
        ["Docente", teacher_name, "Evaluación", attempt.exam.title],
        ["Inicio", started, "Finalización", submitted],
        ["Calificación", f"{attempt.score}" + (" (parcial)" if attempt.pending_review else ""), "Porcentaje", f"{attempt.percentage}%"],
        ["Nivel de sospecha", assessment.level, "Puntuación", f"{assessment.score}/100"],
        [
            "Cámara y micrófono", "Sin cámara (autorizado)" if attempt.without_camera else "Requeridos",
            "", "",
        ],
    ]
    details_table = Table(details, colWidths=[30 * mm, 58 * mm, 30 * mm, 58 * mm])
    details_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#edf3f0")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#edf3f0")),
        ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#173b35")),
        ("TEXTCOLOR", (2, 0), (2, -1), colors.HexColor("#173b35")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d4ddd9")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.extend([details_table, Paragraph("Análisis", styles["SectionHeading"]), Paragraph(summary, styles["BodyText"])])
    by_kind = ", ".join(
        f"{Incident_label(kind)}: {count}" for kind, count in sorted(assessment.by_kind.items())
    ) or "Sin incidencias registradas."
    story.extend([Paragraph("Conteo por tipo", styles["SectionHeading"]), Paragraph(by_kind, styles["BodyText"])])
    behavior = build_behavior_summary(attempt)
    story.append(Paragraph("Comportamiento durante la evaluación", styles["SectionHeading"]))
    behavior_rows = [
        ["Duración del intento", behavior["exam_time"], "Salidas del navegador", str(behavior["away_count"])],
        ["Tiempo total fuera", behavior["away_total"] + (f" ({behavior['away_percent']}%)" if behavior["away_percent"] is not None else ""), "Salida más larga", behavior["away_longest"]],
        ["Varias pantallas detectadas", str(behavior["multiple_screens"]), "Salidas de pantalla completa", str(behavior["fullscreen_exits"])],
        ["Intentos de copiar/pegar", str(behavior["copy_attempts"]), "Intentos de captura", str(behavior["capture_attempts"])],
        ["Fallas de cámara/micrófono", str(behavior["device_events"]), "Teléfono / rostro ausente", f"{behavior['phone_detected']} / {behavior['face_missing']}"],
    ]
    behavior_table = Table(behavior_rows, colWidths=[44 * mm, 44 * mm, 44 * mm, 44 * mm])
    behavior_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#edf3f0")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#edf3f0")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d4ddd9")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(behavior_table)
    story.append(Paragraph(
        "Limitación técnica: un navegador no puede listar programas abiertos ni detectar grabadores de "
        "pantalla externos. Solo observa pérdida de foco, pestañas ocultas, salidas de pantalla completa, "
        "varias pantallas conectadas, intentos de copiar o capturar y el estado de cámara y micrófono.",
        styles["SmallCell"],
    ))
    story.append(Paragraph("Detalle de respuestas", styles["SectionHeading"]))
    review = build_review(attempt)
    answer_rows = [["N.º", "Pregunta", "Respuesta del estudiante", "Respuesta correcta", "Puntos", "Estado"]]
    status_colors = {
        "correct": "#e3f4ea", "partial": "#fff6dd", "wrong": "#fde8e8",
        "unanswered": "#eeeeee", "pending": "#e8f0fb",
    }
    answer_styles = []
    for index, item in enumerate(review, start=1):
        points = "—" if item.points is None else f"{item.points:g}"
        answer_rows.append([
            str(item.number),
            Paragraph(escape(item.question.text[:600]) + f"<br/><i>{escape(item.type_label)}</i>", styles["SmallCell"]),
            Paragraph(escape(item.student_answer[:900] or "Sin responder"), styles["SmallCell"]),
            Paragraph(escape(item.correct_answer[:900]), styles["SmallCell"]),
            f"{points} / {item.max_points:g}",
            Paragraph(item.status_label + (f"<br/>{escape(item.feedback[:300])}" if item.feedback else ""), styles["SmallCell"]),
        ])
        answer_styles.append(("BACKGROUND", (5, index), (5, index), colors.HexColor(status_colors[item.status])))
    answers_table = Table(answer_rows, colWidths=[9 * mm, 48 * mm, 42 * mm, 40 * mm, 14 * mm, 23 * mm], repeatRows=1)
    answers_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#173b35")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d4ddd9")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        *answer_styles,
    ]))
    story.append(answers_table)
    wrong = [item for item in review if item.status in ("wrong", "partial", "unanswered")]
    story.append(Paragraph(
        f"Resumen: {sum(i.status == 'correct' for i in review)} correctas, "
        f"{sum(i.status == 'partial' for i in review)} parciales, {sum(i.status == 'wrong' for i in review)} incorrectas, "
        f"{sum(i.status == 'unanswered' for i in review)} sin responder, "
        f"{sum(i.status == 'pending' for i in review)} pendientes de revisión del docente. "
        f"Preguntas a repasar: {', '.join(str(i.number) for i in wrong) or 'ninguna'}.",
        styles["BodyText"],
    ))
    story.append(Paragraph("Cronología de incidencias", styles["SectionHeading"]))
    rows = [["Fecha y hora", "Tipo", "Duración", "Gravedad", "Descripción"]]
    for event in events:
        occurred = timezone.localtime(event.occurred_at).strftime("%d/%m/%Y %H:%M:%S")
        duration = f"{event.duration_ms / 1000:.1f} s" if event.duration_ms is not None else "No disponible"
        rows.append([
            Paragraph(occurred, styles["SmallCell"]),
            Paragraph(event.get_kind_display(), styles["SmallCell"]),
            Paragraph(duration, styles["SmallCell"]),
            Paragraph(event.get_severity_display(), styles["SmallCell"]),
            Paragraph(escape(event.description or ""), styles["SmallCell"]),
        ])
    if len(rows) == 1:
        rows.append([Paragraph("Sin incidencias", styles["SmallCell"]), "", "", "", ""])
    event_table = Table(rows, colWidths=[35 * mm, 43 * mm, 25 * mm, 25 * mm, 46 * mm], repeatRows=1)
    event_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#173b35")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 8),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f8f6")]),
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#d4ddd9")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(event_table)
    if {"phone_detected", "face_missing", "multiple_screens"} & set(assessment.by_kind):
        story.append(Spacer(1, 3 * mm))
        story.append(Paragraph(
            "Las incidencias «Teléfono detectado» y «Rostro no detectado» provienen del análisis "
            "automático de la cámara y pueden ser falsos positivos; no cuentan para las tres "
            "infracciones que retiran al estudiante. Verifica el contexto antes de decidir.",
            styles["SmallCell"],
        ))
    if include_network:
        story.extend(_network_section(attempt, styles))
    document.build(story, onFirstPage=page_footer, onLaterPages=page_footer)
    return output.getvalue()


def Incident_label(kind):
    from apps.intentos.models import Incident

    return Incident.Kind(kind).label


def create_and_email_report(attempt_id):
    with transaction.atomic():
        attempt = Attempt.objects.select_for_update().select_related(
            "exam", "exam__teacher", "student"
        ).get(pk=attempt_id)
        if attempt.status != Attempt.Status.SUBMITTED:
            # Un intento en curso no debe guardar un informe: quedaría como "borrador"
            # y luego se enviaría al docente como si fuera el definitivo.
            return
        report, _ = AttemptReport.objects.get_or_create(attempt=attempt)
        # Si el informe aún no se ha enviado, se regenera para que refleje la entrega final
        # (puede existir un PDF viejo generado mientras el intento seguía en curso).
        if not report.pdf or not report.email_attempted_at:
            pdf_data = build_pdf(attempt)
            report.pdf.save(f"intento_{attempt.pk}.pdf", ContentFile(pdf_data), save=False)
            report.save(update_fields=["pdf"])
        else:
            try:
                report.pdf.open("rb")
                pdf_data = report.pdf.read()
            except Exception:
                pdf_data = build_pdf(attempt)
                report.pdf.save(f"intento_{attempt.pk}.pdf", ContentFile(pdf_data), save=False)
                report.save(update_fields=["pdf"])

        should_send = (
            attempt.status == Attempt.Status.SUBMITTED
            and not report.email_attempted_at
            and bool(attempt.exam.teacher.email)
        )
        if should_send:
            report.email_attempted_at = timezone.now()
            report.save(update_fields=["email_attempted_at"])

    if should_send:
        teacher = attempt.exam.teacher
        try:
            message = EmailMessage(
                subject=f"Informe de evaluación: {attempt.exam.title}",
                body=(
                    f"El intento de {attempt.student.get_full_name() or attempt.student.username} "
                    f"finalizó con {attempt.percentage}% de respuestas correctas. "
                    f"Nivel de sospecha calculado: {attempt.suspicion_level}. "
                    "El indicador no modifica la calificación."
                ),
                from_email=settings.DEFAULT_FROM_EMAIL,
                to=[teacher.email],
            )
            message.attach(f"informe_intento_{attempt.pk}.pdf", pdf_data, "application/pdf")
            message.send(fail_silently=True)
            AttemptReport.objects.filter(pk=report.pk).update(email_sent_at=timezone.now())
        except Exception:
            pass
    return report