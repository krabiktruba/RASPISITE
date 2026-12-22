"""PDF для печати: ведомость, расписание сессии, консультации, журнал (раунд 84).

Права и состав строк те же, что у файлов .xlsx (их проверяют
test_exam_export и test_journal_tools), здесь — что отдаётся именно PDF,
что кнопки есть на страницах и что без reportlab человек получает
понятное сообщение, а не ошибку 500.
"""

import io
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.messages import get_messages
from django.urls import reverse
from schedule import pdf_io
from schedule.models import EXAM_CONSULT

from .test_exam_export import NEXT_DAY, THIRD_DAY
from .test_exams import EXAM_DAY, TODAY, ExamBase
from .test_journal_tools import JournalToolsBase
from .tests import LESSON, today_is

try:
    import pdfplumber
except ImportError:  # pragma: no cover
    pdfplumber = None


def pdf_text(response):
    with pdfplumber.open(io.BytesIO(response.content)) as pdf:
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


def messages_of(response):
    return [str(message) for message in get_messages(response.wsgi_request)]


@skipUnless(pdf_io.available(), "нет reportlab")
class ExamPdfTests(ExamBase):
    def setUp(self):
        self.exam = self.event(time_text="9:00", room="214")
        self.consult = self.event(kind=EXAM_CONSULT, day=NEXT_DAY)
        self.other = self.other_group("В-03")
        self.foreign = self.event(group=self.other, day=THIRD_DAY)

    def export(self, user=None, **params):
        self.client.force_login(user or self.admin)
        params.setdefault("from", "2026-10-01")
        params.setdefault("to", "2026-11-30")
        params["format"] = "pdf"

        with today_is(TODAY):
            return self.client.get(reverse("exam_export"), params)

    def test_the_schedule_is_a_pdf(self):
        response = self.export(form="schedule")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertIn(
            'filename="raspisite_session_schedule_2026-10-01.pdf"',
            response["Content-Disposition"],
        )

    def test_the_consultations_are_a_pdf(self):
        response = self.export(form="consult")

        self.assertIn("consultations", response["Content-Disposition"])
        self.assertTrue(response["Content-Disposition"].endswith('.pdf"'))
        self.assertTrue(response.content.startswith(b"%PDF"))

    @skipUnless(pdfplumber, "нет pdfplumber")
    def test_the_text_has_the_events(self):
        text = pdf_text(self.export(form="schedule"))

        self.assertIn("Расписание сессии", text)
        self.assertIn("А-01", text)
        self.assertIn("В-03", text)

    @skipUnless(pdfplumber, "нет pdfplumber")
    def test_a_student_gets_only_the_own_group(self):
        text = pdf_text(self.export(self.anna, form="schedule"))

        self.assertIn("А-01", text)
        self.assertNotIn("В-03", text)

    def test_without_the_format_it_is_still_xlsx(self):
        self.client.force_login(self.admin)

        with today_is(TODAY):
            response = self.client.get(
                reverse("exam_export"), {"from": "2026-10-01", "to": "2026-11-30"}
            )

        self.assertIn(".xlsx", response["Content-Disposition"])

    def test_guest_is_sent_to_login(self):
        response = self.client.get(reverse("exam_export"), {"format": "pdf"})

        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])

    def test_the_file_name_has_no_cyrillic(self):
        self.assertTrue(self.export()["Content-Disposition"].isascii())

    def test_the_overview_offers_the_files(self):
        self.client.force_login(self.admin)

        with today_is(TODAY):
            response = self.client.get(reverse("exam_overview"))

        self.assertContains(response, "format=pdf", count=2)
        self.assertContains(response, "Расписание сессии (PDF)")
        self.assertContains(response, "График консультаций (PDF)")
        self.assertContains(response, "data-print")


@skipUnless(pdf_io.available(), "нет reportlab")
class SheetPdfTests(ExamBase):
    def url(self, event):
        return reverse("exam_sheet_pdf", kwargs={"event_id": event.pk})

    def get(self, event, user=None):
        self.client.force_login(user or self.admin)

        with today_is(EXAM_DAY):
            return self.client.get(self.url(event))

    def test_guest_is_sent_to_login(self):
        self.assertEqual(self.client.get(self.url(self.event())).status_code, 302)

    def test_the_admin_downloads_the_sheet(self):
        event = self.event(room="214")
        response = self.get(event)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertIn(
            f"raspisite_sheet_2026-10-20_{event.pk}.pdf",
            response["Content-Disposition"],
        )

    @skipUnless(pdfplumber, "нет pdfplumber")
    def test_the_text_has_the_students(self):
        text = pdf_text(self.get(self.event(room="214")))

        self.assertIn("Экзаменационная ведомость", text)
        self.assertIn("Аудитория: 214", text)
        self.assertIn("Яблокова", text)

    def test_the_rights_are_the_same_as_for_the_excel_sheet(self):
        event = self.event()

        self.assertEqual(self.get(event, self.other_user).status_code, 200)
        self.assertEqual(self.get(event, self.teacher_user).status_code, 403)
        self.assertEqual(self.get(event, self.anna).status_code, 403)

    def test_a_consultation_has_no_sheet(self):
        self.assertEqual(self.get(self.event(kind=EXAM_CONSULT)).status_code, 404)

    def test_the_event_page_offers_pdf_and_print(self):
        event = self.event()
        self.client.force_login(self.admin)

        with today_is(EXAM_DAY):
            response = self.client.get(
                reverse("exam_event", kwargs={"event_id": event.pk})
            )

        self.assertContains(response, self.url(event))
        self.assertContains(response, "data-print")

    def test_a_consultation_page_has_no_pdf_link(self):
        event = self.event(kind=EXAM_CONSULT)
        self.client.force_login(self.admin)

        with today_is(EXAM_DAY):
            response = self.client.get(
                reverse("exam_event", kwargs={"event_id": event.pk})
            )

        self.assertNotContains(response, self.url(event))


class ExamWithoutLibraryTests(ExamBase):
    """Нет reportlab: сообщение вместо ошибки 500, Excel работает как раньше."""

    def test_the_sheet_sends_back_with_a_message(self):
        event = self.event()
        self.client.force_login(self.admin)

        with patch.object(pdf_io, "HAVE_REPORTLAB", False), today_is(EXAM_DAY):
            response = self.client.get(
                reverse("exam_sheet_pdf", kwargs={"event_id": event.pk}),
                HTTP_REFERER="/exams/",
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/exams/")
        self.assertEqual(messages_of(response), [pdf_io.NEED_REPORTLAB])

    def test_the_lists_send_back_with_a_message(self):
        self.client.force_login(self.admin)

        with patch.object(pdf_io, "HAVE_REPORTLAB", False), today_is(TODAY):
            response = self.client.get(
                reverse("exam_export"), {"format": "pdf", "form": "consult"}
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(messages_of(response), [pdf_io.NEED_REPORTLAB])

    def test_the_excel_file_still_works(self):
        self.client.force_login(self.admin)

        with patch.object(pdf_io, "HAVE_REPORTLAB", False), today_is(TODAY):
            response = self.client.get(reverse("exam_export"))

        self.assertEqual(response.status_code, 200)
        self.assertIn(".xlsx", response["Content-Disposition"])

    def test_the_permissions_are_checked_before_the_hint(self):
        event = self.event()
        self.client.force_login(self.anna)

        with patch.object(pdf_io, "HAVE_REPORTLAB", False), today_is(EXAM_DAY):
            response = self.client.get(
                reverse("exam_sheet_pdf", kwargs={"event_id": event.pk})
            )

        self.assertEqual(response.status_code, 403)


class JournalPdfTests(JournalToolsBase):
    def export(self, user, params=None, **extra):
        self.client.force_login(user)
        query = {
            **(self.week_params() if params is None else params),
            "format": "pdf", **extra,
        }

        with today_is(LESSON):
            return self.client.get(reverse("diary_journal_export"), query)

    @skipUnless(pdf_io.available(), "нет reportlab")
    def test_headers(self):
        response = self.export(self.admin)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(
            response["Content-Disposition"],
            'attachment; filename="raspisite_journal_2026-10-19.pdf"',
        )
        self.assertTrue(response.content.startswith(b"%PDF"))

    @skipUnless(pdf_io.available() and pdfplumber, "нет reportlab/pdfplumber")
    def test_the_grid_has_students_and_marks(self):
        self.mark(student=self.anna, score=80)

        text = pdf_text(self.export(self.admin))

        self.assertIn("Журнал", text)
        self.assertIn("Яблокова", text)
        self.assertIn("80", text)
        self.assertIn("Математика", text)

    def test_everyone_else_is_refused(self):
        self.assertEqual(self.export(self.anna).status_code, 403)

        self.client.logout()
        response = self.client.get(
            reverse("diary_journal_export"), {"format": "pdf"}
        )

        self.assertEqual(response.status_code, 302)

    def test_without_groups_goes_back_to_the_journal(self):
        response = self.export(self.admin, {"f": "1", "week": "1"})

        self.assertRedirects(
            response, reverse("diary_journal"), fetch_redirect_response=False
        )

    def test_without_the_library_a_message_and_a_redirect(self):
        with patch.object(pdf_io, "HAVE_REPORTLAB", False):
            response = self.export(self.admin)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(messages_of(response), [pdf_io.NEED_REPORTLAB])

    def test_the_page_has_the_pdf_link(self):
        response = self.journal(self.admin, self.week_params())

        self.assertContains(response, "journal-export-pdf")
        self.assertContains(response, "format=pdf")
        self.assertEqual(
            response.context["export_pdf_url"],
            response.context["export_url"] + "&format=pdf",
        )
