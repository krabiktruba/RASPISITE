"""Практика, доработка: справочник предприятий, оценка в итогах, Excel,
дневник в Word (раунд 77)."""

import io
import re
import zipfile
from datetime import date, timedelta

from django.db import IntegrityError, transaction
from django.urls import reverse

from schedule import practice_work as work
from schedule.models import (
    Practice,
    PracticeAssignment,
    PracticeCompany,
    PracticeDiaryEntry,
    PracticeReport,
)
from schedule.practice import (
    fill_from_directory,
    find_company,
    remember_company,
    save_assignments,
)
from schedule.practice_export import HEADERS, build_practice_xlsx, sheet_lines

from .test_practice_work import END, START, TODAY, PagesBase, WorkBase
from .test_student_journal import JournalCase
from .tests import today_is

ROMASHKA = "ООО «Ромашка»"


def company(name=ROMASHKA, **kw):
    return PracticeCompany.objects.create(name=name, **kw)


class DirectoryLogicTests(WorkBase):
    def test_find_ignores_case_and_spaces(self):
        found = company()

        self.assertEqual(find_company("  ооо  «ромашка» "), found)
        self.assertIsNone(find_company("ПАО"))
        self.assertIsNone(find_company(""))
        self.assertIsNone(find_company(None))

    def test_names_are_unique_without_case(self):
        company("ООО")

        with self.assertRaises(IntegrityError), transaction.atomic():
            company("ооо")

    def test_fill_takes_only_empty_fields_and_the_directory_spelling(self):
        company(address="г. Астана", boss="Сидоров С. С.", boss_post="директор")
        values = {"company": "ооо «ромашка»", "address": "",
                  "boss": "Иванов И. И.", "boss_post": ""}

        found = fill_from_directory(values)

        self.assertIsNotNone(found)
        self.assertEqual(values, {
            "company": ROMASHKA, "address": "г. Астана",
            "boss": "Иванов И. И.", "boss_post": "директор",
        })

    def test_fill_leaves_unknown_companies_alone(self):
        values = {"company": "ПАО", "address": "", "boss": "", "boss_post": ""}

        self.assertIsNone(fill_from_directory(values))
        self.assertEqual(values["address"], "")

    def test_remember_creates_and_enriches_but_never_overwrites(self):
        remember_company({"company": "ПАО", "address": "ул. А", "boss": "",
                          "boss_post": ""})
        saved = PracticeCompany.objects.get()

        self.assertEqual((saved.name, saved.address, saved.boss), ("ПАО", "ул. А", ""))

        remember_company({"company": "пао", "address": "ул. Б", "boss": "Петров",
                          "boss_post": "мастер"})
        saved.refresh_from_db()

        self.assertEqual(PracticeCompany.objects.count(), 1)
        self.assertEqual(
            (saved.address, saved.boss, saved.boss_post), ("ул. А", "Петров", "мастер")
        )

    def test_remember_ignores_an_empty_name(self):
        self.assertIsNone(remember_company({"company": ""}))
        self.assertFalse(PracticeCompany.objects.exists())


class DirectoryInSaveTests(WorkBase):
    def save(self, **fields):
        post = {f"{key}_{self.vera.pk}": value for key, value in fields.items()}

        return save_assignments(self.practice, post)

    def test_a_new_company_goes_to_the_directory(self):
        changed, errors, _notices = self.save(
            company=ROMASHKA, address="г. Астана", boss="Сидоров С. С.",
            boss_post="директор",
        )

        self.assertEqual((changed, errors), (1, []))
        saved = PracticeCompany.objects.get()

        self.assertEqual(
            (saved.name, saved.address, saved.boss, saved.boss_post),
            (ROMASHKA, "г. Астана", "Сидоров С. С.", "директор"),
        )

    def test_a_known_company_fills_the_row(self):
        company(address="г. Астана", boss="Сидоров С. С.", boss_post="директор")
        self.save(company="ооо «ромашка»")
        item = PracticeAssignment.objects.get(student=self.vera)

        self.assertEqual(item.company, ROMASHKA)
        self.assertEqual(item.address, "г. Астана")
        self.assertEqual(item.boss, "Сидоров С. С.")
        self.assertEqual(PracticeCompany.objects.count(), 1)

    def test_what_the_admin_typed_wins_over_the_directory(self):
        company(address="г. Астана")
        self.save(company=ROMASHKA, address="г. Караганда")
        item = PracticeAssignment.objects.get(student=self.vera)

        self.assertEqual(item.address, "г. Караганда")
        self.assertEqual(PracticeCompany.objects.get().address, "г. Астана")

    def test_the_directory_is_completed_by_later_rows(self):
        company()
        self.save(company=ROMASHKA, address="г. Астана")

        self.assertEqual(PracticeCompany.objects.get().address, "г. Астана")

    def test_editing_the_directory_does_not_change_old_rows(self):
        found = company(address="г. Астана")
        self.save(company=ROMASHKA)
        found.address = "г. Алматы"
        found.save()

        self.assertEqual(
            PracticeAssignment.objects.get(student=self.vera).address, "г. Астана"
        )

    def test_errors_do_not_touch_the_directory(self):
        changed, errors, _notices = self.save(company=ROMASHKA, address="я" * 201)

        self.assertEqual(changed, 0)
        self.assertTrue(errors)
        self.assertFalse(PracticeCompany.objects.exists())


class CompanyPageTests(PagesBase):
    url = "/practice/companies/"

    def test_guest_and_non_staff(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)

        for user in (self.anna, self.teacher_user):
            self.assertEqual(self.get(self.url, user).status_code, 403, user)

        self.assertEqual(self.get(self.url, self.admin).status_code, 200)

    def test_list_with_usage(self):
        company()
        company("ИП Лютик")
        response = self.get(self.url, self.admin)
        used = {r["company"].name: r["used"] for r in response.context["rows"]}

        self.assertEqual(used, {ROMASHKA: 1, "ИП Лютик": 1})

    def test_add(self):
        response = self.post(
            self.url, {"action": "add", "name": "  ПАО  Завод ", "address": "ул. 1"},
            self.admin,
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(PracticeCompany.objects.get().name, "ПАО Завод")

    def test_add_rejects_empty_duplicates_and_long_values(self):
        company("ПАО")

        for data in ({"name": ""}, {"name": "пао"}, {"name": "я" * 201}):
            data["action"] = "add"
            response = self.post(self.url, data, self.admin)

            self.assertTrue(self.texts(response), data)

        self.assertEqual(PracticeCompany.objects.count(), 1)

    def test_save_changes_the_entry_only(self):
        found = company("ИП Лютик")
        self.post(
            self.url,
            {"action": "save", "company": found.pk, "name": "ИП Одуванчик",
             "address": "новый"},
            self.admin,
        )
        found.refresh_from_db()

        self.assertEqual((found.name, found.address), ("ИП Одуванчик", "новый"))
        self.assertEqual(
            PracticeAssignment.objects.get(student=self.boris).company, "ИП Лютик"
        )

    def test_rename_into_a_clash_is_refused(self):
        company("ПАО")
        other = company("АО")
        response = self.post(
            self.url, {"action": "save", "company": other.pk, "name": "пао"}, self.admin
        )

        other.refresh_from_db()

        self.assertEqual(other.name, "АО")
        self.assertTrue(self.texts(response))

    def test_save_of_a_missing_entry(self):
        response = self.post(
            self.url, {"action": "save", "company": 999, "name": "Х"}, self.admin
        )

        self.assertTrue(self.texts(response))
        self.assertFalse(PracticeCompany.objects.exists())

    def test_delete_keeps_the_practices(self):
        found = company()
        self.post(self.url, {"action": "delete", "company": found.pk}, self.admin)

        self.assertFalse(PracticeCompany.objects.exists())
        self.assertEqual(PracticeAssignment.objects.count(), 2)

    def test_non_staff_cannot_post(self):
        self.post(self.url, {"action": "add", "name": "Х"}, self.anna)

        self.assertFalse(PracticeCompany.objects.exists())

    def test_the_directory_feeds_the_practice_page(self):
        company(address="г. Астана")
        page = reverse("practice_detail", kwargs={"practice_id": self.practice.pk})
        admin = self.get(page, self.admin)

        self.assertContains(admin, 'id="practice-companies"')
        self.assertContains(admin, 'list="practice-companies"')
        self.assertContains(admin, 'data-address="г. Астана"')
        self.assertContains(admin, self.url)
        self.assertNotContains(self.get(page, self.anna), "practice-companies")

    def test_home_links_to_the_directory_for_admin_only(self):
        home = reverse("practice_home")

        self.assertContains(self.get(home, self.admin), self.url)
        self.assertNotContains(self.get(home, self.anna), self.url)


class ResultsTests(WorkBase):
    def test_only_students_own_practices_with_a_company(self):
        PracticeAssignment.objects.create(practice=self.practice, student=self.vera)
        results = work.practice_results(self.anna)

        self.assertEqual([r["name"] for r in results], ["Производственная практика"])
        self.assertEqual(results[0]["company"], "ООО «Ромашка»")
        self.assertEqual(work.practice_results(self.vera), [])
        self.assertEqual(work.practice_results(self.stranger), [])

    def test_state_and_score(self):
        self.assertEqual(work.practice_results(self.anna)[0]["label"], "Не начат")
        self.assertIsNone(work.practice_results(self.anna)[0]["score"])

        work.submit_report(self.item, self.report())
        self.assertEqual(
            work.practice_results(self.anna)[0]["label"], "Сдан руководителю"
        )

        work.grade_report(self.item, self.teacher_user, "88", "Хорошо")
        first = work.practice_results(self.anna)[0]

        self.assertEqual((first["score"], first["comment"]), (88, "Хорошо"))
        self.assertEqual(first["state"], work.STATE_GRADED)

    def test_ordered_by_date(self):
        later = Practice.objects.create(
            group=self.group, name="Преддипломная",
            start_date=date(2027, 3, 1), end_date=date(2027, 3, 31),
            supervisor=self.teacher,
        )
        PracticeAssignment.objects.create(practice=later, student=self.anna, company="ПАО")

        self.assertEqual(
            [r["name"] for r in work.practice_results(self.anna)],
            ["Производственная практика", "Преддипломная"],
        )


class OverallPageTests(JournalCase):
    def setUp(self):
        super().setUp()
        self.practice = Practice.objects.create(
            group=self.group, name="Производственная практика",
            start_date=START, end_date=END, supervisor=self.teacher,
        )
        self.item = PracticeAssignment.objects.create(
            practice=self.practice, student=self.anna, company=ROMASHKA
        )
        PracticeReport.objects.create(
            assignment=self.item, body="<p>Текст</p>", score=92
        )

    def test_the_grade_is_shown_for_the_student_and_the_admin(self):
        for user, name, kwargs in (
            (self.anna, "my_all", None),
            (self.admin, "student_all", {"user_id": self.anna.pk}),
        ):
            response = self.open(user, name, kwargs)

            self.assertContains(response, "92 из 100", msg_prefix=str(user))
            self.assertContains(response, "оценка 5", msg_prefix=str(user))
            self.assertContains(response, ROMASHKA)

    def test_the_link_goes_to_those_who_may_open_it(self):
        response = self.open(self.anna, "my_all")
        url = reverse("practice_work", kwargs={"assignment_id": self.item.pk})

        self.assertTrue(response.context["practice"][0]["linked"])
        self.assertContains(response, url)

    def test_no_practice_no_block(self):
        PracticeAssignment.objects.all().delete()
        response = self.open(self.anna, "my_all")

        self.assertEqual(response.context["practice"], [])
        self.assertNotContains(response, "sj-practice")

    def test_practice_does_not_change_the_averages(self):
        self.mark(student=self.anna, score=80)
        history = self.open(self.anna, "my_all").context["history"]

        self.assertEqual(history["average"], 80.0)


class ExportTests(PagesBase):
    def test_lines(self):
        self.entry(START)
        self.entry(START + timedelta(days=1))
        work.submit_report(self.item, self.report())
        work.grade_report(self.item, self.teacher_user, "90", "Молодец")
        from schedule.practice import assignment_rows

        lines = sheet_lines(self.practice, assignment_rows(self.practice))
        by_name = {line[1]: line for line in lines[1:]}
        anna = next(line for name, line in by_name.items() if "Яблокова" in name)
        vera = next(line for name, line in by_name.items() if "Ветрова" in name)

        self.assertEqual(lines[0], HEADERS)
        self.assertEqual(len(lines), 4)
        self.assertEqual(anna[2], ROMASHKA)
        self.assertEqual(anna[4:6], ["Сидоров С. С.", "директор"])
        self.assertEqual(anna[6], "Иванов И. И.")
        self.assertEqual(anna[7:9], ["02.11.2026", "13.11.2026"])
        self.assertEqual(anna[9], 2)
        self.assertEqual(anna[10], "Оценён")
        self.assertEqual(anna[11:], [90, 5, "Молодец"])
        self.assertEqual(vera[2:], ["", "", "", "", "", "", "", 0, "", None, None, ""])

    def test_workbook_is_a_zip_with_the_names(self):
        from schedule.practice import assignment_rows

        data = build_practice_xlsx(self.practice, assignment_rows(self.practice))
        package = zipfile.ZipFile(io.BytesIO(data))
        sheet = package.read("xl/worksheets/sheet1.xml").decode("utf-8")

        self.assertIn("Яблокова", sheet)
        self.assertIn("Ромашка", sheet)

    def url(self):
        return reverse("practice_sheet_xlsx", kwargs={"practice_id": self.practice.pk})

    def test_admin_and_supervisor_download(self):
        for user in (self.admin, self.teacher_user):
            response = self.get(self.url(), user)

            self.assertEqual(response.status_code, 200, user)
            self.assertIn("spreadsheetml", response["Content-Type"])
            self.assertIn("attachment", response["Content-Disposition"])

    def test_student_and_strangers_do_not(self):
        self.assertEqual(self.get(self.url(), self.anna).status_code, 403)
        self.assertEqual(self.get(self.url(), self.other_user).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.url()).status_code, 302)

    def test_a_personal_supervisor_gets_only_their_student(self):
        self.item.supervisor = self.other_teacher
        self.item.save()
        response = self.get(self.url(), self.other_user)
        sheet = zipfile.ZipFile(io.BytesIO(response.content)).read(
            "xl/worksheets/sheet1.xml"
        ).decode("utf-8")

        self.assertIn("Яблокова", sheet)
        self.assertNotIn("Борисов", sheet)

    def test_the_detail_page_has_the_button_and_the_states(self):
        work.submit_report(self.item, self.report())
        page = reverse("practice_detail", kwargs={"practice_id": self.practice.pk})
        admin = self.get(page, self.admin)

        self.assertContains(admin, self.url())
        self.assertContains(admin, "Сдан руководителю")
        self.assertNotContains(self.get(page, self.anna), self.url())

    def test_the_student_sees_the_score_in_the_table(self):
        work.submit_report(self.item, self.report())
        work.grade_report(self.item, self.teacher_user, "77", "")
        page = reverse("practice_detail", kwargs={"practice_id": self.practice.pk})

        self.assertContains(self.get(page, self.anna), "<strong>77</strong>")


class DiaryWordTests(PagesBase):
    def fill(self, count=3):
        for number in range(count):
            self.entry(
                START + timedelta(days=number), title=f"Работа {number}",
                body="Первая строка\nВторая строка",
            )

    def docx(self, data):
        package = zipfile.ZipFile(io.BytesIO(data))

        return package.read("word/document.xml").decode("utf-8")

    def test_no_entries_no_blocks(self):
        self.assertEqual(work.diary_blocks(self.item), [])

    def test_blocks_are_a_heading_and_a_table(self):
        self.fill()
        blocks = work.diary_blocks(self.item)

        self.assertEqual([b.kind for b in blocks], ["h", "table"])
        self.assertEqual(len(blocks[1].rows), 4)
        self.assertEqual(len(work.diary_blocks(self.item, heading=False)), 1)

    def test_diary_only_file(self):
        self.fill()
        xml = self.docx(work.diary_docx(self.item))

        for text in ("Дневник практики", "02.11.2026 (пн)", "Работа 0",
                     "Первая строка", "Вторая строка", "Дата", "Описание"):
            self.assertIn(text, xml)

        self.assertIn("<w:br/>", xml)
        self.assertNotIn('w:type="page"', xml)
        widths = [int(n) for n in re.findall(r'<w:gridCol w:w="(\d+)"/>', xml)]

        self.assertEqual(len(widths), 3)
        self.assertLess(widths[0], widths[1])
        self.assertLess(widths[1], widths[2])

    def test_report_then_the_diary_on_a_new_page(self):
        self.fill()
        report = self.report("<h1>Введение</h1><p>Текст отчёта</p>")
        xml = self.docx(work.report_docx(self.item, report))

        self.assertIn("Отчёт по практике", xml)
        self.assertLess(xml.index("Текст отчёта"), xml.index('w:type="page"'))
        self.assertLess(xml.index('w:type="page"'), xml.index("Работа 0"))
        self.assertIn("Дневник практики", xml)

    def test_diary_can_be_left_out(self):
        self.fill()
        report = self.report()
        xml = self.docx(work.report_docx(self.item, report, diary=False))

        self.assertNotIn("Работа 0", xml)

    def test_without_a_report_the_file_is_the_diary(self):
        self.fill()
        xml = self.docx(work.report_docx(self.item, None))

        self.assertIn("Работа 0", xml)
        self.assertNotIn("Отчёт по практике", xml)
        self.assertNotIn('w:type="page"', xml)

    def test_the_combined_download_works_with_only_a_diary(self):
        self.fill()
        response = self.get(
            reverse("practice_report_docx", kwargs={"assignment_id": self.item.pk}),
            self.anna,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("Работа 0", self.docx(response.content))

    def test_diary_download_page(self):
        url = reverse("practice_diary_docx", kwargs={"assignment_id": self.item.pk})

        empty = self.get(url, self.anna)
        self.assertRedirects(
            empty,
            reverse("practice_work", kwargs={"assignment_id": self.item.pk}),
            fetch_redirect_response=False,
        )

        self.fill()

        for user in (self.anna, self.teacher_user, self.admin):
            response = self.get(url, user)

            self.assertEqual(response.status_code, 200, user)
            self.assertIn("wordprocessingml", response["Content-Type"])
            self.assertIn("attachment", response["Content-Disposition"])

        for user in (self.boris, self.other_user):
            self.assertEqual(self.get(url, user).status_code, 404, user)

    def test_buttons_appear_with_entries(self):
        url = reverse("practice_work", kwargs={"assignment_id": self.item.pk})
        diary = reverse("practice_diary_docx", kwargs={"assignment_id": self.item.pk})

        self.assertNotContains(self.get(url, self.anna), diary)
        self.fill()
        page = self.get(url, self.anna)

        self.assertContains(page, diary)
        self.assertContains(page, "отчёт и дневник")

    def test_entries_text_is_xml_safe(self):
        self.entry(START, title="<a> & b", body="1 < 2\x0b")
        xml = self.docx(work.diary_docx(self.item))

        self.assertIn("&lt;a&gt; &amp; b", xml)


# Чтобы линтер не ругался на служебные импорты, которые нужны другим классам
_ = (END, TODAY, today_is, PracticeDiaryEntry, date)
