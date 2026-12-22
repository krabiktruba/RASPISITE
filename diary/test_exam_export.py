"""Печатные формы по экзаменам и список событий (раунд 74)."""

import io
import zipfile
from datetime import date

from django.test import SimpleTestCase
from django.urls import reverse

from schedule.context import zone_of
from schedule.limits import LAST_PAIR
from schedule.models import (
    EXAM_CONSULT,
    EXAM_CREDIT,
    EXAM_DEFENSE,
    EXAM_EXAM,
    EXAM_QUALIFYING,
    EXAM_RETAKE,
)
from schedule.test_xlsx_io import read_sheet
from schedule.xlsx_io import (
    CONTENT_TYPE,
    FORM_STYLES,
    build_form_xlsx,
    build_xlsx,
)

from .exam_export import (
    SHEET_TITLES,
    build_sheet_xlsx,
    consultation_rows,
    event_row,
    events_for,
    schedule_rows,
    sheet_rows,
)
from .exam_results import event_rows
from .exam_views import _period
from .grade_types import type_by_code
from .models import MARK_ABSENT, MARK_PASS, MARK_SCORE, ExamEntry, Mark
from .test_exams import EXAM_DAY, TODAY, ExamBase
from .tests import make_teacher_user, today_is

NEXT_DAY = date(2026, 10, 21)
THIRD_DAY = date(2026, 10, 22)


def sheet_xml(content):
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return archive.read("xl/worksheets/sheet1.xml").decode("utf-8")


def texts(rows):
    """Все непустые значения строк одним списком."""
    return [value for row in rows for value in row if value not in (None, "")]


class FormBuilderTests(SimpleTestCase):
    def build(self, **kwargs):
        rows = [
            [("Ведомость", "title")],
            [],
            [("№", "head"), ("Студент", "head")],
            [(1, "center"), ("Иванов", "cell")],
            [("=1+1", "cell")],
        ]

        return build_form_xlsx(rows, title="Форма", **kwargs)

    def test_values_survive(self):
        rows = read_sheet(self.build())

        self.assertEqual(rows[0], ["Ведомость"])
        self.assertEqual(rows[2], ["№", "Студент"])
        self.assertEqual(rows[3], [1, "Иванов"])

    def test_a_formula_stays_text(self):
        self.assertIn("t=\"inlineStr\"", sheet_xml(self.build()))
        self.assertEqual(read_sheet(self.build())[4], ["=1+1"])

    def test_styles_are_applied(self):
        xml = sheet_xml(self.build())

        self.assertIn(f's="{FORM_STYLES["title"]}"', xml)
        self.assertIn(f's="{FORM_STYLES["head"]}"', xml)
        self.assertIn(f's="{FORM_STYLES["cell"]}"', xml)

    def test_merges(self):
        xml = sheet_xml(self.build(merges=["A1:B1"]))

        self.assertIn('<mergeCells count="1"><mergeCell ref="A1:B1"/>', xml)
        self.assertNotIn("<mergeCells", sheet_xml(self.build()))

    def test_page_setup(self):
        portrait = sheet_xml(self.build())
        landscape = sheet_xml(self.build(landscape=True))

        self.assertIn('orientation="portrait"', portrait)
        self.assertIn('orientation="landscape"', landscape)
        self.assertIn('fitToPage="1"', portrait)
        self.assertIn('paperSize="9"', portrait)

    def test_widths(self):
        xml = sheet_xml(self.build(widths=[5, 30]))

        self.assertIn('<col min="2" max="2" width="30" customWidth="1"/>', xml)

    def test_unknown_style_is_an_error(self):
        with self.assertRaises(KeyError):
            build_form_xlsx([[("x", "nope")]])

    def test_the_package_has_every_part(self):
        with zipfile.ZipFile(io.BytesIO(self.build())) as archive:
            names = set(archive.namelist())

        self.assertEqual(names, {
            "[Content_Types].xml", "_rels/.rels", "xl/workbook.xml",
            "xl/_rels/workbook.xml.rels", "xl/styles.xml",
            "xl/worksheets/sheet1.xml",
        })

    def test_the_plain_table_builder_is_unchanged(self):
        rows = read_sheet(build_xlsx([["a", "b"], [1, 2]], title="T"))

        self.assertEqual(rows, [["a", "b"], [1, 2]])

    def test_the_styles_part_counts_match(self):
        with zipfile.ZipFile(io.BytesIO(self.build())) as archive:
            styles = archive.read("xl/styles.xml").decode("utf-8")

        self.assertIn('<cellXfs count="8">', styles)
        self.assertEqual(styles.count("<xf ") - 1, 8)  # минус cellStyleXfs


class SheetTests(ExamBase):
    def rows_of(self, event):
        lines, merges = sheet_rows(event, event_rows(event))

        return lines, merges

    def values(self, event):
        lines, _ = self.rows_of(event)

        return [
            [cell[0] if isinstance(cell, tuple) else cell for cell in row]
            for row in lines
        ]

    def test_titles_by_kind(self):
        for kind, title in SHEET_TITLES.items():
            with self.subTest(kind=kind):
                event = self.event(kind=kind)

                self.assertEqual(self.values(event)[0], [title])

    def test_every_kind_but_a_consultation_has_a_title(self):
        self.assertEqual(
            set(SHEET_TITLES),
            {EXAM_EXAM, EXAM_CREDIT, EXAM_DEFENSE, EXAM_RETAKE, EXAM_QUALIFYING},
        )

    def test_header_lines(self):
        event = self.event(
            time_text="9:00", room="214", examiner=self.other_teacher,
            commission="Сидоров С. С.", note="с зачёткой",
        )
        found = texts(self.values(event))

        for line in (
            "Группа: А-01", "Предмет: Физика", "Дата: 20.10.2026, вторник",
            "Время: 9:00", "Аудитория: 214", "Экзаменатор: Петров П. П.",
            "Комиссия: Сидоров С. С.", "Примечание: с зачёткой",
        ):
            self.assertIn(line, found)

    def test_empty_details_are_left_out(self):
        found = texts(self.values(self.event()))

        self.assertFalse([t for t in found if str(t).startswith("Время:")])
        self.assertFalse([t for t in found if str(t).startswith("Комиссия:")])
        self.assertFalse([t for t in found if str(t).startswith("Примечание:")])

    def test_the_table(self):
        event = self.event()
        values = self.values(event)
        head = values.index(["№", "Студент", "Допуск", "Результат", "Подпись"])
        body = values[head + 1:head + 4]

        self.assertEqual([row[0] for row in body], [1, 2, 3])
        self.assertIn("Борисов", body[0][1])
        self.assertIn("Яблокова", body[2][1])
        self.assertEqual({row[2] for row in body}, {"допущен"})

    def test_results_and_summary(self):
        event = self.event()
        exam = type_by_code("exam")
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=EXAM_DAY,
            pair_number=LAST_PAIR, kind=MARK_SCORE, score=80, grade_type=exam,
        )
        Mark.objects.create(
            student=self.boris, pair=self.physics, lesson_date=EXAM_DAY,
            pair_number=LAST_PAIR, kind=MARK_ABSENT, grade_type=exam,
        )
        values = self.values(event)
        head = values.index(["№", "Студент", "Допуск", "Результат", "Подпись"])
        body = {row[1].split()[0]: row for row in values[head + 1:head + 4]}
        found = texts(values)

        self.assertEqual(body["Яблокова"][3], 80)
        self.assertEqual(body["Борисов"][3], "Н")
        self.assertEqual(body["Ветрова"][3], "")

        for line in (
            "Всего в списке: 3", "Допущено: 3", "Не допущено: 0",
            "Явилось: 1", "Не явилось: 1", "Средний балл: 80,0",
        ):
            self.assertIn(line, found)

    def test_a_refusal_is_shown(self):
        event = self.event()
        ExamEntry.objects.create(event=event, student=self.anna, admitted=False)
        found = texts(self.values(event))

        self.assertIn("не допущен", found)
        self.assertIn("Допущено: 2", found)
        self.assertIn("Не допущено: 1", found)

    def test_no_average_without_scores(self):
        found = texts(self.values(self.event()))

        self.assertFalse([t for t in found if str(t).startswith("Средний")])

    def test_signatures(self):
        found = texts(self.values(self.event(examiner=self.other_teacher)))
        sign = [t for t in found if str(t).startswith("Экзаменатор: _")]

        self.assertEqual(len(sign), 1)
        self.assertIn("Петров П. П.", sign[0])
        self.assertTrue(any(str(t).startswith("Дата заполнения") for t in found))
        self.assertFalse(any(str(t).startswith("Члены комиссии") for t in found))

    def test_the_teacher_of_the_subject_signs_when_there_is_no_examiner(self):
        found = texts(self.values(self.event()))

        self.assertTrue(any(
            str(t).startswith("Экзаменатор: _") and "Петров П. П." in str(t)
            for t in found
        ))

    def test_a_commission_has_signature_lines(self):
        found = texts(self.values(self.event(commission="Сидоров С. С.")))

        self.assertIn("Члены комиссии: Сидоров С. С.", found)
        self.assertTrue(any(str(t).startswith("Подписи: _") for t in found))

    def test_a_credit_sheet(self):
        event = self.event(kind=EXAM_CREDIT)
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=EXAM_DAY,
            pair_number=LAST_PAIR, kind=MARK_PASS, grade_type=type_by_code("credit"),
        )
        values = self.values(event)
        found = texts(values)

        self.assertEqual(values[0], ["Зачётная ведомость"])
        self.assertIn("З", found)
        self.assertFalse(any(str(t).startswith("Средний") for t in found))

    def test_a_retake_sheet_lists_only_its_students(self):
        retake = self.event(kind=EXAM_RETAKE, day=date(2026, 10, 28))
        ExamEntry.objects.create(
            event=retake, student=self.anna, note="30 баллов: Экзамен 20.10"
        )
        values = self.values(retake)
        head = values.index(["№", "Студент", "Основание", "Результат", "Подпись"])
        found = texts(values)

        self.assertIn("30 баллов: Экзамен 20.10", values[head + 1])
        self.assertIn("Всего в списке: 1", found)
        self.assertFalse(any(str(t).startswith("Допущено") for t in found))

    def test_merges_cover_the_text_lines_only(self):
        _, merges = self.rows_of(self.event())

        self.assertEqual(merges[0], "A1:E1")
        self.assertTrue(all(ref.startswith("A") and ":E" in ref for ref in merges))
        self.assertEqual(len(merges), len(set(merges)))

    def test_the_file_opens(self):
        event = self.event(room="214")
        rows = read_sheet(build_sheet_xlsx(event, event_rows(event)))

        self.assertEqual(rows[0], ["Экзаменационная ведомость"])
        self.assertIn("Аудитория: 214", texts(rows))


class EventRowTests(ExamBase):
    def test_fields(self):
        event = self.event(
            time_text="9:00", room="214", examiner=self.other_teacher,
            commission="Сидоров С. С.", note="важно",
        )
        row = event_row(event)

        self.assertEqual(row["id"], event.pk)
        self.assertEqual(row["date"], EXAM_DAY)
        self.assertEqual(row["weekday"], "Вторник")
        self.assertEqual(row["group"], "А-01")
        self.assertEqual(row["kind_label"], "Экзамен")
        self.assertEqual(row["subject"], "Физика")
        self.assertEqual(row["examiner"], "Петров П. П.")
        self.assertEqual(row["examiner_id"], self.other_teacher.pk)
        self.assertEqual(row["teacher_id"], self.other_teacher.pk)

    def test_no_examiner(self):
        row = event_row(self.event())

        self.assertEqual(row["examiner"], "")
        self.assertIsNone(row["examiner_id"])


class EventsForTests(ExamBase):
    def setUp(self):
        self.exam = self.event()
        self.consult = self.event(kind=EXAM_CONSULT, day=NEXT_DAY)
        self.other = self.other_group("В-03")
        self.foreign = self.event(group=self.other)

    def ids(self, user, first=date(2026, 10, 1), last=date(2026, 11, 30), **kw):
        return [row["id"] for row in events_for(user, first, last, **kw)]

    def test_the_admin_sees_everything_in_order(self):
        self.assertEqual(
            self.ids(self.admin),
            [self.exam.pk, self.foreign.pk, self.consult.pk],
        )

    def test_the_period_is_inclusive(self):
        self.assertEqual(
            self.ids(self.admin, EXAM_DAY, EXAM_DAY),
            [self.exam.pk, self.foreign.pk],
        )
        self.assertEqual(self.ids(self.admin, NEXT_DAY, NEXT_DAY), [self.consult.pk])
        self.assertEqual(self.ids(self.admin, date(2026, 11, 1), date(2026, 11, 30)), [])

    def test_group_filter(self):
        self.assertEqual(
            self.ids(self.admin, group_id=self.group.pk),
            [self.exam.pk, self.consult.pk],
        )

    def test_consultation_filter(self):
        self.assertEqual(
            self.ids(self.admin, consultations=True), [self.consult.pk]
        )
        self.assertEqual(
            self.ids(self.admin, consultations=False),
            [self.exam.pk, self.foreign.pk],
        )

    def test_a_student_sees_only_the_own_group(self):
        self.assertEqual(self.ids(self.anna), [self.exam.pk, self.consult.pk])
        self.assertEqual(self.ids(self.stranger), [])

    def test_a_student_cannot_ask_for_another_group(self):
        self.assertEqual(
            self.ids(self.anna, group_id=self.other.pk), []
        )

    def test_a_teacher_sees_events_of_the_own_subjects(self):
        self.assertEqual(
            self.ids(self.other_user),
            [self.exam.pk, self.foreign.pk, self.consult.pk],
        )
        self.assertEqual(self.ids(self.teacher_user), [])

    def test_a_teacher_sees_events_where_he_is_the_examiner(self):
        self.exam.examiner = self.teacher
        self.exam.save()

        self.assertEqual(self.ids(self.teacher_user), [self.exam.pk])

    def test_a_teacher_without_events_sees_nothing(self):
        user, _teacher = make_teacher_user("Сидоров С. С.", "sidorov@gmail.com")

        self.assertEqual(self.ids(user), [])


class ListRowsTests(ExamBase):
    def rows(self):
        return [
            event_row(self.event(
                time_text="9:00", room="214", examiner=self.other_teacher,
                commission="Сидоров С. С.",
            )),
            event_row(self.event(kind=EXAM_CONSULT, day=NEXT_DAY)),
        ]

    def test_schedule(self):
        lines, merges = schedule_rows(self.rows(), EXAM_DAY, NEXT_DAY, "А-01")
        values = [[c[0] for c in row] for row in lines]

        self.assertEqual(values[0], ["Расписание сессии"])
        self.assertEqual(
            values[1],
            ["Период: 20.10.2026 — 21.10.2026. Группа: А-01"],
        )
        self.assertEqual(values[3][:3], ["Дата", "День", "Время"])
        self.assertEqual(values[4][0], "20.10.2026")
        self.assertEqual(values[4][1], "Вторник")
        self.assertIn("Экзамен", values[4])
        self.assertIn("Сидоров С. С.", values[4])
        self.assertEqual(values[5][4], "Консультация")
        self.assertEqual(merges[:2], ["A1:I1", "A2:I2"])

    def test_schedule_without_a_group_name(self):
        lines, _ = schedule_rows([], EXAM_DAY, EXAM_DAY)

        self.assertEqual(lines[1][0][0], "Период: 20.10.2026 — 20.10.2026")

    def test_an_empty_schedule_says_so(self):
        lines, merges = schedule_rows([], EXAM_DAY, NEXT_DAY)

        self.assertEqual(lines[4][0][0], "За этот период событий нет.")
        self.assertIn("A5:I5", merges)

    def test_consultations(self):
        lines, merges = consultation_rows(self.rows()[1:], EXAM_DAY, NEXT_DAY)
        values = [[c[0] for c in row] for row in lines]

        self.assertEqual(values[0], ["График консультаций"])
        self.assertEqual(values[3][-1], "Преподаватель")
        self.assertEqual(values[4][-1], "Петров П. П.")  # ведёт предмет
        self.assertEqual(merges[:2], ["A1:G1", "A2:G2"])

    def test_the_examiner_wins_over_the_teacher_of_the_subject(self):
        row = event_row(self.event(
            kind=EXAM_CONSULT, day=NEXT_DAY, examiner=self.teacher
        ))
        lines, _ = consultation_rows([row], NEXT_DAY, NEXT_DAY)

        self.assertEqual(lines[4][-1][0], "Иванов И. И.")

    def test_an_empty_chart(self):
        lines, merges = consultation_rows([], EXAM_DAY, NEXT_DAY)

        self.assertEqual(lines[4][0][0], "За этот период консультаций нет.")
        self.assertIn("A5:G5", merges)


class PeriodTests(SimpleTestCase):
    def test_a_good_period(self):
        self.assertEqual(
            _period({"from": "2026-10-01", "to": "2026-10-31"}, TODAY),
            (date(2026, 10, 1), date(2026, 10, 31)),
        )

    def test_junk_falls_back_to_sixty_days(self):
        for params in (
            {}, {"from": "x", "to": "y"}, {"from": "2026-10-01"},
            {"from": "2026-10-31", "to": "2026-10-01"},
            {"from": "2026-13-01", "to": "2026-14-01"},
        ):
            with self.subTest(params=params):
                self.assertEqual(
                    _period(params, TODAY), (TODAY, date(2026, 12, 11))
                )

    def test_a_huge_period_is_clamped(self):
        first, last = _period({"from": "2020-01-01", "to": "2030-01-01"}, TODAY)

        self.assertEqual(first, date(2020, 1, 1))
        self.assertEqual((last - first).days, 366)


class OverviewPageTests(ExamBase):
    def setUp(self):
        self.exam = self.event(time_text="9:00", room="214")
        self.consult = self.event(kind=EXAM_CONSULT, day=NEXT_DAY)
        self.other = self.other_group("В-03")
        self.foreign = self.event(group=self.other, day=THIRD_DAY)

    def open(self, user=None, query=""):
        self.client.force_login(user or self.admin)

        with today_is(TODAY):
            return self.client.get(reverse("exam_overview") + query)

    def test_guest_is_sent_to_login(self):
        self.assertEqual(self.client.get(reverse("exam_overview")).status_code, 302)

    def test_the_admin_sees_every_event(self):
        response = self.open()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["rows"]), 3)
        self.assertContains(response, "ЭКЗАМЕНЫ")
        self.assertContains(response, "В-03")
        self.assertContains(response, "9:00")

    def test_the_default_period_starts_today(self):
        response = self.open()

        self.assertEqual(response.context["first"], "2026-10-12")
        self.assertEqual(response.context["last"], "2026-12-11")

    def test_the_period_filter(self):
        response = self.open(query="?from=2026-10-21&to=2026-10-21")

        self.assertEqual(
            [row["id"] for row in response.context["rows"]], [self.consult.pk]
        )

    def test_the_group_filter(self):
        response = self.open(query=f"?group={self.group.pk}")

        self.assertEqual(
            [row["id"] for row in response.context["rows"]],
            [self.exam.pk, self.consult.pk],
        )

    def test_a_junk_group_is_ignored(self):
        self.assertEqual(len(self.open(query="?group=abc").context["rows"]), 3)

    def test_the_kind_filter(self):
        only = self.open(query="?show=consult").context["rows"]
        without = self.open(query="?show=exams").context["rows"]
        junk = self.open(query="?show=party").context["rows"]

        self.assertEqual([row["id"] for row in only], [self.consult.pk])
        self.assertEqual(len(without), 2)
        self.assertEqual(len(junk), 3)

    def test_the_admin_can_pick_any_group(self):
        response = self.open()
        names = [name for _pk, name in response.context["groups"]]

        self.assertTrue(response.context["can_choose_group"])
        self.assertIn("В-03", names)
        self.assertIn("А-01", names)
        self.assertEqual(names, sorted(names))

    def test_a_student_sees_the_own_group_without_the_picker(self):
        response = self.open(self.anna)

        self.assertEqual(len(response.context["rows"]), 2)
        self.assertNotContains(response, "В-03")
        self.assertFalse(response.context["can_choose_group"])
        self.assertNotContains(response, "Ведомость</a>")

    def test_a_student_of_another_group_sees_nothing(self):
        response = self.open(self.stranger)

        self.assertEqual(response.context["rows"], [])
        self.assertContains(response, "событий нет")

    def test_sheet_links_for_the_admin_skip_consultations(self):
        rows = {row["id"]: row for row in self.open().context["rows"]}

        self.assertEqual(
            rows[self.exam.pk]["sheet_url"],
            reverse("exam_event", kwargs={"event_id": self.exam.pk}),
        )
        self.assertEqual(rows[self.consult.pk]["sheet_url"], "")

    def test_a_teacher_gets_links_for_the_own_events_only(self):
        self.exam.examiner = self.teacher
        self.exam.save()
        rows = {
            row["id"]: row
            for row in self.open(self.teacher_user).context["rows"]
        }

        self.assertEqual(list(rows), [self.exam.pk])
        self.assertTrue(rows[self.exam.pk]["sheet_url"])

    def test_export_links_keep_the_filters(self):
        response = self.open(query=f"?from=2026-10-01&to=2026-10-31&group={self.group.pk}")

        for url, form in (
            (response.context["schedule_url"], "schedule"),
            (response.context["consult_url"], "consult"),
        ):
            self.assertIn("from=2026-10-01", url)
            self.assertIn("to=2026-10-31", url)
            self.assertIn(f"group={self.group.pk}", url)
            self.assertIn(f"form={form}", url)

    def test_the_group_schedule_page_links_here(self):
        self.client.force_login(self.anna)

        with today_is(TODAY):
            response = self.client.get(
                reverse("group_schedule", kwargs={"group_id": self.group.pk})
            )

        self.assertContains(
            response, f'{reverse("exam_overview")}?group={self.group.pk}'
        )

    def test_the_page_is_in_the_schedule_zone(self):
        self.assertEqual(zone_of("exam_overview"), ("schedule", "Расписание"))


class ExportViewTests(ExamBase):
    def setUp(self):
        self.exam = self.event(time_text="9:00", room="214")
        self.consult = self.event(kind=EXAM_CONSULT, day=NEXT_DAY)
        self.other = self.other_group("В-03")
        self.foreign = self.event(group=self.other, day=THIRD_DAY)

    def export(self, user=None, **params):
        self.client.force_login(user or self.admin)
        params.setdefault("from", "2026-10-01")
        params.setdefault("to", "2026-11-30")

        with today_is(TODAY):
            return self.client.get(reverse("exam_export"), params)

    def test_guest_is_sent_to_login(self):
        self.assertEqual(self.client.get(reverse("exam_export")).status_code, 302)

    def test_the_schedule_file(self):
        response = self.export(form="schedule")
        rows = read_sheet(response.content)

        self.assertEqual(response["Content-Type"], CONTENT_TYPE)
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("session_schedule", response["Content-Disposition"])
        self.assertEqual(rows[0], ["Расписание сессии"])
        self.assertEqual(len(rows) - 4, 3)

    def test_a_group_title_and_filter(self):
        rows = read_sheet(self.export(form="schedule", group=self.group.pk).content)

        self.assertIn("Группа: А-01", rows[1][0])
        self.assertEqual(len(rows) - 4, 2)

    def test_the_default_form_is_the_schedule(self):
        rows = read_sheet(self.export().content)

        self.assertEqual(rows[0], ["Расписание сессии"])

    def test_the_consultation_file(self):
        response = self.export(form="consult")
        rows = read_sheet(response.content)

        self.assertIn("consultations", response["Content-Disposition"])
        self.assertEqual(rows[0], ["График консультаций"])
        self.assertEqual(len(rows) - 4, 1)
        self.assertIn("21.10.2026", rows[4])

    def test_an_empty_period(self):
        rows = read_sheet(self.export(**{"from": "2026-11-01", "to": "2026-11-05"}).content)

        self.assertEqual(rows[4], ["За этот период событий нет."])

    def test_a_junk_period_uses_the_default(self):
        rows = read_sheet(self.export(**{"from": "x", "to": "y"}).content)

        self.assertEqual(len(rows) - 4, 3)

    def test_a_student_gets_only_the_own_group(self):
        rows = read_sheet(self.export(self.anna, form="schedule").content)

        self.assertEqual(len(rows) - 4, 2)
        self.assertNotIn("В-03", texts(rows))

    def test_a_student_cannot_ask_for_another_group(self):
        rows = read_sheet(
            self.export(self.anna, form="schedule", group=self.other.pk).content
        )

        self.assertEqual(rows[4], ["За этот период событий нет."])

    def test_a_teacher_gets_the_own_events(self):
        rows = read_sheet(self.export(self.other_user, form="schedule").content)

        self.assertEqual(len(rows) - 4, 3)

        rows = read_sheet(self.export(self.teacher_user, form="schedule").content)

        self.assertEqual(rows[4], ["За этот период событий нет."])

    def test_the_file_name_has_no_cyrillic(self):
        name = self.export(group=self.group.pk)["Content-Disposition"]

        self.assertTrue(name.isascii())


class SheetViewTests(ExamBase):
    def url(self, event):
        return reverse("exam_sheet_xlsx", kwargs={"event_id": event.pk})

    def get(self, event, user=None):
        self.client.force_login(user or self.admin)

        with today_is(EXAM_DAY):
            return self.client.get(self.url(event))

    def test_guest_is_sent_to_login(self):
        self.assertEqual(self.client.get(self.url(self.event())).status_code, 302)

    def test_the_admin_downloads_the_sheet(self):
        event = self.event(room="214")
        response = self.get(event)
        rows = read_sheet(response.content)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], CONTENT_TYPE)
        self.assertIn(
            f"raspisite_sheet_2026-10-20_{event.pk}.xlsx",
            response["Content-Disposition"],
        )
        self.assertEqual(rows[0], ["Экзаменационная ведомость"])
        self.assertIn("Аудитория: 214", texts(rows))
        self.assertTrue(any("Яблокова" in str(t) for t in texts(rows)))

    def test_the_teacher_of_the_subject_downloads(self):
        self.assertEqual(self.get(self.event(), self.other_user).status_code, 200)

    def test_the_examiner_downloads(self):
        event = self.event(examiner=self.teacher)

        self.assertEqual(self.get(event, self.teacher_user).status_code, 200)

    def test_an_unrelated_teacher_and_students_are_refused(self):
        event = self.event()

        self.assertEqual(self.get(event, self.teacher_user).status_code, 403)
        self.assertEqual(self.get(event, self.anna).status_code, 403)

    def test_a_consultation_has_no_sheet(self):
        self.assertEqual(self.get(self.event(kind=EXAM_CONSULT)).status_code, 404)

    def test_a_missing_event(self):
        self.client.force_login(self.admin)

        self.assertEqual(
            self.client.get(reverse("exam_sheet_xlsx", kwargs={"event_id": 9999})).status_code,
            404,
        )

    def test_the_event_page_offers_the_file(self):
        event = self.event()
        self.client.force_login(self.admin)

        with today_is(EXAM_DAY):
            response = self.client.get(
                reverse("exam_event", kwargs={"event_id": event.pk})
            )

        self.assertContains(response, self.url(event))

    def test_a_consultation_page_does_not(self):
        event = self.event(kind=EXAM_CONSULT)
        self.client.force_login(self.admin)

        with today_is(EXAM_DAY):
            response = self.client.get(
                reverse("exam_event", kwargs={"event_id": event.pk})
            )

        self.assertNotContains(response, self.url(event))
