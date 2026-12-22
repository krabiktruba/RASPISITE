"""Журнал: ссылки, поиск, сортировка, xlsx (раунд 62)."""

import io
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

from django.http import QueryDict
from django.urls import reverse

from schedule.test_xlsx_io import read_sheet
from schedule.xlsx_io import CONTENT_TYPE

from .journal import Filters, link_groups
from .models import MARK_ABSENT
from .test_journal_chunks import ChunkBase
from .tests import LESSON, JournalBase, today_is

STATIC = Path(__file__).parent / "static" / "diary"
STYLE = Path(__file__).parent.parent / "schedule" / "static" / "style.css"


class JournalToolsBase(JournalBase):
    def card_link(self, student):
        return reverse("student_card", kwargs={"user_id": student.pk})

    def make_curator(self):
        type(self.group).objects.filter(pk=self.group.pk).update(
            group_curator=self.teacher
        )


class StudentLinkTests(JournalToolsBase):
    def test_admin_gets_links(self):
        response = self.journal(self.admin, self.week_params())

        for student in (self.anna, self.boris, self.vera):
            self.assertContains(response, self.card_link(student))

        self.assertEqual(
            response.context["link_groups"], [self.group.pk]
        )

    def test_plain_teacher_gets_text_without_links(self):
        response = self.journal(self.teacher_user, self.week_params())

        for student in (self.anna, self.boris, self.vera):
            self.assertNotContains(response, self.card_link(student))

        self.assertContains(response, "Яблокова")
        self.assertEqual(response.context["link_groups"], [])

    def test_curator_gets_links_for_his_group(self):
        self.make_curator()

        response = self.journal(self.teacher_user, self.week_params())

        self.assertContains(response, self.card_link(self.anna))

    def test_links_follow_groups_not_the_whole_page(self):
        self.make_curator()
        response = self.journal(
            self.teacher_user,
            {"f": "1", "week": "1", "date": "2026-10-19", "group": "all"},
        )

        self.assertEqual(response.context["link_groups"], [self.group.pk])

    def test_averages_mode_follows_the_same_rule(self):
        params = self.week_params(avg="1")

        admin = self.journal(self.admin, params)
        teacher = self.journal(self.teacher_user, params)

        self.assertContains(admin, self.card_link(self.anna))
        self.assertNotContains(teacher, self.card_link(self.anna))
        self.assertContains(teacher, "Яблокова")

    def test_link_groups_helper(self):
        self.assertEqual(link_groups({3: True, 1: True, 2: False}), [1, 3])
        self.assertEqual(link_groups({}), [])

    def test_the_card_really_is_closed_to_a_plain_teacher(self):
        # Почему ссылку не показываем: по ней был бы отказ
        self.client.force_login(self.teacher_user)

        self.assertEqual(
            self.client.get(self.card_link(self.anna)).status_code, 403
        )


class SubjectLinkTests(JournalToolsBase):
    def setUp(self):
        self.add_lesson(self.other_teacher, "Химия")

    def columns(self, response):
        return [c["subject"] for c in response.context["columns"]]

    def test_subject_url_keeps_period_groups_and_filters_by_subject(self):
        response = self.journal(self.admin, self.week_params())
        url = response.context["columns"][0]["subject_url"]
        parts = urlsplit(url)
        query = parse_qs(parts.query)

        self.assertEqual(parts.path, reverse("diary_journal"))
        self.assertEqual(query["f"], ["1"])
        self.assertEqual(query["week"], ["1"])
        self.assertEqual(query["date"], ["2026-10-19"])
        self.assertEqual(query["group"], [str(self.group.pk)])
        self.assertEqual(query["subject"], ["Математика"])

    def test_page_has_the_subject_link_and_keeps_the_lesson_link(self):
        response = self.journal(self.admin, self.week_params())
        lesson = reverse("diary_group", kwargs={"group_id": self.group.pk})

        self.assertContains(response, 'class="journal-subject-link"', count=2)
        self.assertContains(response, "Журнал по предмету «Математика»")
        self.assertContains(response, f'href="{lesson}?date=2026-10-19"')

    def test_following_the_link_shows_only_that_subject(self):
        first = self.journal(self.admin, self.week_params())
        self.assertEqual(self.columns(first), ["Математика", "Химия"])

        url = first.context["columns"][1]["subject_url"]
        self.client.force_login(self.admin)

        with today_is(LESSON):
            second = self.client.get(url)

        self.assertEqual(self.columns(second), ["Химия"])

    def test_teacher_has_links_only_for_what_he_sees(self):
        response = self.journal(self.teacher_user, self.week_params())

        self.assertEqual(self.columns(response), ["Математика"])
        self.assertContains(response, 'class="journal-subject-link"', count=1)

    def test_filters_params_override_for_subjects(self):
        filters = Filters(QueryDict("f=1&group=1&subject=А&subject=Б"), LESSON)

        self.assertIn(("subject", "Б"), filters.params())
        self.assertEqual(
            [p for p in filters.params(subjects=["В"]) if p[0] == "subject"],
            [("subject", "В")],
        )


class ToolsMarkupTests(JournalToolsBase):
    def setUp(self):
        self.add_lesson(self.other_teacher, "Химия")

    def test_search_box_and_scripts(self):
        response = self.journal(self.admin, self.week_params())

        self.assertContains(response, "data-journal-search")
        self.assertContains(response, "data-journal-found")
        self.assertContains(response, "по загруженным строкам")
        self.assertContains(response, "journal_tools.js")
        self.assertContains(response, 'class="diary-scroll journal-scroll"')

    def test_grid_headers_are_sortable(self):
        response = self.journal(self.admin, self.week_params())

        for col, kind in ((0, "text"), (1, "text"), (2, "num"), (3, "num")):
            self.assertContains(
                response, f'data-sort="{kind}" data-sort-col="{col}"'
            )

        # два занятия: столбцы ячеек 4 и 5 (после студента, группы, 2 итогов)
        self.assertContains(response, 'data-sort-col="4"')
        self.assertContains(response, 'data-sort-col="5"')
        self.assertNotContains(response, 'data-sort-col="6"')
        self.assertContains(response, "data-journal-row", count=3)

    def test_averages_headers_are_sortable_too(self):
        response = self.journal(self.admin, self.week_params(avg="1"))
        subjects = len(response.context["avg"]["subjects"])

        self.assertContains(response, 'data-sort="num" data-sort-col="2"')
        self.assertContains(
            response, f'data-sort="num" data-sort-col="{subjects + 2}"'
        )
        self.assertContains(response, "data-journal-row", count=3)

    def test_no_tools_without_groups(self):
        response = self.journal(self.admin)

        self.assertNotContains(response, "data-journal-search")


class StaticTests(JournalToolsBase):
    def test_script_markers(self):
        script = (STATIC / "journal_tools.js").read_text(encoding="utf-8")

        for part in (
            "data-journal-search", "journal:rows", "localeCompare",
            "aria-sort", "is-filtered", "tr[data-journal-row]",
        ):
            self.assertIn(part, script)

    def test_rows_script_announces_new_rows(self):
        script = (STATIC / "journal_rows.js").read_text(encoding="utf-8")

        self.assertIn('new CustomEvent("journal:rows")', script)

    def test_sticky_header_css(self):
        css = STYLE.read_text(encoding="utf-8")

        self.assertRegex(css, r"\.journal-scroll \{[^}]*overflow: auto")
        self.assertRegex(css, r"\.journal-scroll \{[^}]*max-height")
        self.assertRegex(css, r"\.journal-grid thead th \{[^}]*position: sticky")
        self.assertIn(".journal-grid tr.is-filtered", css)


class ChunkLinksTests(ChunkBase):
    def test_loaded_rows_follow_the_same_link_rule(self):
        admin = self.rows(self.group).json()["html"]
        teacher = self.rows(
            self.group, self.teacher_user,
            params={"f": "1", "week": "1", "date": "2026-10-19",
                    "group": "all"},
        ).json()["html"]
        link = reverse("student_card", kwargs={"user_id": self.boris.pk})

        self.assertIn(link, admin)
        self.assertNotIn(link, teacher)
        self.assertIn("Борисов", teacher)
        self.assertIn("data-journal-row", teacher)

    def test_folded_page_has_the_tools(self):
        response = self.folded()

        self.assertContains(response, "data-journal-search")
        self.assertContains(response, 'data-sort-col="0"')


class XlsxExportTests(JournalToolsBase):
    def export(self, user, params=None, **extra):
        self.client.force_login(user)
        query = {
            **(self.week_params() if params is None else params),
            "format": "xlsx", **extra,
        }

        with today_is(LESSON):
            return self.client.get(reverse("diary_journal_export"), query)

    def test_headers(self):
        response = self.export(self.admin)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], CONTENT_TYPE)
        self.assertEqual(
            response["Content-Disposition"],
            'attachment; filename="raspisite_journal_2026-10-19.xlsx"',
        )

        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            self.assertIsNone(archive.testzip())

    def test_default_format_is_still_csv(self):
        self.client.force_login(self.admin)

        with today_is(LESSON):
            response = self.client.get(
                reverse("diary_journal_export"), self.week_params()
            )

        self.assertTrue(response["Content-Type"].startswith("text/csv"))

    def test_unknown_format_falls_back_to_csv(self):
        response = self.export(self.admin, format="docx")

        self.assertTrue(response["Content-Type"].startswith("text/csv"))

    def test_grid_rows_with_numbers(self):
        self.mark(student=self.anna, score=80)
        self.mark(student=self.boris, kind=MARK_ABSENT, score=None)

        rows = read_sheet(self.export(self.admin).content)

        self.assertEqual(
            rows[0][:5],
            ["Студент", "Группа", "Оценок", "Средний",
             "19.10.2026 · 1 пара · Математика"],
        )
        by_name = {row[0].split()[0]: row for row in rows[1:]}

        self.assertEqual(by_name["Яблокова"][2:5], [1, 80.0, 80])
        self.assertEqual(by_name["Борисов"][2:5], [0, None, "Н"])
        # пустые ячейки в конце строки в файле не хранятся
        self.assertEqual(by_name["Ветрова"][2:], [0])
        self.assertEqual(len(rows), 4)

    def test_numbers_are_numbers_not_text(self):
        self.mark(student=self.anna, score=80)

        with zipfile.ZipFile(io.BytesIO(self.export(self.admin).content)) as z:
            root = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))

        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        cells = {
            c.get("r"): c for c in root.iterfind(".//m:c", ns)
        }
        # Яблокова — последняя в списке, строка 4: Оценок (C), Средний (D)
        self.assertIsNone(cells["C4"].get("t"))
        self.assertIsNone(cells["D4"].get("t"))
        self.assertIsNone(cells["E4"].get("t"))
        self.assertEqual(cells["E4"].find("m:v", ns).text, "80")

    def test_averages_mode(self):
        self.mark(student=self.anna, score=80)

        rows = read_sheet(self.export(self.admin, avg="1").content)

        self.assertEqual(rows[0][:2], ["Студент", "Группа"])
        self.assertEqual(rows[0][-1], "Общий")
        by_name = {row[0]: row for row in rows[1:]}
        last = len(rows[0]) - 1
        anna = next(r for n, r in by_name.items() if n.startswith("Яблокова"))
        boris = next(r for n, r in by_name.items() if n.startswith("Борисов"))

        self.assertEqual(anna[last], 80.0)
        self.assertLessEqual(len(boris), last)
        self.assertIn("Итого: А-01", by_name)

    def test_teacher_gets_only_his_subjects(self):
        self.add_lesson(self.other_teacher, "Химия")

        admin = read_sheet(self.export(self.admin).content)[0]
        teacher = read_sheet(self.export(self.teacher_user).content)[0]

        self.assertEqual(len(admin) - len(teacher), 1)
        self.assertTrue(all("Химия" not in str(c) for c in teacher))

    def test_folded_selection_is_exported_in_full(self):
        from unittest import mock

        with mock.patch("diary.journal.AUTO_EXPAND_STUDENTS", 1):
            rows = read_sheet(self.export(self.admin).content)

        self.assertEqual(len(rows), 4)

    def test_everyone_else_is_refused(self):
        self.assertEqual(self.export(self.anna).status_code, 403)

        self.client.logout()
        response = self.client.get(
            reverse("diary_journal_export"), {"format": "xlsx"}
        )

        self.assertEqual(response.status_code, 302)

    def test_without_groups_goes_back_to_the_journal(self):
        response = self.export(self.admin, {"f": "1", "week": "1"})

        self.assertRedirects(
            response, reverse("diary_journal"), fetch_redirect_response=False
        )

    def test_names_that_look_like_formulas_stay_text(self):
        self.anna.last_name = "=1+1"
        self.anna.save()

        rows = read_sheet(self.export(self.admin).content)

        self.assertIn("=1+1", " ".join(row[0] for row in rows[1:]))

    def test_page_offers_the_xlsx_link(self):
        response = self.journal(self.admin, self.week_params())
        url = response.context["export_xlsx_url"]

        self.assertTrue(url.endswith("&format=xlsx"))
        self.assertTrue(url.startswith(response.context["export_url"]))
        self.assertContains(response, 'class="date-nav-link journal-export-xlsx"')
        self.assertContains(response, "в XLSX")
        # CSV-кнопка прежняя
        self.assertContains(response, "экспорт по текущим настройкам")

    def test_no_xlsx_link_without_groups(self):
        response = self.journal(self.admin)

        self.assertEqual(response.context["export_xlsx_url"], "")
        self.assertNotContains(response, "в XLSX")

    def test_link_downloads_the_same_table(self):
        self.mark(student=self.anna, score=80)
        page = self.journal(self.admin, self.week_params())
        self.client.force_login(self.admin)

        with today_is(LESSON):
            file = self.client.get(page.context["export_xlsx_url"])

        self.assertEqual(file["Content-Type"], CONTENT_TYPE)
        self.assertEqual(len(read_sheet(file.content)), 4)
