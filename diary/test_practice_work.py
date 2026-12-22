"""Практика: дневник по дням, отчёт, картинки, оценка, Word (раунд 76)."""

import base64
import io
import zipfile
from datetime import date, timedelta
from unittest import mock

from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from schedule import practice_work as work
from schedule.actionlog import acting_as
from schedule.context import BACK_PARENTS, zone_of
from schedule.models import (
    NOTE_PRACTICE,
    ActionLog,
    Notification,
    Practice,
    PracticeAssignment,
    PracticeDiaryEntry,
    PracticeImage,
    PracticeReport,
)
from schedule.test_rich_text import gif, png

from .tests import LessonBase, today_is

TODAY = date(2026, 11, 5)
START = date(2026, 11, 2)
END = date(2026, 11, 13)


class WorkBase(LessonBase):
    def setUp(self):
        self.practice = Practice.objects.create(
            group=self.group, name="Производственная практика",
            start_date=START, end_date=END, supervisor=self.teacher,
        )
        self.item = PracticeAssignment.objects.create(
            practice=self.practice, student=self.anna, company="ООО «Ромашка»",
            address="г. Астана", boss="Сидоров С. С.", boss_post="директор",
        )
        self.item_boris = PracticeAssignment.objects.create(
            practice=self.practice, student=self.boris, company="ИП Лютик",
        )

    def entry(self, day, title="Работа", body="Сделал дело", item=None):
        return PracticeDiaryEntry.objects.create(
            assignment=item or self.item, entry_date=day, title=title, body=body
        )

    def image(self, item=None, data=None):
        image, error = work.store_image(item or self.item, data or png())
        self.assertEqual(error, "")

        return image

    def report(self, html="<p>Текст отчёта</p>"):
        report, errors = work.save_report(self.item, html)
        self.assertEqual(errors, [])

        return report

    def texts(self, response):
        return [str(item) for item in get_messages(response.wsgi_request)]


# ---------------------------------------------------------------------------
# Дневник
# ---------------------------------------------------------------------------


class ModelTests(WorkBase):
    def test_one_entry_per_day_in_the_database(self):
        self.entry(START)

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.entry(START)

    def test_same_day_for_different_students_is_fine(self):
        self.entry(START)
        self.entry(START, item=self.item_boris)

    def test_score_above_100_is_refused(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            PracticeReport.objects.create(assignment=self.item, score=101)

    def test_deleting_the_assignment_removes_everything(self):
        self.entry(START)
        self.report()
        self.image()
        self.item.delete()

        self.assertFalse(PracticeDiaryEntry.objects.exists())
        self.assertFalse(PracticeReport.objects.exists())
        self.assertFalse(PracticeImage.objects.exists())


class DiaryLogicTests(WorkBase):
    def test_clean_body(self):
        self.assertEqual(work.clean_body(None), "")
        self.assertEqual(
            work.clean_body("  a  \r\n\r\n\r\n\r\nb \n"), "a\n\nb"
        )

    def test_suggest_first_day_without_entries(self):
        self.assertEqual(work.suggest_date(self.item), START)

    def test_suggest_personal_start(self):
        self.item.start_date = date(2026, 11, 4)
        self.item.save()

        self.assertEqual(work.suggest_date(self.item), date(2026, 11, 4))

    def test_suggest_next_day_after_the_last_entry(self):
        self.entry(date(2026, 11, 2))
        self.entry(date(2026, 11, 3))

        self.assertEqual(work.suggest_date(self.item), date(2026, 11, 4))

    def test_suggest_follows_the_latest_date_not_the_last_created(self):
        self.entry(date(2026, 11, 6))
        self.entry(date(2026, 11, 3))

        self.assertEqual(work.suggest_date(self.item), date(2026, 11, 7))

    def test_after_the_end_the_first_free_day_is_offered(self):
        self.entry(END)
        self.entry(START)

        self.assertEqual(work.suggest_date(self.item), date(2026, 11, 3))

    def test_all_days_taken_gives_the_last_day(self):
        day = START

        while day <= END:
            self.entry(day)
            day += timedelta(days=1)

        self.assertEqual(work.suggest_date(self.item), END)

    def test_other_students_entries_do_not_matter(self):
        self.entry(date(2026, 11, 9), item=self.item_boris)

        self.assertEqual(work.suggest_date(self.item), START)

    def check(self, title="Название", day=START, body="Описание", exclude=None):
        return work.check_entry(self.item, title, day, body, exclude=exclude)

    def test_valid_entry(self):
        self.assertEqual(self.check(), [])

    def test_title_required_and_limited_to_100(self):
        self.assertEqual(len(self.check(title="")), 1)
        self.assertEqual(self.check(title="я" * 100), [])
        errors = self.check(title="я" * 101)

        self.assertEqual(len(errors), 1)
        self.assertIn("100", errors[0])

    def test_date_required_and_inside_the_practice(self):
        self.assertEqual(len(self.check(day=None)), 1)
        self.assertEqual(len(self.check(day=START - timedelta(days=1))), 1)
        self.assertEqual(len(self.check(day=END + timedelta(days=1))), 1)
        self.assertEqual(self.check(day=END), [])

    def test_personal_dates_limit_the_diary(self):
        self.item.end_date = date(2026, 11, 6)
        self.item.save()

        self.assertEqual(len(self.check(day=date(2026, 11, 9))), 1)

    def test_one_entry_per_day(self):
        entry = self.entry(START)

        self.assertEqual(len(self.check(day=START)), 1)
        self.assertEqual(self.check(day=START, exclude=entry.pk), [])

    def test_body_required_and_limited(self):
        self.assertEqual(len(self.check(body="")), 1)
        self.assertEqual(len(self.check(body="я" * 5001)), 1)
        self.assertEqual(self.check(body="я" * 5000), [])

    def test_save_creates_and_updates(self):
        post = {"title": "  Первый   день ", "date": "2026-11-02", "body": "Текст\r\n"}
        entry, errors = work.save_entry(self.item, self.anna, post)

        self.assertEqual(errors, [])
        self.assertEqual(entry.title, "Первый день")
        self.assertEqual(entry.body, "Текст")
        self.assertEqual(entry.author, self.anna)

        post["title"] = "Правка"
        again, errors = work.save_entry(self.item, self.admin, post, entry=entry)

        self.assertEqual(errors, [])
        self.assertEqual(again.pk, entry.pk)
        self.assertEqual(PracticeDiaryEntry.objects.get().title, "Правка")
        self.assertEqual(PracticeDiaryEntry.objects.get().author, self.anna)

    def test_save_reports_errors_and_stores_nothing(self):
        entry, errors = work.save_entry(
            self.item, self.anna, {"title": "", "date": "x", "body": ""}
        )

        self.assertIsNone(entry)
        self.assertEqual(len(errors), 3)
        self.assertFalse(PracticeDiaryEntry.objects.exists())

    def test_rows_are_ordered_by_date_with_weekday(self):
        self.entry(date(2026, 11, 4))
        self.entry(date(2026, 11, 2))
        rows = work.diary_rows(self.item)

        self.assertEqual([r["entry"].entry_date.day for r in rows], [2, 4])
        self.assertEqual([r["weekday"] for r in rows], ["пн", "ср"])


# ---------------------------------------------------------------------------
# Права
# ---------------------------------------------------------------------------


class AccessTests(WorkBase):
    def test_owner_admin_and_supervisor_see(self):
        for user in (self.anna, self.admin, self.teacher_user):
            self.assertTrue(work.can_view(user, self.item), user)

        for user in (self.boris, self.other_user, self.stranger):
            self.assertFalse(work.can_view(user, self.item), user)

    def test_personal_supervisor_replaces_the_common_one(self):
        self.item.supervisor = self.other_teacher
        self.item.save()

        self.assertTrue(work.can_view(self.other_user, self.item))
        self.assertFalse(work.can_view(self.teacher_user, self.item))

    def test_who_writes_and_who_grades(self):
        self.assertTrue(work.can_write(self.anna, self.item))
        self.assertTrue(work.can_write(self.admin, self.item))
        self.assertFalse(work.can_write(self.teacher_user, self.item))
        self.assertFalse(work.can_write(self.boris, self.item))
        self.assertTrue(work.can_grade(self.teacher_user, self.item))
        self.assertTrue(work.can_grade(self.admin, self.item))
        self.assertFalse(work.can_grade(self.anna, self.item))

    def test_no_supervisor_nobody_but_admin_grades(self):
        self.practice.supervisor = None
        self.practice.save()
        item = PracticeAssignment.objects.get(pk=self.item.pk)

        self.assertFalse(work.can_grade(self.teacher_user, item))
        self.assertTrue(work.can_grade(self.admin, item))


# ---------------------------------------------------------------------------
# Картинки
# ---------------------------------------------------------------------------


class ImageTests(WorkBase):
    def test_store_png_and_gif(self):
        first = self.image()
        second = self.image(data=gif())

        self.assertEqual(first.content_type, "image/png")
        self.assertEqual(second.content_type, "image/gif")
        self.assertEqual(first.size, len(png()))
        self.assertEqual(bytes(first.content), png())

    def test_refuses_non_images_empty_and_big(self):
        for data in (b"", b"<svg xmlns='x'/>", b"hello"):
            image, error = work.store_image(self.item, data)
            self.assertIsNone(image)
            self.assertTrue(error)

        image, error = work.store_image(self.item, b"x" * (5 * 1024 * 1024 + 1))

        self.assertIsNone(image)
        self.assertIn("МБ", error)
        self.assertFalse(PracticeImage.objects.exists())

    def test_limit_per_assignment(self):
        with mock.patch.object(work, "PRACTICE_IMAGES_MAX", 1):
            self.image()
            image, error = work.store_image(self.item, png())

        self.assertIsNone(image)
        self.assertIn("предел", error)

    def test_handler_keeps_own_drops_foreign_and_stores_data_uri(self):
        own = self.image()
        foreign = self.image(item=self.item_boris)
        handle = work.image_handler(self.item)
        pasted = "data:image/png;base64," + base64.b64encode(png(2, 2)).decode()

        self.assertEqual(handle(work.image_url(own)), work.image_url(own))
        self.assertIsNone(handle(work.image_url(foreign)))
        self.assertIsNone(handle("file:///C:/x.png"))
        self.assertIsNone(handle("https://evil.example/x.png"))
        self.assertIsNone(handle("data:image/png;base64,@@@"))
        self.assertIsNone(handle("data:image/svg+xml;base64,AAAA"))

        url = handle(pasted)

        self.assertTrue(url.startswith("/practice/image/"))
        self.assertEqual(handle(pasted), url)  # тот же рисунок — один раз
        self.assertEqual(self.item.images.count(), 2)

    def test_data_uri_with_fake_content_is_refused(self):
        fake = "data:image/png;base64," + base64.b64encode(b"<svg/>").decode()

        self.assertIsNone(work.image_handler(self.item)(fake))
        self.assertFalse(self.item.images.exists())


# ---------------------------------------------------------------------------
# Отчёт и оценка
# ---------------------------------------------------------------------------


class ReportTests(WorkBase):
    def test_save_cleans_html_and_stamps_the_time(self):
        report, errors = work.save_report(
            self.item, "<div>Привет <b>мир</b><script>x()</script></div>"
        )

        self.assertEqual(errors, [])
        self.assertEqual(report.body, "<p>Привет <strong>мир</strong></p>")
        self.assertIsNotNone(report.edited_at)

    def test_second_save_updates_the_same_row(self):
        self.report("<p>раз</p>")
        self.report("<p>два</p>")

        self.assertEqual(PracticeReport.objects.count(), 1)
        self.assertEqual(PracticeReport.objects.get().body, "<p>два</p>")

    def test_pasted_picture_is_moved_to_the_database(self):
        pasted = "data:image/png;base64," + base64.b64encode(png()).decode()
        report = self.report(f'<p><img src="{pasted}"></p>')
        image = self.item.images.get()

        self.assertIn(work.image_url(image), report.body)
        self.assertNotIn("base64", report.body)

    def test_foreign_picture_is_dropped(self):
        foreign = self.image(item=self.item_boris)
        report = self.report(f'<p>а<img src="{work.image_url(foreign)}"></p>')

        self.assertEqual(report.body, "<p>а</p>")

    def test_too_big_report_is_refused(self):
        with mock.patch.object(work, "PRACTICE_REPORT_MAX", 50):
            report, errors = work.save_report(self.item, "<p>" + "я" * 200 + "</p>")

        self.assertIsNone(report)
        self.assertTrue(errors)
        self.assertFalse(PracticeReport.objects.exists())

    def test_old_unused_pictures_are_pruned_but_used_and_fresh_stay(self):
        used = self.image()
        fresh = self.image()
        old = self.image()
        PracticeImage.objects.filter(pk__in=[used.pk, old.pk]).update(
            created_at=timezone.now() - timedelta(days=3)
        )
        self.report(f'<p><img src="{work.image_url(used)}"></p>')

        self.assertEqual(
            set(self.item.images.values_list("pk", flat=True)),
            {used.pk, fresh.pk},
        )

    def test_states(self):
        self.assertEqual(work.report_state(None), work.STATE_NONE)
        report = self.report("<p> </p>")

        self.assertEqual(work.report_state(report), work.STATE_NONE)

        report = self.report()
        self.assertEqual(work.report_state(report), work.STATE_DRAFT)

        work.submit_report(self.item, report)
        self.assertEqual(work.report_state(report), work.STATE_SUBMITTED)

        work.grade_report(self.item, self.teacher_user, "80", "")
        report.refresh_from_db()
        self.assertEqual(work.report_state(report), work.STATE_GRADED)

    def test_submit_empty_is_refused(self):
        report = self.report("<p></p>")
        error, sent = work.submit_report(self.item, report)

        self.assertTrue(error)
        self.assertEqual(sent, 0)
        report.refresh_from_db()
        self.assertIsNone(report.submitted_at)

    def test_submit_notifies_the_supervisor(self):
        report = self.report()
        error, sent = work.submit_report(self.item, report)

        self.assertEqual(error, "")
        self.assertEqual(sent, 1)
        note = Notification.objects.get(user=self.teacher_user)

        self.assertEqual(note.kind, NOTE_PRACTICE)
        self.assertIn("Яблокова", note.title)
        self.assertEqual(Notification.objects.exclude(user=self.teacher_user).count(), 0)

    def test_submit_goes_to_the_personal_supervisor(self):
        self.item.supervisor = self.other_teacher
        self.item.save()
        work.submit_report(self.item, self.report())

        self.assertTrue(Notification.objects.filter(user=self.other_user).exists())
        self.assertFalse(Notification.objects.filter(user=self.teacher_user).exists())


class GradeTests(WorkBase):
    def grade(self, score, comment="", user=None):
        return work.grade_report(self.item, user or self.teacher_user, score, comment)

    def test_cannot_grade_before_the_report_exists(self):
        report, errors = self.grade("90")

        self.assertIsNone(report)
        self.assertTrue(errors)

    def test_valid_scores(self):
        self.report()

        for raw, expected in (("0", 0), ("100", 100), (" 75 ", 75)):
            report, errors = self.grade(raw)
            self.assertEqual(errors, [], raw)
            self.assertEqual(report.score, expected)

    def test_invalid_scores(self):
        self.report()

        for raw in ("101", "-1", "abc", "7.5", "1e2"):
            report, errors = self.grade(raw)
            self.assertIsNone(report, raw)
            self.assertTrue(errors, raw)

        self.assertIsNone(PracticeReport.objects.get().score)

    def test_comment_is_limited(self):
        self.report()
        _report, errors = self.grade("5", "я" * 501)

        self.assertTrue(errors)

    def test_blank_score_takes_the_grade_back(self):
        self.report()
        self.grade("90", "хорошо")
        report, errors = self.grade("", "переделать")

        self.assertEqual(errors, [])
        self.assertIsNone(report.score)
        self.assertIsNone(report.graded_by)
        self.assertIsNone(report.graded_at)
        self.assertEqual(report.grade_comment, "переделать")

    def test_grader_and_time_are_remembered(self):
        self.report()
        report, _errors = self.grade("88", "  Молодец ")

        self.assertEqual(report.graded_by, self.teacher_user)
        self.assertIsNotNone(report.graded_at)
        self.assertEqual(report.grade_comment, "Молодец")

    def test_student_is_notified_only_when_the_score_changes(self):
        self.report()
        self.grade("90")
        self.grade("90", "ещё комментарий")
        self.grade("95")
        notes = Notification.objects.filter(user=self.anna, kind=NOTE_PRACTICE)

        self.assertEqual(notes.count(), 2)
        self.assertEqual(notes.order_by("-pk").first().title, "Практика: оценка за отчёт — 95")

    def test_body_edit_does_not_touch_the_grade(self):
        self.report()
        self.grade("70")
        self.report("<p>Дописал</p>")

        self.assertEqual(PracticeReport.objects.get().score, 70)

    def test_grade_is_logged_but_a_text_save_is_not(self):
        with acting_as(self.admin):
            self.report()
            self.report("<p>ещё</p>")

        self.assertFalse(
            ActionLog.objects.filter(summary__icontains="отчёт о практике").exists()
        )

        with acting_as(self.teacher_user):
            self.grade("85")

        self.assertEqual(
            ActionLog.objects.filter(summary__icontains="отчёт о практике").count(), 1
        )


class DocxTests(WorkBase):
    def test_file_has_header_text_and_picture(self):
        image = self.image()
        report = self.report(
            f'<h1>Введение</h1><p>Текст</p><p><img src="{work.image_url(image)}"></p>'
        )
        package = zipfile.ZipFile(io.BytesIO(work.report_docx(self.item, report)))
        document = package.read("word/document.xml").decode("utf-8")

        for text in ("Отчёт по практике", "Яблокова", self.group.group_name, "ООО «Ромашка»",
                     "Сидоров С. С., директор", "Введение", "Текст"):
            self.assertIn(text, document)

        self.assertIn("word/media/image1.png", package.namelist())

    def test_header_lines_skip_empty_fields(self):
        labels = [label for label, _value in work.report_lines(self.item_boris)]

        self.assertIn("Предприятие", labels)
        self.assertNotIn("Адрес", labels)
        self.assertNotIn("Руководитель от предприятия", labels)

    def test_filename_is_safe(self):
        name = work.docx_filename(self.item)

        self.assertTrue(name.endswith(".docx"))
        self.assertNotIn("/", name)
        self.assertNotIn(" ", name)


# ---------------------------------------------------------------------------
# Страницы
# ---------------------------------------------------------------------------


class PagesBase(WorkBase):
    def url(self, name, item=None, **extra):
        return reverse(name, kwargs={"assignment_id": (item or self.item).pk, **extra})

    def get(self, url, user):
        self.client.force_login(user)

        with today_is(TODAY):
            return self.client.get(url)

    def post(self, url, data, user):
        self.client.force_login(user)

        with today_is(TODAY):
            return self.client.post(url, data)


class WorkPageTests(PagesBase):
    def test_guest_is_sent_to_login(self):
        self.assertEqual(self.client.get(self.url("practice_work")).status_code, 302)

    def test_who_may_open_it(self):
        url = self.url("practice_work")

        for user in (self.anna, self.admin, self.teacher_user):
            self.assertEqual(self.get(url, user).status_code, 200, user)

        for user in (self.boris, self.other_user, self.stranger):
            self.assertEqual(self.get(url, user).status_code, 404, user)

    def test_unknown_assignment_is_404(self):
        self.assertEqual(
            self.get(reverse("practice_work", kwargs={"assignment_id": 99999}),
                     self.admin).status_code, 404,
        )

    def test_new_entry_form_has_the_rules_and_the_suggested_date(self):
        self.entry(date(2026, 11, 2))
        response = self.get(self.url("practice_work"), self.anna)

        self.assertEqual(response.context["form"]["date"], "2026-11-03")
        self.assertContains(response, 'maxlength="100"')
        self.assertContains(response, 'type="date"')
        self.assertContains(response, 'min="2026-11-02"')
        self.assertContains(response, 'max="2026-11-13"')
        self.assertContains(
            response, f'data-draft-key="practice-diary:{self.item.pk}:new"'
        )

    def test_supervisor_sees_entries_but_no_form(self):
        self.entry(START, title="Монтаж щита")
        response = self.get(self.url("practice_work"), self.teacher_user)

        self.assertContains(response, "Монтаж щита")
        self.assertNotContains(response, 'id="practice-entry-form"')
        self.assertContains(response, "Сохранить оценку")

    def test_student_has_no_grade_form(self):
        response = self.get(self.url("practice_work"), self.anna)

        self.assertNotContains(response, "Сохранить оценку")
        self.assertContains(response, 'id="practice-entry-form"')

    def test_student_adds_entries_and_the_date_slides_forward(self):
        url = self.url("practice_work")
        data = {"title": "День первый", "date": "2026-11-02",
                "body": "Знакомство", "action": "save_entry"}
        response = self.post(url, data, self.anna)

        self.assertRedirects(response, f"{url}?saved=1", fetch_redirect_response=False)
        entry = PracticeDiaryEntry.objects.get()

        self.assertEqual(entry.assignment, self.item)
        self.assertEqual(entry.author, self.anna)
        self.assertEqual(
            self.get(url, self.anna).context["form"]["date"], "2026-11-03"
        )

        data.update(title="День второй", date="2026-11-03")
        self.post(url, data, self.anna)

        self.assertEqual(
            self.get(url, self.anna).context["form"]["date"], "2026-11-04"
        )
        self.assertEqual(PracticeDiaryEntry.objects.count(), 2)

    def test_errors_keep_what_was_typed(self):
        self.entry(START)
        response = self.post(
            self.url("practice_work"),
            {"title": "Второй", "date": "2026-11-02", "body": "Текст",
             "action": "save_entry"},
            self.anna,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "уже есть")
        self.assertContains(response, 'value="Второй"')
        self.assertEqual(PracticeDiaryEntry.objects.count(), 1)

    def test_long_title_is_refused_on_the_server_too(self):
        response = self.post(
            self.url("practice_work"),
            {"title": "я" * 101, "date": "2026-11-02", "body": "Текст",
             "action": "save_entry"},
            self.anna,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "не длиннее 100")
        self.assertFalse(PracticeDiaryEntry.objects.exists())

    def test_edit_page_and_update(self):
        entry = self.entry(START, title="Старое")
        response = self.get(f"{self.url('practice_work')}?edit={entry.pk}", self.anna)

        self.assertContains(response, "Правка записи")
        self.assertEqual(response.context["form"]["title"], "Старое")

        self.post(
            self.url("practice_work"),
            {"entry": entry.pk, "title": "Новое", "date": "2026-11-03",
             "body": "Тело", "action": "save_entry"},
            self.anna,
        )
        entry.refresh_from_db()

        self.assertEqual((entry.title, entry.entry_date), ("Новое", date(2026, 11, 3)))
        self.assertEqual(PracticeDiaryEntry.objects.count(), 1)

    def test_an_entry_of_another_student_is_never_changed(self):
        theirs = self.entry(START, title="Чужое", item=self.item_boris)
        self.post(
            self.url("practice_work"),
            {"entry": theirs.pk, "title": "Взлом", "date": "2026-11-03",
             "body": "Тело", "action": "save_entry"},
            self.anna,
        )
        theirs.refresh_from_db()

        self.assertEqual(theirs.title, "Чужое")
        self.assertEqual(self.item.diary_entries.count(), 1)

    def test_delete(self):
        entry = self.entry(START)
        theirs = self.entry(START, item=self.item_boris)
        url = self.url("practice_work")

        self.post(url, {"entry": theirs.pk, "action": "delete_entry"}, self.anna)
        self.assertTrue(PracticeDiaryEntry.objects.filter(pk=theirs.pk).exists())

        self.post(url, {"entry": entry.pk, "action": "delete_entry"}, self.anna)
        self.assertFalse(PracticeDiaryEntry.objects.filter(pk=entry.pk).exists())

    def test_supervisor_and_strangers_cannot_write(self):
        data = {"title": "Т", "date": "2026-11-02", "body": "Т",
                "action": "save_entry"}

        self.assertEqual(
            self.post(self.url("practice_work"), data, self.teacher_user).status_code, 403
        )
        self.assertEqual(
            self.post(self.url("practice_work"), data, self.boris).status_code, 404
        )
        self.assertFalse(PracticeDiaryEntry.objects.exists())

    def test_admin_may_write_for_the_student(self):
        self.post(
            self.url("practice_work"),
            {"title": "Т", "date": "2026-11-02", "body": "Т", "action": "save_entry"},
            self.admin,
        )

        self.assertEqual(PracticeDiaryEntry.objects.get().author, self.admin)

    def test_entry_text_is_escaped(self):
        self.entry(START, title="<b>x</b>", body="<script>alert(1)</script>\nвторая")
        response = self.get(self.url("practice_work"), self.anna)

        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;<br>вторая")

    def test_saved_flag_is_in_the_page_for_draft_cleanup(self):
        response = self.get(f"{self.url('practice_work')}?saved=1", self.anna)

        self.assertContains(response, 'data-saved="1"')

    def test_practice_page_links_to_the_work_page(self):
        response = self.get(
            reverse("practice_detail", kwargs={"practice_id": self.practice.pk}),
            self.admin,
        )

        self.assertContains(response, self.url("practice_work"))

        mine = self.get(
            reverse("practice_detail", kwargs={"practice_id": self.practice.pk}),
            self.anna,
        )

        self.assertContains(mine, self.url("practice_work"))
        self.assertNotContains(mine, self.url("practice_work", item=self.item_boris))

    def test_zone_and_back_link(self):
        self.assertEqual(zone_of("practice_work")[0], "common")
        self.assertEqual(zone_of("practice_report")[0], "common")
        self.assertEqual(
            BACK_PARENTS["practice_work"]({"assignment_id": self.item.pk}),
            reverse("practice_detail", kwargs={"practice_id": self.practice.pk}),
        )
        self.assertEqual(
            BACK_PARENTS["practice_work"]({"assignment_id": 99999}),
            reverse("practice_home"),
        )


class ReportPageTests(PagesBase):
    def test_student_gets_the_editor(self):
        response = self.get(self.url("practice_report"), self.anna)

        self.assertContains(response, 'id="rte-body"')
        self.assertContains(response, 'contenteditable="true"')
        self.assertContains(response, "Сохранить и сдать руководителю")
        self.assertContains(response, self.url("practice_image_upload"))

    def test_supervisor_only_reads(self):
        self.report("<p>Мой <b>отчёт</b></p>")
        response = self.get(self.url("practice_report"), self.teacher_user)

        self.assertContains(response, "<p>Мой <strong>отчёт</strong></p>")
        self.assertNotContains(response, "contenteditable")

    def test_empty_report_message_for_reader(self):
        response = self.get(self.url("practice_report"), self.teacher_user)

        self.assertContains(response, "ещё не написал")

    def test_strangers_get_404(self):
        for user in (self.boris, self.other_user, self.stranger):
            self.assertEqual(self.get(self.url("practice_report"), user).status_code, 404)

    def test_save_cleans_the_text(self):
        url = self.url("practice_report")
        response = self.post(
            url, {"body": "<div>Привет<script>x()</script></div>", "action": "save"},
            self.anna,
        )

        self.assertRedirects(response, f"{url}?saved=1", fetch_redirect_response=False)
        self.assertEqual(PracticeReport.objects.get().body, "<p>Привет</p>")
        self.assertIsNone(PracticeReport.objects.get().submitted_at)

    def test_submit_marks_it_and_tells_the_supervisor(self):
        response = self.post(
            self.url("practice_report"), {"body": "<p>Готово</p>", "action": "submit"},
            self.anna,
        )

        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(PracticeReport.objects.get().submitted_at)
        self.assertTrue(Notification.objects.filter(user=self.teacher_user).exists())

    def test_submitting_an_empty_report_is_refused(self):
        response = self.post(
            self.url("practice_report"), {"body": "<p> </p>", "action": "submit"},
            self.anna,
        )

        self.assertEqual(response.status_code, 302)
        self.assertIsNone(PracticeReport.objects.get().submitted_at)
        self.assertTrue(self.texts(response))

    def test_only_the_student_and_admin_save(self):
        data = {"body": "<p>x</p>", "action": "save"}

        self.assertEqual(
            self.post(self.url("practice_report"), data, self.teacher_user).status_code, 403
        )
        self.assertEqual(
            self.post(self.url("practice_report"), data, self.boris).status_code, 404
        )
        self.assertFalse(PracticeReport.objects.exists())
        self.assertEqual(
            self.post(self.url("practice_report"), data, self.admin).status_code, 302
        )

    def test_too_big_text_is_reported_not_crashed(self):
        with mock.patch.object(work, "PRACTICE_REPORT_MAX", 20):
            response = self.post(
                self.url("practice_report"),
                {"body": "<p>" + "я" * 100 + "</p>", "action": "save"}, self.anna,
            )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.texts(response))
        self.assertFalse(PracticeReport.objects.exists())

    def test_work_page_shows_the_report_state(self):
        self.assertContains(
            self.get(self.url("practice_work"), self.anna), "Не начат"
        )
        work.submit_report(self.item, self.report())

        self.assertContains(
            self.get(self.url("practice_work"), self.anna), "Сдан руководителю"
        )


class DocxPageTests(PagesBase):
    def test_download(self):
        self.report("<p>Текст</p>")
        response = self.get(self.url("practice_report_docx"), self.anna)

        self.assertEqual(response.status_code, 200)
        self.assertIn("wordprocessingml", response["Content-Type"])
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(response.content)))

    def test_supervisor_and_admin_may_download_strangers_may_not(self):
        self.report()

        for user in (self.teacher_user, self.admin):
            self.assertEqual(
                self.get(self.url("practice_report_docx"), user).status_code, 200
            )

        for user in (self.boris, self.other_user):
            self.assertEqual(
                self.get(self.url("practice_report_docx"), user).status_code, 404
            )

    def test_empty_report_goes_back_with_a_note(self):
        response = self.get(self.url("practice_report_docx"), self.anna)

        self.assertRedirects(
            response, self.url("practice_work"), fetch_redirect_response=False
        )


class ImagePageTests(PagesBase):
    def upload(self, user, data=None, name="a.png", item=None):
        self.client.force_login(user)
        file = SimpleUploadedFile(name, data if data is not None else png(),
                                  content_type="image/png")

        return self.client.post(self.url("practice_image_upload", item=item), {"file": file})

    def test_student_uploads_and_the_picture_is_served(self):
        response = self.upload(self.anna)
        url = response.json()["url"]

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.item.images.count(), 1)

        served = self.get(url, self.anna)

        self.assertEqual(served.status_code, 200)
        self.assertEqual(served["Content-Type"], "image/png")
        self.assertEqual(served.content, png())
        self.assertIn("private", served["Cache-Control"])

    def test_the_type_comes_from_the_content_not_the_name(self):
        response = self.upload(self.anna, data=b"<svg xmlns='x'/>", name="a.png")

        self.assertEqual(response.status_code, 400)
        self.assertIn("error", response.json())
        self.assertFalse(PracticeImage.objects.exists())

    def test_oversized_upload(self):
        response = self.upload(self.anna, data=b"x" * (5 * 1024 * 1024 + 1))

        self.assertEqual(response.status_code, 400)

    def test_no_file(self):
        self.client.force_login(self.anna)
        response = self.client.post(self.url("practice_image_upload"), {})

        self.assertEqual(response.status_code, 400)

    def test_only_post_and_only_the_writer(self):
        self.client.force_login(self.anna)
        self.assertEqual(
            self.client.get(self.url("practice_image_upload")).status_code, 405
        )
        self.assertEqual(self.upload(self.teacher_user).status_code, 403)
        self.assertEqual(self.upload(self.boris).status_code, 404)
        self.assertEqual(self.upload(self.admin).status_code, 200)

    def test_pictures_are_private(self):
        image = self.image()
        url = reverse("practice_image", kwargs={"image_id": image.pk})

        for user in (self.anna, self.teacher_user, self.admin):
            self.assertEqual(self.get(url, user).status_code, 200, user)

        for user in (self.boris, self.other_user, self.stranger):
            self.assertEqual(self.get(url, user).status_code, 404, user)

        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)


class GradePageTests(PagesBase):
    def test_supervisor_grades_and_the_student_sees_it(self):
        self.report()
        response = self.post(
            self.url("practice_grade"), {"score": "92", "comment": "Отлично"},
            self.teacher_user,
        )

        self.assertRedirects(response, self.url("practice_work"), fetch_redirect_response=False)
        page = self.get(self.url("practice_work"), self.anna)

        self.assertContains(page, "92")
        self.assertContains(page, "Отлично")
        self.assertContains(page, "Оценён")

    def test_the_page_shows_the_five_point_grade(self):
        self.report()
        self.post(
            self.url("practice_grade"), {"score": "75", "comment": ""},
            self.teacher_user,
        )
        page = self.get(self.url("practice_work"), self.anna)

        self.assertContains(page, "оценка <strong>4</strong> (хорошо)", html=False)

    def test_student_cannot_grade_himself(self):
        self.report()

        self.assertEqual(
            self.post(self.url("practice_grade"), {"score": "100"}, self.anna).status_code, 403
        )
        self.assertIsNone(PracticeReport.objects.get().score)

    def test_unrelated_teacher_gets_404(self):
        self.report()

        self.assertEqual(
            self.post(self.url("practice_grade"), {"score": "5"}, self.other_user).status_code, 404
        )

    def test_get_is_not_allowed(self):
        self.client.force_login(self.teacher_user)

        self.assertEqual(self.client.get(self.url("practice_grade")).status_code, 405)

    def test_bad_score_shows_a_message(self):
        self.report()
        response = self.post(
            self.url("practice_grade"), {"score": "500"}, self.teacher_user
        )

        self.assertTrue(any("0 до 100" in text for text in self.texts(response)))
        self.assertIsNone(PracticeReport.objects.get().score)
