"""Взвешенные средние, зачётные предметы, итоговая, округление (раунд 66)."""

from datetime import date, timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from django.urls import reverse

from schedule.forms import PairForm
from schedule.limits import LAST_PAIR
from schedule.models import GRADING_CREDIT, GRADING_PERCENT, Day, Pair, Weekday
from schedule.tests import BaseTestCase

from .averages import build_averages, credit_results, format_average, score_sums
from .grading import (
    Scale,
    count_of,
    credit_state,
    final_grade,
    merge,
    round_half_up,
    sum_of,
)
from .models import (
    MARK_ABSENT,
    MARK_FAIL,
    MARK_ILL,
    MARK_PASS,
    MARK_SCORE,
    TYPE_COMPUTED,
    TYPE_CREDIT,
    TYPE_SCORE,
    GradeType,
    Mark,
)
from .test_journal_chunks import ChunkBase
from .tests import (
    AFTER,
    LESSON,
    WEEK,
    GroupBase,
    StudentDiaryBase,
    today_is,
)
from .views import (
    CREDIT_ONLY_ERROR,
    NOT_CREDIT_ERROR,
    check_grading,
    parse_mark,
)


def code(value):
    return GradeType.objects.get(code=value)


def make(pk, name, weight, code_="", behavior=TYPE_SCORE, hidden=False):
    return GradeType(
        type_id=pk, name=name, weight=weight, code=code_,
        behavior=behavior, is_hidden=hidden,
    )


def sample_types():
    return [
        make(1, "Обычная", 20, "regular"),
        make(2, "Контрольная", 10, "test"),
        make(3, "Экзамен", 50, "exam"),
        make(4, "Курсовой", 0, "coursework"),
        make(5, "Зачёт", 0, "credit", TYPE_CREDIT),
        make(6, "Итоговая", 0, "final", TYPE_COMPUTED),
    ]


class RoundingTests(SimpleTestCase):
    def test_half_goes_up(self):
        self.assertEqual(round_half_up(3.5), 4)
        self.assertEqual(round_half_up(2.5), 3)  # а не «банковское» 2
        self.assertEqual(round_half_up(0.5), 1)
        self.assertEqual(round_half_up(78.49), 78)

    def test_one_digit(self):
        self.assertEqual(round_half_up(78.25, 1), 78.3)
        self.assertEqual(round_half_up(0.05, 1), 0.1)
        self.assertEqual(round_half_up(100, 1), 100.0)
        self.assertIsInstance(round_half_up(5, 1), float)
        self.assertIsInstance(round_half_up(5.5), int)

    def test_none_stays_none(self):
        self.assertIsNone(round_half_up(None))
        self.assertIsNone(final_grade(None))

    def test_final_grade_is_a_whole_number(self):
        self.assertEqual(final_grade(64.5), 65)
        self.assertEqual(final_grade(64.49), 64)

    def test_format_average(self):
        self.assertEqual(format_average(None), "—")
        self.assertEqual(format_average(78.25), "78,3")
        self.assertEqual(format_average(78.54), "78,5")
        self.assertEqual(format_average(100), "100,0")
        self.assertEqual(format_average(0), "0,0")


class ScaleTests(SimpleTestCase):
    def setUp(self):
        self.scale = Scale(sample_types())

    def buckets(self, **by_type):
        result = {}

        for type_id, scores in by_type.items():
            for score in scores:
                self.scale.add(result, int(type_id[1:]), score)

        return result

    def test_only_weighted_score_types_take_part(self):
        self.assertEqual(self.scale.weights, {1: 20, 2: 10, 3: 50})

    def test_one_type_is_a_plain_average(self):
        value, covered = self.scale.value(self.buckets(t1=[80, 60, 70]))

        self.assertEqual(value, 70)
        self.assertEqual(covered, 20)

    def test_types_are_averaged_then_weighted(self):
        # Обычные 80 и 60 → 70, экзамен 90 → (20·70 + 50·90) / 70
        value, covered = self.scale.value(self.buckets(t1=[80, 60], t3=[90]))

        self.assertAlmostEqual(value, (20 * 70 + 50 * 90) / 70)
        self.assertEqual(covered, 70)

    def test_many_marks_of_a_type_do_not_outweigh_it(self):
        many = self.buckets(t1=[100] * 30, t3=[40])
        few = self.buckets(t1=[100], t3=[40])

        self.assertAlmostEqual(
            self.scale.average(many), self.scale.average(few)
        )

    def test_absent_types_are_renormalized(self):
        value, covered = self.scale.value(self.buckets(t1=[60], t2=[90]))

        self.assertAlmostEqual(value, (20 * 60 + 10 * 90) / 30)
        self.assertEqual(covered, 30)

    def test_zero_weight_type_is_ignored(self):
        self.assertEqual(
            self.scale.average(self.buckets(t1=[50], t4=[100])), 50
        )

    def test_only_zero_weight_marks_give_no_value(self):
        self.assertEqual(
            self.scale.value(self.buckets(t4=[100])), (None, 0)
        )

    def test_empty(self):
        self.assertEqual(self.scale.value({}), (None, 0))

    def test_mark_without_a_type_is_regular(self):
        buckets = {}
        self.scale.add(buckets, None, 80)

        self.assertEqual(buckets, {1: [80, 1]})
        self.assertEqual(self.scale.key(None), 1)
        self.assertEqual(self.scale.key(3), 3)

    def test_missing_lists_weighted_types_without_marks_by_weight(self):
        self.assertEqual(
            self.scale.missing(self.buckets(t1=[80])),
            ["Экзамен", "Контрольная"],
        )
        self.assertEqual(
            self.scale.missing(self.buckets(t1=[1], t2=[1], t3=[1])), []
        )

    def test_hidden_type_keeps_its_weight(self):
        types = sample_types()
        types[1].is_hidden = True

        self.assertEqual(Scale(types).weights[2], 10)

    def test_merge_and_counters(self):
        first = self.buckets(t1=[80, 60])
        second = self.buckets(t1=[100], t3=[50])

        merged = merge(first, second)

        self.assertEqual(merged, {1: [240, 3], 3: [50, 1]})
        self.assertEqual(count_of(merged), 4)
        self.assertEqual(sum_of(merged), 290)
        self.assertEqual(second, {1: [100, 1], 3: [50, 1]})  # источник цел


class CreditStateTests(SimpleTestCase):
    def test_last_credit_mark_wins(self):
        marks = [
            (MARK_FAIL, date(2026, 10, 19), 1),
            (MARK_PASS, date(2026, 10, 26), 1),
        ]

        self.assertEqual(credit_state(marks), MARK_PASS)
        self.assertEqual(credit_state(reversed(marks)), MARK_PASS)

    def test_fail_after_pass_is_fail(self):
        self.assertEqual(
            credit_state([
                (MARK_PASS, date(2026, 10, 19), 1),
                (MARK_FAIL, date(2026, 10, 19), 2),
            ]),
            MARK_FAIL,
        )

    def test_other_marks_and_nothing(self):
        self.assertIsNone(credit_state([]))
        self.assertIsNone(
            credit_state([
                (MARK_SCORE, date(2026, 10, 19), 1),
                (MARK_ABSENT, date(2026, 10, 20), 1),
                (MARK_ILL, date(2026, 10, 21), 1),
            ])
        )


class ParseCreditTests(SimpleTestCase):
    def test_pass_words(self):
        for word in ("з", "З", "зач", "Зачёт", "зачет", " зачтено ", "з."):
            self.assertEqual(parse_mark(word), (MARK_PASS, None), word)

    def test_fail_words(self):
        for word in ("нз", "НЗ", "незач", "Не зачёт", "не зач.", "не зачтено"):
            self.assertEqual(parse_mark(word), (MARK_FAIL, None), word)

    def test_old_values_are_unchanged(self):
        self.assertEqual(parse_mark("н"), (MARK_ABSENT, None))
        self.assertEqual(parse_mark("Б"), (MARK_ILL, None))
        self.assertEqual(parse_mark("85"), (MARK_SCORE, 85))
        self.assertIsNone(parse_mark(" "))

    def test_nonsense_is_still_refused(self):
        for word in ("зз", "нн", "зачёт1", "+", "−"):
            with self.assertRaises(ValueError, msg=word):
                parse_mark(word)

    def test_grading_rule(self):
        self.assertEqual(
            check_grading((MARK_SCORE, 80), GRADING_PERCENT), ""
        )
        self.assertEqual(
            check_grading((MARK_PASS, None), GRADING_PERCENT),
            NOT_CREDIT_ERROR,
        )
        self.assertEqual(
            check_grading((MARK_FAIL, None), GRADING_PERCENT),
            NOT_CREDIT_ERROR,
        )
        self.assertEqual(
            check_grading((MARK_SCORE, 80), GRADING_CREDIT), CREDIT_ONLY_ERROR
        )
        self.assertEqual(check_grading((MARK_PASS, None), GRADING_CREDIT), "")
        self.assertEqual(check_grading((MARK_ABSENT, None), GRADING_CREDIT), "")
        self.assertEqual(check_grading((MARK_ILL, None), GRADING_PERCENT), "")


class PairGradingFormTests(BaseTestCase):
    def data(self, **extra):
        return {
            "pair_name": "Химия", "teacher": self.teacher.pk,
            "faculty": self.faculty.pk, "course": self.course.pk, **extra,
        }

    def test_default_is_percent_when_the_field_is_missing(self):
        form = PairForm(data=self.data())

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["grading"], GRADING_PERCENT)

    def test_credit_can_be_chosen(self):
        form = PairForm(data=self.data(grading=GRADING_CREDIT))

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.instance.grading, GRADING_CREDIT)

    def test_unknown_value_is_refused(self):
        form = PairForm(data=self.data(grading="maybe"))

        self.assertFalse(form.is_valid())
        self.assertIn("grading", form.errors)

    def test_old_form_without_the_field_keeps_the_type(self):
        Pair.objects.filter(pk=self.pair.pk).update(grading=GRADING_CREDIT)
        self.pair.refresh_from_db()

        form = PairForm(
            data={"pair_name": self.pair.pair_name,
                  "teacher": self.teacher.pk,
                  "faculty": self.faculty.pk, "course": self.course.pk,
                  # пара стоит в расписании: группу из списка не убрать
                  "groups": [self.group.pk]},
            instance=self.pair,
        )

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.instance.grading, GRADING_CREDIT)

    def test_form_shows_both_choices_as_radio_buttons(self):
        html = str(PairForm()["grading"])

        self.assertIn('type="radio"', html)
        self.assertIn("Процентный", html)
        self.assertIn("Зачётный", html)

    def test_new_pairs_are_percent(self):
        self.assertEqual(self.pair.grading, GRADING_PERCENT)


class WeightedAveragesTests(GroupBase):
    """Средние по типам: функции и страница журнала."""

    def setUp(self):
        Day.objects.create(
            group=self.group, pair=self.pair, pair_number=2,
            weekday=Weekday.objects.get(pk=1),
        )
        # анна: обычная 80 и экзамен 60
        self.mark(student=self.anna, score=80, grade_type=code("regular"))
        self.mark(student=self.anna, score=60, pair_number=2,
                  grade_type=code("exam"))
        # борис: оценка без типа (старая запись)
        self.mark(student=self.boris, score=70)

    EXPECTED = (20 * 80 + 50 * 60) / 70  # 65,71…

    def sums(self, scale=None):
        return score_sums(
            [self.anna.pk, self.boris.pk, self.vera.pk], [], None,
            LESSON, LESSON, (), scale,
        )

    def test_score_sums_group_by_type_and_map_none_to_regular(self):
        scale = Scale()
        sums = self.sums(scale)

        self.assertEqual(
            sums[(self.anna.pk, "Математика")],
            {code("regular").pk: [80, 1], code("exam").pk: [60, 1]},
        )
        self.assertEqual(
            sums[(self.boris.pk, "Математика")], {code("regular").pk: [70, 1]}
        )

    def test_student_value_is_weighted(self):
        scale = Scale()
        value = scale.average(self.sums(scale)[(self.anna.pk, "Математика")])

        self.assertAlmostEqual(value, self.EXPECTED)

    def test_build_averages_uses_weights_in_cells_and_totals(self):
        from schedule.models import Profile

        scale = Scale()
        students = list(
            Profile.objects.filter(group=self.group, role="student")
            .select_related("user").order_by("user__last_name")
        )
        table = build_averages(
            [self.group], students, self.sums(scale), (), scale
        )
        by_name = {row["user"].username: row for row in table["rows"]}

        self.assertEqual(by_name["anna"]["cells"][0]["text"], "65,7")
        self.assertEqual(by_name["anna"]["overall"], "65,7")
        self.assertEqual(by_name["boris"]["overall"], "70,0")
        self.assertEqual(by_name["vera"]["overall"], "—")
        # итог группы — тоже по типам: обычные (80+70)/2=75 и экзамен 60
        self.assertEqual(
            table["total"]["overall"],
            format_average((20 * 75 + 50 * 60) / 70),
        )
        self.assertEqual(table["total"]["scores"], 3)

    def test_averages_mode_page(self):
        self.client.force_login(self.admin)

        with today_is(AFTER):
            response = self.client.get(reverse("diary_journal"), {
                "f": "1", "week": "1", "date": "2026-10-19",
                "group": self.group.pk, "avg": "1",
            })

        self.assertContains(response, "65,7")

    def test_full_table_page_uses_the_same_rule(self):
        self.client.force_login(self.admin)

        with today_is(AFTER):
            response = self.client.get(reverse("diary_journal"), {
                "f": "1", "week": "1", "date": "2026-10-19",
                "group": self.group.pk,
            })

        rows = {row["user"].username: row for row in response.context["rows"]}

        self.assertEqual(rows["anna"]["average"], "65,7")
        self.assertEqual(rows["anna"]["scores"], 2)
        self.assertEqual(rows["boris"]["average"], "70,0")
        self.assertEqual(response.context["group_stats"][0]["average"],
                         format_average((20 * 75 + 50 * 60) / 70))

    def test_coursework_does_not_change_the_average(self):
        self.mark(student=self.boris, score=0, pair_number=3,
                  grade_type=code("coursework"))

        scale = Scale()
        buckets = self.sums(scale)[(self.boris.pk, "Математика")]

        self.assertEqual(scale.average(buckets), 70)
        self.assertEqual(count_of(buckets), 2)

    def test_changed_weights_change_the_average(self):
        GradeType.objects.filter(code="exam").update(weight=10)
        GradeType.objects.filter(code="regular").update(weight=10)

        scale = Scale()
        value = scale.average(self.sums(scale)[(self.anna.pk, "Математика")])

        self.assertAlmostEqual(value, 70)


class CreditResultsTests(GroupBase):
    def setUp(self):
        Pair.objects.filter(pk=self.pair.pk).update(grading=GRADING_CREDIT)
        self.pair.refresh_from_db()

    def results(self):
        return credit_results(
            [self.anna.pk, self.boris.pk], [], None,
            LESSON, date(2026, 10, 31),
        )

    def test_last_credit_mark_is_the_result(self):
        self.mark(student=self.anna, kind=MARK_FAIL, score=None)
        self.mark(student=self.anna, kind=MARK_PASS, score=None,
                  lesson_date=date(2026, 10, 26))
        self.mark(student=self.boris, kind=MARK_FAIL, score=None)

        self.assertEqual(
            self.results(),
            {(self.anna.pk, "Математика"): MARK_PASS,
             (self.boris.pk, "Математика"): MARK_FAIL},
        )

    def test_scores_and_absences_are_not_credits(self):
        self.mark(student=self.anna, score=90)
        self.mark(student=self.boris, kind=MARK_ABSENT, score=None)

        self.assertEqual(self.results(), {})

    def test_credit_shows_in_the_averages_cell(self):
        from schedule.models import Profile

        self.mark(student=self.anna, kind=MARK_PASS, score=None)

        scale = Scale()
        students = list(
            Profile.objects.filter(group=self.group, role="student")
            .select_related("user")
        )
        table = build_averages(
            [self.group], students, {}, (), scale, self.results()
        )
        anna = next(r for r in table["rows"] if r["user"].username == "anna")
        cell = anna["cells"][0]

        self.assertEqual(
            (cell["text"], cell["credit"], cell["none"]), ("З", MARK_PASS, False)
        )
        self.assertEqual(anna["overall"], "—")

    def test_credit_page_in_averages_mode(self):
        self.mark(student=self.anna, kind=MARK_FAIL, score=None)
        self.client.force_login(self.admin)

        with today_is(AFTER):
            response = self.client.get(reverse("diary_journal"), {
                "f": "1", "week": "1", "date": "2026-10-19",
                "group": self.group.pk, "avg": "1",
            })

        self.assertContains(response, ">НЗ<")


class CreditInputTests(GroupBase):
    def column(self):
        return f"{self.pair.pk}_{LESSON.isoformat()}_1"

    def post(self, values, user=None):
        self.client.force_login(user or self.teacher_user)
        data = {self.field(student): text for student, text in values.items()}

        with today_is(AFTER):
            return self.client.post(self.url_group(query=WEEK), data)

    def make_credit(self):
        Pair.objects.filter(pk=self.pair.pk).update(grading=GRADING_CREDIT)

    def test_credit_marks_in_a_credit_subject(self):
        self.make_credit()

        response = self.post({self.anna: "з", self.boris: "нз",
                              self.vera: "н"})

        self.assertEqual(response.status_code, 302)

        marks = {m.student_id: m for m in Mark.objects.all()}

        self.assertEqual(marks[self.anna.pk].kind, MARK_PASS)
        self.assertEqual(marks[self.boris.pk].kind, MARK_FAIL)
        self.assertEqual(marks[self.vera.pk].kind, MARK_ABSENT)
        self.assertIsNone(marks[self.anna.pk].score)
        self.assertEqual(marks[self.anna.pk].grade_type, code("credit"))
        self.assertEqual(marks[self.boris.pk].grade_type, code("credit"))
        self.assertIsNone(marks[self.vera.pk].grade_type)

    def test_score_is_refused_in_a_credit_subject(self):
        self.make_credit()

        response = self.post({self.anna: "85"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, CREDIT_ONLY_ERROR)
        self.assertFalse(Mark.objects.exists())

    def test_credit_is_refused_in_a_percent_subject(self):
        response = self.post({self.anna: "з", self.boris: "85"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, NOT_CREDIT_ERROR)
        self.assertFalse(Mark.objects.exists())  # ничего не сохранено

    def test_percent_subject_works_as_before(self):
        self.post({self.anna: "85", self.boris: "н"})

        self.assertEqual(Mark.objects.count(), 2)

    def test_pass_can_be_changed_to_fail_and_cleared(self):
        self.make_credit()
        self.post({self.anna: "з"})
        self.post({self.anna: "нз"})

        self.assertEqual(Mark.objects.get().kind, MARK_FAIL)

        self.post({self.anna: ""})

        self.assertFalse(Mark.objects.exists())

    def test_absent_clears_the_credit_type(self):
        self.make_credit()
        self.post({self.anna: "з"})
        self.post({self.anna: "н"})

        mark = Mark.objects.get()

        self.assertEqual(mark.kind, MARK_ABSENT)
        self.assertIsNone(mark.grade_type)

    def test_header_has_no_type_selector_for_a_credit_column(self):
        self.make_credit()

        response = self.open_group(self.teacher_user, today=AFTER)
        column = response.context["days"][0]["lessons"][0]

        self.assertTrue(column["credit"])
        self.assertEqual(column["type"], code("credit"))
        self.assertEqual(column["type_options"], [])
        self.assertNotContains(response, f'name="t_{self.column()}"')
        self.assertContains(response, "diary-type-credit")

    def test_percent_column_keeps_the_selector(self):
        response = self.open_group(self.teacher_user, today=AFTER)

        self.assertContains(response, f'name="t_{self.column()}"')
        self.assertNotContains(response, "diary-type-credit")

    def test_forged_type_for_a_credit_column_is_ignored(self):
        self.make_credit()
        self.client.force_login(self.teacher_user)

        with today_is(AFTER):
            self.client.post(self.url_group(query=WEEK), {
                self.field(self.anna): "з",
                f"t_{self.column()}": str(code("exam").pk),
                f"ot_{self.column()}": str(code("credit").pk),
            })

        self.assertEqual(Mark.objects.get().grade_type, code("credit"))

    def test_input_hint_mentions_credit(self):
        response = self.open_group(self.teacher_user, today=AFTER)

        self.assertContains(response, "«З» или «НЗ»")

    def test_credit_cell_has_its_own_style_class(self):
        self.make_credit()
        self.post({self.anna: "з"})

        response = self.open_group(self.teacher_user, today=AFTER)

        self.assertContains(response, "mark-pass")


class StudentWeightedSummaryTests(StudentDiaryBase):
    def page(self, user, query=WEEK):
        self.client.force_login(user)

        with today_is(AFTER):
            return self.client.get(reverse("diary_home") + query)

    def test_summary_is_weighted_and_has_a_final(self):
        Day.objects.create(
            group=self.group, pair=self.pair, pair_number=2,
            weekday=Weekday.objects.get(pk=1),
        )
        self.mark(student=self.anna, score=80, grade_type=code("regular"))
        self.mark(student=self.anna, score=60, pair_number=2,
                  grade_type=code("exam"))

        summary = self.page(self.anna).context["summary"]

        self.assertEqual(summary["average"], 65.7)
        self.assertEqual(summary["final"], 66)
        self.assertEqual(
            summary["missing"],
            ["Контрольная", "Лабораторная / практическая", "Самостоятельная"],
        )
        self.assertEqual(summary["scores"], 2)

    def test_plain_marks_give_the_plain_average(self):
        self.mark(student=self.anna, score=85)

        summary = self.page(self.anna).context["summary"]

        self.assertEqual(summary["average"], 85.0)
        self.assertEqual(summary["final"], 85)

    def test_final_is_rounded_half_up(self):
        Day.objects.create(
            group=self.group, pair=self.pair, pair_number=2,
            weekday=Weekday.objects.get(pk=1),
        )
        self.mark(student=self.anna, score=85)
        self.mark(student=self.anna, score=86, pair_number=2)

        summary = self.page(self.anna).context["summary"]

        self.assertEqual(summary["average"], 85.5)
        self.assertEqual(summary["final"], 86)

    def test_no_scores_means_dashes_and_nothing_missing(self):
        self.mark(student=self.anna, kind=MARK_ABSENT, score=None)

        summary = self.page(self.anna).context["summary"]

        self.assertIsNone(summary["average"])
        self.assertIsNone(summary["final"])
        self.assertEqual(summary["missing"], [])

    def test_page_shows_the_final_and_the_missing_types(self):
        self.mark(student=self.anna, score=80, grade_type=code("exam"))

        response = self.page(self.anna)

        self.assertContains(response, "Итог по формуле")
        self.assertContains(response, "Нет оценок по типам:")
        self.assertContains(response, "student-incomplete")

    def test_complete_formula_has_no_star(self):
        for number in range(2, LAST_PAIR + 1):
            Day.objects.create(
                group=self.group, pair=self.pair, pair_number=number,
                weekday=Weekday.objects.get(pk=1),
            )

        # Пар в день четыре, а типов оценок пять: пятая — на следующий день
        Day.objects.create(
            group=self.group, pair=self.pair, pair_number=1,
            weekday=Weekday.objects.get(pk=2),
        )

        for index, type_code in enumerate(
            ("regular", "test", "lab", "selfwork", "exam")
        ):
            self.mark(
                student=self.anna, score=80,
                pair_number=index % LAST_PAIR + 1,
                lesson_date=LESSON + timedelta(days=index // LAST_PAIR),
                grade_type=code(type_code),
            )

        summary = self.page(self.anna).context["summary"]

        self.assertEqual(summary["missing"], [])
        self.assertEqual(summary["final"], 80)

    def test_credit_marks_show_with_titles_and_classes(self):
        self.mark(student=self.anna, kind=MARK_PASS, score=None,
                  grade_type=code("credit"))

        response = self.page(self.anna)

        self.assertContains(response, "mark-pass")
        self.assertContains(response, ">З</span>")
        self.assertContains(response, 'title="Зачтено')

    def test_credit_does_not_count_as_a_score(self):
        self.mark(student=self.anna, kind=MARK_PASS, score=None)

        summary = self.page(self.anna).context["summary"]

        self.assertEqual(summary["scores"], 0)
        self.assertIsNone(summary["average"])


class FoldedTotalsTests(ChunkBase):
    """Итог свёрнутых групп складывается из корзин по типам."""

    def setUp(self):
        super().setUp()
        self.mark(student=self.anna, score=80, grade_type=code("regular"))
        self.mark(student=self.boris, score=60, grade_type=code("exam"))

    def stats(self):
        return self.rows(self.group).json()["stats"]

    def test_totals_carry_buckets_and_weights(self):
        stats = self.stats()
        regular, exam = str(code("regular").pk), str(code("exam").pk)

        self.assertEqual(stats["buckets"], {regular: [80, 1], exam: [60, 1]})
        self.assertEqual(stats["weights"][regular], 20)
        self.assertEqual(stats["weights"][exam], 50)

    def test_group_average_is_weighted(self):
        self.assertEqual(
            self.stats()["average"],
            format_average((20 * 80 + 50 * 60) / 70),
        )
        self.assertEqual(self.stats()["sum"], 140)
        self.assertEqual(self.stats()["scores"], 2)

    def test_script_adds_buckets_the_same_way(self):
        from .test_journal_chunks import STATIC

        text = (STATIC / "journal_rows.js").read_text(encoding="utf-8")

        self.assertIn("weightedAverage(", text)
        self.assertIn("stats.buckets", text)
        self.assertIn("stats.weights", text)
        self.assertNotIn("stats.sum", text)


class CsvCreditTests(BaseTestCase):
    DAY = date(2026, 10, 19)

    def setUp(self):
        self.client.force_login(self.admin)

    def upload(self, mark):
        content = (
            "Студент (логин);ФИО;Дата;Номер пары;Предмет;Преподаватель;"
            "Оценка;Поставил\r\n"
            f"student;;19.10.2026;1;Математика;Иванов И. И.;{mark};\r\n"
        )

        response = self.client.post(reverse("workshop"), {
            "action": "import_csv", "kind": "diary", "mode": "overlay",
            "file": SimpleUploadedFile(
                "marks.csv", content.encode("utf-8-sig"),
                content_type="text/csv",
            ),
        })

        return response.context["import_report"]

    def test_credit_in_a_credit_subject(self):
        Pair.objects.filter(pk=self.pair.pk).update(grading=GRADING_CREDIT)

        report = self.upload("З")

        self.assertEqual(report["errors"], [])

        mark = Mark.objects.get()

        self.assertEqual(mark.kind, MARK_PASS)
        self.assertEqual(mark.grade_type, code("credit"))

    def test_score_in_a_credit_subject_is_a_row_error(self):
        Pair.objects.filter(pk=self.pair.pk).update(grading=GRADING_CREDIT)

        report = self.upload("85")

        self.assertEqual(len(report["errors"]), 1)
        self.assertIn("зачётный", str(report["errors"][0]))
        self.assertFalse(Mark.objects.exists())

    def test_credit_in_a_percent_subject_is_a_row_error(self):
        report = self.upload("НЗ")

        self.assertEqual(len(report["errors"]), 1)
        self.assertFalse(Mark.objects.exists())

    def test_export_round_trips_credit_marks(self):
        Pair.objects.filter(pk=self.pair.pk).update(grading=GRADING_CREDIT)
        Mark.objects.create(
            student=self.user, pair=self.pair, lesson_date=self.DAY,
            pair_number=1, kind=MARK_FAIL, grade_type=code("credit"),
        )

        lines = self.client.get(
            reverse("workshop_export"), {"kind": "diary"}
        ).content.decode("utf-8-sig").splitlines()

        self.assertTrue(lines[1].split(";")[6] == "НЗ")

        Mark.objects.all().delete()
        self.upload("НЗ")

        self.assertEqual(Mark.objects.get().kind, MARK_FAIL)


class MigrationShapeTests(SimpleTestCase):
    """Миграции согласованы с моделями (проверка без базы)."""

    def test_kind_choices_match_the_migration(self):
        from pathlib import Path

        text = (
            Path(__file__).parent / "migrations" / "0003_mark_credit_kinds.py"
        ).read_text(encoding="utf-8")

        for kind, label in Mark._meta.get_field("kind").choices:
            self.assertIn(f'("{kind}", "{label}")', text)

        self.assertIn(
            f"max_length={Mark._meta.get_field('kind').max_length}", text
        )

    def test_every_kind_fits_into_the_column(self):
        limit = Mark._meta.get_field("kind").max_length

        for kind, _label in Mark._meta.get_field("kind").choices:
            self.assertLessEqual(len(kind), limit, kind)

    def test_pair_migration_matches_the_model(self):
        from pathlib import Path

        import schedule

        text = (
            Path(schedule.__file__).parent / "migrations"
            / "0007_pair_grading.py"
        ).read_text(encoding="utf-8")
        field = Pair._meta.get_field("grading")

        self.assertIn(f'default="{field.default}"', text)
        self.assertIn(f"max_length={field.max_length}", text)
        self.assertIn(field.verbose_name, text)

        for value, label in field.choices:
            self.assertIn(f'("{value}", "{label}")', text)
