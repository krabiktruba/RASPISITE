"""Учебный план в часах и калькулятор часов (раунд 70)."""

from datetime import date, timedelta
from fractions import Fraction

from django.db import IntegrityError, transaction
from django.test import SimpleTestCase
from django.urls import reverse

from schedule.actionlog import acting_as
from schedule.context import zone_of
from schedule.models import (
    PERIOD_HIDES,
    PERIOD_SESSION,
    ActionLog,
    Calendar,
    Day,
    Period,
    Semester,
    Weekday,
)

from .hours_calc import (
    HOURS_PER_PAIR,
    balance_text,
    calculator,
    clean_hours_form,
    group_subjects,
    need_text,
    needed_per_week,
    norm_pairs,
    number_text,
    parse_amount,
    planned_pairs,
    reach_date,
    reach_text,
    save_hours,
    standing_per_week,
    status_of,
    working_days,
)
from .models import SubjectHours
from .tests import LessonBase, make_pair, today_is

# Двенадцать полных недель: с понедельника 7 сентября по пятницу 27 ноября
START = date(2026, 9, 7)
END = date(2026, 11, 27)
TODAY = date(2026, 10, 1)


# ---------------------------------------------------------------------------
# Чистые функции (без базы)
# ---------------------------------------------------------------------------

class NumberTests(SimpleTestCase):
    def test_decimal_comma(self):
        self.assertEqual(number_text(Fraction(13, 3)), "4,3")

    def test_whole_numbers_have_no_fraction(self):
        self.assertEqual(number_text(Fraction(5)), "5")
        self.assertEqual(number_text(Fraction(0)), "0")

    def test_halves(self):
        self.assertEqual(number_text(Fraction(1, 2)), "0,5")
        self.assertEqual(number_text(Fraction(121, 2)), "60,5")

    def test_rounds_half_up_not_to_even(self):
        self.assertEqual(number_text(Fraction(1, 20)), "0,1")
        self.assertEqual(number_text(Fraction(5, 20)), "0,3")

    def test_none_is_a_dash(self):
        self.assertEqual(number_text(None), "—")

    def test_plain_numbers_work_too(self):
        self.assertEqual(number_text(2.5), "2,5")


class ParseAmountTests(SimpleTestCase):
    def test_comma_and_dot(self):
        self.assertEqual(parse_amount("4,5"), Fraction(9, 2))
        self.assertEqual(parse_amount("4.5"), Fraction(9, 2))

    def test_blank_means_not_given(self):
        self.assertIsNone(parse_amount(""))
        self.assertIsNone(parse_amount("   "))
        self.assertIsNone(parse_amount(None))

    def test_zero_is_a_value(self):
        self.assertEqual(parse_amount("0"), Fraction(0))

    def test_rejects_text_negative_and_huge(self):
        for text in ("abc", "-1", "999", "nan", "Infinity", "1e400"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_amount(text)


class NormTests(SimpleTestCase):
    def test_a_pair_is_two_academic_hours(self):
        self.assertEqual(HOURS_PER_PAIR, 2)
        self.assertEqual(norm_pairs(120), Fraction(60))
        self.assertEqual(norm_pairs(121), Fraction(121, 2))

    def test_needed_per_week(self):
        self.assertEqual(needed_per_week(120, Fraction(12)), Fraction(5))

    def test_no_norm_or_no_weeks_gives_nothing(self):
        self.assertIsNone(needed_per_week(0, Fraction(12)))
        self.assertIsNone(needed_per_week(120, Fraction(0)))

    def test_need_text_shows_both_numbers(self):
        self.assertEqual(need_text(Fraction(13, 3)), "4,3 → ставить 5")

    def test_need_text_of_a_whole_number(self):
        self.assertEqual(need_text(Fraction(5)), "5")

    def test_need_text_without_value(self):
        self.assertEqual(need_text(None), "—")


class StatusTests(SimpleTestCase):
    def test_no_norm(self):
        self.assertEqual(status_of(0, 40), "none")

    def test_short(self):
        self.assertEqual(status_of(120, 118), "low")

    def test_exact(self):
        self.assertEqual(status_of(120, 120), "ok")

    def test_odd_norm_is_enough_with_whole_pairs(self):
        self.assertEqual(status_of(121, 122), "ok")

    def test_one_extra_pair_is_an_excess(self):
        self.assertEqual(status_of(120, 122), "excess")
        self.assertEqual(status_of(120, 124), "excess")

    def test_balance_words(self):
        self.assertEqual(balance_text(120, 110), "не хватает 10 ч")
        self.assertEqual(balance_text(100, 120), "лишних 20 ч")
        self.assertEqual(balance_text(120, 120), "сходится")
        self.assertEqual(balance_text(0, 120), "")


class ReachDateTests(SimpleTestCase):
    def days(self, count):
        return [START + timedelta(days=n) for n in range(count)]

    def test_five_a_week_is_one_a_day(self):
        found, lacking = reach_date(self.days(10), Fraction(5), 6)

        self.assertEqual(found, self.days(10)[2])
        self.assertEqual(lacking, 0)

    def test_not_reached(self):
        found, lacking = reach_date(self.days(10), Fraction(1), 6)

        self.assertIsNone(found)
        self.assertEqual(lacking, 1)

    def test_no_pairs_at_all(self):
        self.assertEqual(reach_date(self.days(10), Fraction(0), 6), (None, 3))

    def test_no_norm(self):
        self.assertEqual(reach_date(self.days(10), Fraction(5), 0), (None, 0))

    def test_an_odd_norm_needs_a_whole_extra_pair(self):
        found, _ = reach_date(self.days(70), Fraction(5), 121)

        self.assertEqual(found, self.days(70)[60])

    def test_texts(self):
        self.assertEqual(reach_text(date(2026, 11, 27), 0, Fraction(5)), "27.11.2026")
        self.assertEqual(reach_text(None, 0, Fraction(0)), "пар нет")
        self.assertEqual(
            reach_text(None, 12, Fraction(4)), "не набрать: не хватает 12 пар"
        )


class FormZoneTests(SimpleTestCase):
    def test_the_page_belongs_to_the_admin_zone(self):
        self.assertEqual(zone_of("constructor_schedule"), ("admin", "Управление"))


# ---------------------------------------------------------------------------
# С базой
# ---------------------------------------------------------------------------

class HoursBase(LessonBase):
    """Группа с двумя предметами и семестром ровно в двенадцать недель."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.semester = Semester.objects.create(
            semester_number=1, start_date=START, end_date=END
        )
        cls.pm = make_pair(cls.group, cls.teacher, "ПМ4")

        for weekday in range(1, 6):
            Day.objects.create(
                group=cls.group, pair=cls.pm, pair_number=2,
                weekday=Weekday.objects.get(pk=weekday),
            )

    def norm(self, total, pair=None, **kinds):
        return SubjectHours.objects.create(
            pair=pair or self.pm, group=self.group, semester=self.semester,
            total=total, **kinds,
        )

    def row(self, result, pair=None):
        pair = pair or self.pm

        return next(item for item in result["rows"] if item["pair"] == pair)

    def calc(self, **kwargs):
        return calculator(self.group, self.semester, TODAY, **kwargs)

    def hide(self, first, last, effect=PERIOD_HIDES, **fields):
        return Period.objects.create(
            name="Практика", start_date=first, end_date=last,
            effect=effect, **fields,
        )


class ModelTests(HoursBase):
    def test_defaults_are_zero(self):
        item = self.norm(120)

        self.assertEqual(
            (item.theory, item.practice, item.lab, item.consult, item.course),
            (0, 0, 0, 0, 0),
        )

    def test_one_row_per_subject_group_semester(self):
        self.norm(120)

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.norm(100)

    def test_deleting_the_semester_removes_its_hours(self):
        self.norm(120)
        self.semester.delete()

        self.assertFalse(SubjectHours.objects.exists())

    def test_changes_are_logged(self):
        with acting_as(self.admin):
            self.norm(120)

        entry = ActionLog.objects.get()

        self.assertEqual(entry.action, "create")
        self.assertIn("ПМ4", entry.summary)
        self.assertIn("1 семестр", entry.summary)


class FormTests(HoursBase):
    def post(self, **values):
        pairs = group_subjects(self.group)

        return clean_hours_form(
            {f"{key}_{self.pm.pk}": value for key, value in values.items()},
            pairs,
        )

    def test_subjects_are_sorted_by_name(self):
        names = [pair.pair_name for pair in group_subjects(self.group)]

        self.assertEqual(names, ["Математика", "ПМ4"])

    def test_valid_row(self):
        values, errors = self.post(total="120", theory="40", practice="80")

        self.assertEqual(errors, {})
        self.assertEqual(values[self.pm.pk]["practice"], 80)

    def test_empty_fields_are_zero(self):
        values, errors = self.post(total="", theory="")

        self.assertEqual(errors, {})
        self.assertEqual(values[self.pm.pk]["total"], 0)

    def test_kinds_may_not_exceed_the_total(self):
        _values, errors = self.post(total="100", theory="60", practice="50")

        self.assertIn("110", errors[self.pm.pk][0])

    def test_kinds_without_a_total_are_refused(self):
        _values, errors = self.post(total="", theory="10")

        self.assertIn(self.pm.pk, errors)

    def test_text_is_refused(self):
        _values, errors = self.post(total="сто")

        self.assertIn("целое число", errors[self.pm.pk][0])

    def test_negative_is_refused(self):
        _values, errors = self.post(total="-5")

        self.assertIn(self.pm.pk, errors)

    def test_too_many_hours_are_refused(self):
        _values, errors = self.post(total="99999")

        self.assertIn("не больше", errors[self.pm.pk][0])

    def test_other_subjects_stay_clean(self):
        _values, errors = self.post(total="сто")

        self.assertNotIn(self.pair.pk, errors)


class SaveTests(HoursBase):
    def values(self, **row):
        base = {
            "total": 0, "theory": 0, "practice": 0,
            "lab": 0, "consult": 0, "course": 0,
        }
        base.update(row)

        return {self.pm.pk: base}

    def test_creates(self):
        changed = save_hours(
            self.group, self.semester, self.values(total=120, practice=80)
        )

        self.assertEqual(changed, 1)
        self.assertEqual(SubjectHours.objects.get().practice, 80)

    def test_updates(self):
        self.norm(100)
        changed = save_hours(self.group, self.semester, self.values(total=120))

        self.assertEqual(changed, 1)
        self.assertEqual(SubjectHours.objects.get().total, 120)

    def test_the_same_values_change_nothing(self):
        self.norm(120)

        self.assertEqual(
            save_hours(self.group, self.semester, self.values(total=120)), 0
        )

    def test_a_row_of_zeros_is_removed(self):
        self.norm(120)

        self.assertEqual(
            save_hours(self.group, self.semester, self.values()), 1
        )
        self.assertFalse(SubjectHours.objects.exists())

    def test_nothing_is_created_for_zeros(self):
        save_hours(self.group, self.semester, self.values())

        self.assertFalse(SubjectHours.objects.exists())

    def test_other_semesters_are_untouched(self):
        other = Semester.objects.create(
            semester_number=2, start_date=date(2027, 2, 1),
            end_date=date(2027, 5, 31),
        )
        SubjectHours.objects.create(
            pair=self.pm, group=self.group, semester=other, total=60
        )
        save_hours(self.group, self.semester, self.values(total=120))

        self.assertEqual(SubjectHours.objects.count(), 2)


class WorkingDaysTests(HoursBase):
    def test_twelve_weeks_are_sixty_days(self):
        days = working_days(self.group, START, END)

        self.assertEqual(len(days), 60)
        self.assertTrue(all(day.isoweekday() <= 5 for day in days))

    def test_a_holiday_is_taken_off(self):
        Calendar.objects.create(
            date=date(2026, 10, 14), weekday=3, is_holiday=True
        )

        self.assertEqual(len(working_days(self.group, START, END)), 59)

    def test_a_hiding_period_is_taken_off(self):
        self.hide(date(2026, 10, 5), date(2026, 10, 11))

        self.assertEqual(len(working_days(self.group, START, END)), 55)

    def test_a_session_does_not_hide_lessons(self):
        self.hide(date(2026, 10, 5), date(2026, 10, 11), effect=PERIOD_SESSION)

        self.assertEqual(len(working_days(self.group, START, END)), 60)

    def test_a_period_of_another_group_is_ignored(self):
        period = self.hide(
            date(2026, 10, 5), date(2026, 10, 11), for_all_groups=False
        )
        period.groups.add(self.stranger.profile.group)

        self.assertEqual(len(working_days(self.group, START, END)), 60)

    def test_a_period_of_this_group_counts(self):
        period = self.hide(
            date(2026, 10, 5), date(2026, 10, 11), for_all_groups=False
        )
        period.groups.add(self.group)

        self.assertEqual(len(working_days(self.group, START, END)), 55)

    def test_an_empty_range(self):
        self.assertEqual(working_days(self.group, END, START), [])


class PlannedTests(HoursBase):
    def test_counts_every_lesson_of_the_semester(self):
        counts = planned_pairs(self.group, self.semester)

        self.assertEqual(counts[self.pm.pk], 60)
        self.assertEqual(counts[self.pair.pk], 12)

    def test_a_cancelled_lesson_is_not_counted(self):
        self.change("CANCEL", day=date(2026, 10, 14), pair=self.pm, number=2)

        self.assertEqual(
            planned_pairs(self.group, self.semester)[self.pm.pk], 59
        )

    def test_a_holiday_is_not_counted(self):
        Calendar.objects.create(
            date=date(2026, 10, 14), weekday=3, is_holiday=True
        )

        self.assertEqual(
            planned_pairs(self.group, self.semester)[self.pm.pk], 59
        )

    def test_a_hiding_period_is_not_counted(self):
        self.hide(date(2026, 10, 5), date(2026, 10, 11))

        self.assertEqual(
            planned_pairs(self.group, self.semester)[self.pm.pk], 55
        )

    def test_a_version_that_ends_earlier_gives_fewer_lessons(self):
        Day.objects.filter(pair=self.pm).update(valid_to=date(2026, 10, 2))

        self.assertEqual(
            planned_pairs(self.group, self.semester)[self.pm.pk], 20
        )

    def test_a_subject_not_in_the_schedule_is_zero(self):
        lonely = make_pair(self.group, self.teacher, "Физика")

        self.assertEqual(planned_pairs(self.group, self.semester)[lonely.pk], 0)


class StandingTests(HoursBase):
    def test_a_cell_for_every_week_is_one_pair(self):
        standing = standing_per_week(self.group, TODAY)

        self.assertEqual(standing[self.pm.pk], 5)
        self.assertEqual(standing[self.pair.pk], 1)

    def test_upper_and_lower_halves_make_one_pair(self):
        physics = make_pair(self.group, self.teacher, "Физика")

        for week in (1, 2):
            Day.objects.create(
                group=self.group, pair=physics, pair_number=3,
                weekday=Weekday.objects.get(pk=2), week=week,
            )

        self.assertEqual(
            standing_per_week(self.group, TODAY)[physics.pk], Fraction(1)
        )

    def test_a_single_half_is_half_a_pair(self):
        physics = make_pair(self.group, self.teacher, "Физика")
        Day.objects.create(
            group=self.group, pair=physics, pair_number=3,
            weekday=Weekday.objects.get(pk=2), week=1,
        )

        self.assertEqual(
            standing_per_week(self.group, TODAY)[physics.pk], Fraction(1, 2)
        )

    def test_only_the_current_version_counts(self):
        Day.objects.filter(group=self.group).update(
            valid_to=date(2026, 9, 20)
        )
        Day.objects.create(
            group=self.group, pair=self.pm, pair_number=1,
            weekday=Weekday.objects.get(pk=3),
            valid_from=date(2026, 9, 21),
        )

        self.assertEqual(
            standing_per_week(self.group, TODAY)[self.pm.pk], 1
        )


class CalculatorTests(HoursBase):
    def test_the_case_from_the_brief(self):
        """ПМ4: 120 часов, 12 недель, 5 раз в неделю — как раз 5 пар в неделю."""
        self.norm(120)
        result = self.calc()
        row = self.row(result)

        self.assertEqual(result["weeks"], 12)
        self.assertEqual(row["need"], 5)
        self.assertEqual(row["need_text"], "5")
        self.assertEqual(row["standing"], 5)
        self.assertEqual(row["plan_pairs"], 60)
        self.assertEqual(row["plan_hours"], 120)
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["balance"], "сходится")
        self.assertEqual(row["reach_text"], "27.11.2026")

    def test_a_shorter_period_needs_more_pairs(self):
        self.norm(120)
        result = self.calc(until=date(2026, 11, 19))
        row = self.row(result)

        self.assertEqual(result["days"], 54)
        self.assertEqual(row["need_text"], "5,6 → ставить 6")
        self.assertEqual(row["need_ceil"], 6)

    def test_the_date_is_kept_inside_the_semester(self):
        self.norm(120)

        self.assertEqual(
            self.calc(until=date(2030, 1, 1))["until"], END
        )
        self.assertEqual(
            self.calc(until=date(2000, 1, 1))["until"], START
        )

    def test_a_missing_date_means_the_end_of_the_semester(self):
        self.assertEqual(self.calc()["until"], END)

    def test_too_little(self):
        self.norm(130)
        row = self.row(self.calc())

        self.assertEqual(row["status"], "low")
        self.assertEqual(row["balance"], "не хватает 10 ч")

    def test_too_much(self):
        self.norm(100)
        row = self.row(self.calc())

        self.assertEqual(row["status"], "excess")
        self.assertEqual(row["balance"], "лишних 20 ч")

    def test_your_own_pairs_per_week_replace_the_template(self):
        self.norm(120)
        row = self.row(self.calc(weekly={self.pm.pk: Fraction(4)}))

        self.assertEqual(row["reach_text"], "не набрать: не хватает 12 пар")
        self.assertFalse(row["reach_ok"])
        self.assertEqual(row["weekly_value"], "4")

    def test_more_pairs_get_there_sooner(self):
        self.norm(60)
        row = self.row(self.calc(weekly={self.pm.pk: Fraction(5)}))

        self.assertEqual(row["reach_text"], "16.10.2026")

    def test_a_hiding_period_shrinks_weeks_and_plan(self):
        self.norm(120)
        self.hide(date(2026, 10, 5), date(2026, 10, 11))
        result = self.calc()
        row = self.row(result)

        self.assertEqual(result["weeks"], 11)
        self.assertEqual(row["need_text"], "5,5 → ставить 6")
        self.assertEqual(row["plan_hours"], 110)
        self.assertEqual(row["status"], "low")

    def test_a_cancelled_pair_makes_the_plan_short(self):
        self.norm(120)
        self.change("CANCEL", day=date(2026, 10, 14), pair=self.pm, number=2)
        row = self.row(self.calc())

        self.assertEqual(row["plan_hours"], 118)
        self.assertEqual(row["status"], "low")

    def test_a_subject_without_a_norm(self):
        self.norm(120)
        row = self.row(self.calc(), self.pair)

        self.assertEqual(row["status"], "none")
        self.assertEqual(row["need_text"], "—")
        self.assertEqual(row["reach_text"], "—")
        self.assertEqual(row["norm_pairs"], "—")

    def test_nothing_entered_yet(self):
        self.assertFalse(self.calc()["has_norms"])

    def test_the_norm_is_shown_in_pairs(self):
        self.norm(121)

        self.assertEqual(self.row(self.calc())["norm_pairs"], "60,5")

    def test_kinds_and_unassigned_hours(self):
        self.norm(120, theory=20, practice=60)
        row = self.row(self.calc())

        self.assertEqual(
            [(name, number) for name, _label, number in row["kinds"]],
            [
                ("theory", 20), ("practice", 60), ("lab", 0),
                ("consult", 0), ("course", 0),
            ],
        )
        self.assertEqual(row["unassigned"], 40)

    def test_hours_of_other_groups_are_not_mixed_in(self):
        other = self.stranger.profile.group
        theirs = make_pair(other, self.teacher, "ПМ4")
        SubjectHours.objects.create(
            pair=theirs, group=other, semester=self.semester, total=999
        )
        self.norm(120)

        self.assertEqual(self.row(self.calc())["total"], 120)


# ---------------------------------------------------------------------------
# Страница
# ---------------------------------------------------------------------------

class PageTests(HoursBase):
    url = "constructor_schedule"

    def open(self, user=None, query="", today=TODAY):
        self.client.force_login(user or self.admin)

        with today_is(today):
            return self.client.get(reverse(self.url) + query)

    def pick(self):
        return f"?group={self.group.pk}&semester={self.semester.pk}"

    def test_teacher_is_refused(self):
        self.assertEqual(self.open(self.teacher_user).status_code, 403)

    def test_student_is_refused(self):
        self.assertEqual(self.open(self.anna).status_code, 403)

    def test_guest_is_sent_to_login(self):
        response = self.client.get(reverse(self.url))

        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_without_a_group_it_asks_to_pick_one(self):
        response = self.open()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Выбери группу")

    def test_without_semesters_it_says_so(self):
        Semester.objects.all().delete()
        response = self.open(query=f"?group={self.group.pk}")

        self.assertContains(response, "Семестров пока нет")

    def test_a_junk_group_is_ignored(self):
        response = self.open(query="?group=junk&semester=junk")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Выбери группу")

    def test_unknown_group_is_ignored(self):
        response = self.open(query="?group=99999")

        self.assertContains(response, "Выбери группу")

    def test_the_group_page_lists_subjects(self):
        response = self.open(query=self.pick())

        self.assertContains(response, "ПМ4")
        self.assertContains(response, "Математика")
        self.assertContains(response, "Калькулятор часов")

    def test_the_semester_defaults_to_the_current_one(self):
        response = self.open(query=f"?group={self.group.pk}")

        self.assertEqual(response.context["semester"], self.semester)

    def test_the_tab_is_shown_on_both_sections(self):
        link = reverse(self.url)

        self.assertContains(self.open(), f'href="{link}"')
        self.client.force_login(self.admin)

        self.assertContains(
            self.client.get(reverse("constructor_grades")), f'href="{link}"'
        )

    def test_saving_hours(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse(self.url), {
            "group": self.group.pk, "semester": self.semester.pk,
            f"total_{self.pm.pk}": "120", f"theory_{self.pm.pk}": "40",
            f"practice_{self.pm.pk}": "80",
        })

        self.assertEqual(response.status_code, 302)
        self.assertIn(f"group={self.group.pk}", response.url)

        item = SubjectHours.objects.get()

        self.assertEqual((item.total, item.theory, item.practice), (120, 40, 80))

    def test_saved_hours_come_back_in_the_form(self):
        self.norm(120, practice=80)
        response = self.open(query=self.pick())

        self.assertContains(response, f'name="practice_{self.pm.pk}"')
        self.assertContains(response, 'value="80"')
        self.assertContains(response, "Хватает")

    def test_a_bad_form_saves_nothing_and_keeps_input(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse(self.url), {
            "group": self.group.pk, "semester": self.semester.pk,
            f"total_{self.pm.pk}": "100", f"theory_{self.pm.pk}": "70",
            f"practice_{self.pm.pk}": "60",
        })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(SubjectHours.objects.exists())
        self.assertContains(response, "больше, чем «всего»")
        self.assertContains(response, 'value="70"')

    def test_a_bad_row_blocks_the_good_ones(self):
        self.client.force_login(self.admin)
        self.client.post(reverse(self.url), {
            "group": self.group.pk, "semester": self.semester.pk,
            f"total_{self.pm.pk}": "120", f"total_{self.pair.pk}": "много",
        })

        self.assertFalse(SubjectHours.objects.exists())

    def test_posting_for_an_unknown_group_changes_nothing(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse(self.url), {
            "group": 99999, "semester": self.semester.pk,
            f"total_{self.pm.pk}": "120",
        })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(SubjectHours.objects.exists())

    def test_teacher_cannot_post(self):
        self.client.force_login(self.teacher_user)
        response = self.client.post(reverse(self.url), {
            "group": self.group.pk, "semester": self.semester.pk,
            f"total_{self.pm.pk}": "120",
        })

        self.assertEqual(response.status_code, 403)
        self.assertFalse(SubjectHours.objects.exists())

    def test_calculator_with_a_date(self):
        self.norm(120)
        response = self.open(query=self.pick() + "&until=2026-11-19")

        self.assertContains(response, "5,6 → ставить 6")
        self.assertContains(response, "54 учебных дней")

    def test_calculator_with_your_own_pairs(self):
        self.norm(120)
        response = self.open(query=self.pick() + f"&w{self.pm.pk}=4,5")

        self.assertContains(response, "не набрать")
        self.assertContains(response, 'value="4,5"')

    def test_a_bad_number_of_pairs_is_explained(self):
        self.norm(120)
        response = self.open(query=self.pick() + f"&w{self.pm.pk}=abc")

        self.assertContains(response, "Нужно число")

    def test_a_bad_date_is_ignored(self):
        self.norm(120)
        response = self.open(query=self.pick() + "&until=junk")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "60 учебных дней")

    def test_status_is_shown(self):
        self.norm(130)

        self.assertContains(self.open(query=self.pick()), "Мало")

    def test_the_template_is_shown_read_only(self):
        response = self.open(query=self.pick())

        self.assertContains(response, "Шаблон расписания")
        self.assertContains(response, "Править шаблон")
        self.assertContains(
            response, reverse("group_edit", kwargs={"group_id": self.group.pk})
        )

    def test_a_group_without_a_schedule(self):
        Day.objects.filter(group=self.group).delete()
        response = self.open(query=self.pick())

        self.assertContains(response, "В расписании группы пока нет пар")

    def test_the_group_page_links_here_for_the_admin_only(self):
        link = f"{reverse(self.url)}?group={self.group.pk}"
        page = reverse("group_schedule", kwargs={"group_id": self.group.pk})

        self.client.force_login(self.admin)
        self.assertContains(self.client.get(page), link)

        self.client.force_login(self.teacher_user)
        self.assertNotContains(self.client.get(page), link)
