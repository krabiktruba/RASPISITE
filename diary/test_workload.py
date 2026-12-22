"""Нагрузка преподавателей и правила нагрузки (раунд 71)."""

from datetime import date

from django.contrib.messages import get_messages
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from schedule.actionlog import acting_as
from schedule.context import zone_of
from schedule.models import (
    PERIOD_HIDES,
    PERIOD_SESSION,
    ActionLog,
    Calendar,
    Day,
    Group,
    Period,
    Semester,
    Shift,
    Weekday,
)

from .models import LoadRule
from .tests import LESSON, LessonBase, make_pair, today_is
from .workload import (
    Stat,
    change_warnings,
    collect,
    group_change_warnings,
    rule_warnings,
    semester_stats,
    table_rows,
    template_warnings,
    totals,
    week_bounds,
    week_stats,
)

START = date(2026, 9, 7)
END = date(2026, 11, 27)
OCT21 = date(2026, 10, 21)  # среда той же недели, что LESSON


def lesson(teacher=1, day=LESSON, number=1, group=1, owner=None, name="Иванов"):
    """Занятие в том виде, в каком его отдаёт diary.journal._lessons_of."""
    return {
        "teacher_id": teacher,
        "teacher": name,
        "day": day,
        "number": number,
        "group_id": group,
        "pair_teacher_id": teacher if owner is None else owner,
    }


class Rule:
    """Правило для чистых тестов: без базы."""

    def __init__(self, week=None, day=None):
        self.max_week_hours = week
        self.max_day_pairs = day

    @property
    def is_empty(self):
        return not (self.max_week_hours or self.max_day_pairs)


# ---------------------------------------------------------------------------
# Чистые функции (без базы)
# ---------------------------------------------------------------------------

class CollectTests(SimpleTestCase):
    def test_a_pair_is_two_hours(self):
        stats = collect([lesson(), lesson(number=2)])

        self.assertEqual(stats[1].pairs, 2)
        self.assertEqual(stats[1].hours, 4)

    def test_per_day_counts(self):
        stats = collect([lesson(), lesson(number=2), lesson(day=OCT21)])

        self.assertEqual(stats[1].per_day[LESSON], 2)
        self.assertEqual(stats[1].per_day[OCT21], 1)

    def test_a_replacement_goes_to_the_substitute(self):
        stats = collect([lesson(teacher=2, owner=1, name="Петров")])

        self.assertEqual(stats[2].pairs, 1)
        self.assertEqual(stats[2].taken, 1)
        self.assertEqual(stats[2].taken_hours, 2)
        self.assertEqual(stats[1].pairs, 0)
        self.assertEqual(stats[1].lost, 1)
        self.assertEqual(stats[1].lost_hours, 2)

    def test_own_pairs_are_not_replacements(self):
        stats = collect([lesson()])

        self.assertEqual((stats[1].taken, stats[1].lost), (0, 0))

    def test_a_shared_lecture_is_one_pair(self):
        stats = collect([lesson(group=1), lesson(group=2)])

        self.assertEqual(stats[1].pairs, 1)
        self.assertEqual(stats[1].groups, {1, 2})

    def test_the_same_number_on_another_day_is_another_pair(self):
        stats = collect([lesson(), lesson(day=OCT21)])

        self.assertEqual(stats[1].pairs, 2)

    def test_nothing_gives_nothing(self):
        self.assertEqual(collect([]), {})

    def test_the_name_is_remembered(self):
        self.assertEqual(collect([lesson()])[1].name, "Иванов")


class RuleWarningTests(SimpleTestCase):
    def stat(self, pairs_by_day):
        return collect([
            lesson(day=day, number=number)
            for day, count in pairs_by_day.items()
            for number in range(1, count + 1)
        ])[1]

    def test_no_rule_no_warning(self):
        self.assertEqual(rule_warnings(self.stat({LESSON: 4}), Rule()), [])

    def test_week_hours_over_the_limit(self):
        stat = self.stat({LESSON: 2, OCT21: 2})
        warnings = rule_warnings(stat, Rule(week=6))

        self.assertEqual(len(warnings), 1)
        self.assertIn("8 ч в неделю", warnings[0])
        self.assertIn("6 ч", warnings[0])

    def test_the_limit_itself_is_allowed(self):
        stat = self.stat({LESSON: 2, OCT21: 2})

        self.assertEqual(rule_warnings(stat, Rule(week=8)), [])

    def test_pairs_per_day_over_the_limit(self):
        warnings = rule_warnings(self.stat({LESSON: 3, OCT21: 1}), Rule(day=2))

        self.assertEqual(len(warnings), 1)
        self.assertIn("19.10", warnings[0])
        self.assertIn("понедельник", warnings[0])
        self.assertIn("3 пар", warnings[0])

    def test_both_rules_can_fire(self):
        stat = self.stat({LESSON: 3, OCT21: 3})

        self.assertEqual(len(rule_warnings(stat, Rule(week=8, day=2))), 3)

    def test_empty_stat_is_fine(self):
        self.assertEqual(rule_warnings(Stat(), Rule(week=1, day=1)), [])


class TemplateWarningTests(SimpleTestCase):
    names = {1: "Иванов", 2: "Петров"}

    def test_no_rule_no_warning(self):
        self.assertEqual(
            template_warnings(Rule(), self.names, [(1, 1, 1, 0)] * 3), []
        )

    def test_week_hours(self):
        entries = [(1, 1, 1, 0), (1, 1, 2, 0), (1, 2, 1, 0)]
        warnings = template_warnings(Rule(week=4), self.names, entries)

        self.assertEqual(len(warnings), 1)
        self.assertIn("по шаблону 6 ч", warnings[0])

    def test_pairs_per_day(self):
        entries = [(1, 3, 1, 0), (1, 3, 2, 0), (1, 3, 3, 0)]
        warnings = template_warnings(Rule(day=2), self.names, entries)

        self.assertEqual(len(warnings), 1)
        self.assertIn("Среда — по шаблону", warnings[0])
        self.assertIn("3 пар", warnings[0])

    def test_a_shared_slot_counts_once(self):
        entries = [(1, 1, 1, 0), (1, 1, 1, 0)]

        self.assertEqual(
            template_warnings(Rule(week=2), self.names, entries), []
        )

    def test_upper_and_lower_weeks_do_not_add_up(self):
        entries = [(1, 1, 1, 1), (1, 1, 1, 2)]

        self.assertEqual(
            template_warnings(Rule(week=2, day=1), self.names, entries), []
        )

    def test_every_week_adds_to_both(self):
        entries = [(1, 1, 1, 0), (1, 1, 2, 1)]
        warnings = template_warnings(Rule(day=1), self.names, entries)

        self.assertEqual(len(warnings), 1)

    def test_teachers_are_reported_by_name(self):
        entries = [(2, 1, 1, 0), (2, 1, 2, 0), (1, 1, 1, 0)]
        warnings = template_warnings(Rule(day=1), self.names, entries)

        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].startswith("Петров"))


class TableTests(SimpleTestCase):
    class Person:
        def __init__(self, pk):
            self.pk = pk

    def test_rows_and_totals(self):
        week = collect([lesson(), lesson(number=2)])
        semester = collect([lesson(), lesson(number=2), lesson(day=OCT21)])
        rows = table_rows(
            [self.Person(1), self.Person(2)], week, semester,
            {1: ["много"]},
        )

        self.assertEqual(rows[0]["week"].pairs, 2)
        self.assertEqual(rows[0]["semester"].pairs, 3)
        self.assertEqual(rows[0]["warnings"], ["много"])
        self.assertFalse(rows[0]["idle"])
        self.assertTrue(rows[1]["idle"])

        total = totals(rows)

        self.assertEqual(total["week_pairs"], 2)
        self.assertEqual(total["week_hours"], 4)
        self.assertEqual(total["semester_hours"], 6)

    def test_a_teacher_who_was_replaced_is_not_idle(self):
        week = collect([lesson(teacher=2, owner=1, name="Петров")])
        rows = table_rows([self.Person(1)], week, {}, {})

        self.assertFalse(rows[0]["idle"])

    def test_week_bounds_are_monday_and_saturday(self):
        first, last = week_bounds(OCT21)

        self.assertEqual(first, date(2026, 10, 19))
        self.assertEqual(last, date(2026, 10, 24))

    def test_pages_belong_to_the_right_zones(self):
        self.assertEqual(zone_of("teachers_load"), ("common", "Общее"))
        self.assertEqual(zone_of("constructor_rules"), ("admin", "Управление"))


# ---------------------------------------------------------------------------
# С базой
# ---------------------------------------------------------------------------

class RuleModelTests(TestCase):
    def test_the_row_is_created_empty_on_first_use(self):
        rule = LoadRule.current()

        self.assertTrue(rule.is_empty)
        self.assertEqual(LoadRule.objects.count(), 1)

    def test_it_stays_a_single_row(self):
        LoadRule.current()
        LoadRule.current()

        self.assertEqual(LoadRule.objects.count(), 1)

    def test_not_empty_with_one_limit(self):
        rule = LoadRule(max_day_pairs=4)

        self.assertFalse(rule.is_empty)

    def test_negative_limits_are_refused_by_the_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            LoadRule.objects.create(max_week_hours=-1)

    def test_changes_are_logged(self):
        with acting_as(self.admin()):
            rule = LoadRule.current()
            rule.max_week_hours = 36
            rule.save()

        entry = ActionLog.objects.filter(action="update").get()

        self.assertIn("правила нагрузки", entry.summary)
        self.assertEqual(entry.changes[0]["f"], "Часов в неделю")
        self.assertEqual(str(entry.changes[0]["n"]), "36")

    def admin(self):
        from django.contrib.auth import get_user_model

        return get_user_model().objects.create_user("boss", is_staff=True)


class LoadBase(LessonBase):
    """Группа А-01: у Иванова Математика по понедельникам, первая пара."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.semester = Semester.objects.create(
            semester_number=1, start_date=START, end_date=END
        )

    def hide(self, first, last, effect=PERIOD_HIDES):
        return Period.objects.create(
            name="Практика", start_date=first, end_date=last, effect=effect
        )

    def add_slot(self, weekday, number, pair=None, group=None):
        return Day.objects.create(
            group=group or self.group, pair=pair or self.pair,
            pair_number=number, weekday=Weekday.objects.get(pk=weekday),
        )

    def rule(self, **fields):
        rule = LoadRule.current()

        for name, value in fields.items():
            setattr(rule, name, value)

        rule.save()

        return rule


class WeekStatsTests(LoadBase):
    def test_one_pair_is_two_hours(self):
        stat = week_stats(LESSON)[self.teacher.pk]

        self.assertEqual((stat.pairs, stat.hours), (1, 2))
        self.assertEqual(stat.name, "Иванов И. И.")

    def test_any_day_of_the_week_gives_the_same_week(self):
        self.assertEqual(
            week_stats(OCT21)[self.teacher.pk].pairs,
            week_stats(LESSON)[self.teacher.pk].pairs,
        )

    def test_a_cancelled_pair_is_not_counted(self):
        self.change("CANCEL")

        self.assertNotIn(self.teacher.pk, week_stats(LESSON))

    def test_a_replacement_goes_to_the_substitute(self):
        self.change("REPLACE", new_teacher=self.other_teacher)
        stats = week_stats(LESSON)

        self.assertEqual(stats[self.other_teacher.pk].pairs, 1)
        self.assertEqual(stats[self.other_teacher.pk].taken, 1)
        self.assertEqual(stats[self.teacher.pk].pairs, 0)
        self.assertEqual(stats[self.teacher.pk].lost, 1)

    def test_a_holiday_is_not_counted(self):
        Calendar.objects.create(date=LESSON, weekday=1, is_holiday=True)

        self.assertNotIn(self.teacher.pk, week_stats(LESSON))

    def test_a_hiding_period_is_not_counted(self):
        self.hide(LESSON, date(2026, 10, 25))

        self.assertNotIn(self.teacher.pk, week_stats(LESSON))

    def test_a_session_does_not_hide_lessons(self):
        self.hide(LESSON, date(2026, 10, 25), effect=PERIOD_SESSION)

        self.assertEqual(week_stats(LESSON)[self.teacher.pk].pairs, 1)

    def test_a_period_of_another_group_does_not_matter(self):
        period = self.hide(LESSON, date(2026, 10, 25))
        period.for_all_groups = False
        period.save()
        period.groups.add(self.stranger.profile.group)

        self.assertEqual(week_stats(LESSON)[self.teacher.pk].pairs, 1)

    def test_other_weeks_are_separate(self):
        self.add_slot(3, 2)

        self.assertEqual(
            week_stats(date(2026, 10, 12))[self.teacher.pk].pairs, 2
        )

    def test_several_pairs_in_a_day(self):
        self.add_slot(1, 2)
        self.add_slot(1, 3)
        stat = week_stats(LESSON)[self.teacher.pk]

        self.assertEqual(stat.per_day[LESSON], 3)
        self.assertEqual(stat.hours, 6)

    def test_a_shared_lecture_counts_once(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="В-03", group_course=self.group.group_course,
            shift=self.group.shift,
        )
        self.add_slot(1, 1, group=other)

        self.assertEqual(week_stats(LESSON)[self.teacher.pk].pairs, 1)

    def test_the_shift_filter_counts_only_that_shift(self):
        shift = Shift.objects.create(shift_id=2)
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="В-03", group_course=self.group.group_course,
            shift=shift,
        )
        extra = make_pair(other, self.teacher, "Физика")
        self.add_slot(2, 1, pair=extra, group=other)

        self.assertEqual(week_stats(LESSON)[self.teacher.pk].pairs, 2)
        self.assertEqual(week_stats(LESSON, 1)[self.teacher.pk].pairs, 1)
        self.assertEqual(week_stats(LESSON, 2)[self.teacher.pk].pairs, 1)

    def test_a_shift_without_groups(self):
        Shift.objects.create(shift_id=2)

        self.assertEqual(week_stats(LESSON, 2), {})

    def test_a_pair_on_sunday_is_never_counted(self):
        self.assertEqual(
            week_stats(date(2026, 10, 25))[self.teacher.pk].pairs, 1
        )


class SemesterStatsTests(LoadBase):
    def test_every_monday_of_the_semester(self):
        stat = semester_stats(self.semester)[self.teacher.pk]

        self.assertEqual(stat.pairs, 12)
        self.assertEqual(stat.hours, 24)

    def test_cancellations_and_holidays_lower_the_total(self):
        self.change("CANCEL", day=date(2026, 10, 12))
        Calendar.objects.create(
            date=date(2026, 10, 19), weekday=1, is_holiday=True
        )

        self.assertEqual(semester_stats(self.semester)[self.teacher.pk].pairs, 10)

    def test_a_week_of_practice_is_taken_off(self):
        self.hide(date(2026, 10, 19), date(2026, 10, 25))

        self.assertEqual(semester_stats(self.semester)[self.teacher.pk].pairs, 11)

    def test_replacements_are_credited_to_the_substitute(self):
        self.change(
            "REPLACE", day=date(2026, 10, 12),
            new_teacher=self.other_teacher,
        )
        stats = semester_stats(self.semester)

        self.assertEqual(stats[self.teacher.pk].pairs, 11)
        self.assertEqual(stats[self.teacher.pk].lost, 1)
        self.assertEqual(stats[self.other_teacher.pk].taken, 1)


class ChangeWarningTests(LoadBase):
    def crowd(self):
        """Иванов: Математика (пн, 1) + ещё две пары в понедельник."""
        self.add_slot(1, 2)
        self.add_slot(1, 3)

    def test_nothing_without_a_rule(self):
        self.crowd()

        self.assertEqual(change_warnings([LESSON]), [])

    def test_a_crowded_day_is_reported_with_the_name(self):
        self.crowd()
        self.rule(max_day_pairs=2)
        warnings = change_warnings([LESSON])

        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].startswith("Иванов И. И.:"))
        self.assertIn("3 пар", warnings[0])

    def test_week_hours(self):
        self.crowd()
        self.rule(max_week_hours=4)

        self.assertEqual(len(change_warnings([OCT21])), 1)

    def test_other_weeks_are_not_checked(self):
        self.crowd()
        self.rule(max_day_pairs=2)

        # Расписание повторяется по неделям, поэтому предупреждение есть и
        # на другой неделе, но только о днях именно этой недели
        warnings = change_warnings([date(2026, 11, 3)])

        self.assertEqual(len(warnings), 1)
        self.assertIn("02.11", warnings[0])
        self.assertNotIn("19.10", warnings[0])

    def test_only_the_asked_teachers(self):
        self.crowd()
        self.rule(max_day_pairs=2)

        self.assertEqual(
            change_warnings([LESSON], {self.other_teacher.pk}), []
        )

    def test_two_dates_of_one_week_are_checked_once(self):
        self.crowd()
        self.rule(max_day_pairs=2)

        self.assertEqual(len(change_warnings([LESSON, OCT21])), 1)

    def test_group_changes_look_at_who_teaches_the_group(self):
        self.crowd()
        self.rule(max_day_pairs=2)

        self.assertEqual(len(group_change_warnings(self.group, [LESSON])), 1)

    def test_a_group_without_lessons_gives_nothing(self):
        self.rule(max_day_pairs=1)
        other = self.stranger.profile.group

        self.assertEqual(group_change_warnings(other, [LESSON]), [])

    def test_a_replacement_over_the_limit_warns_the_substitute(self):
        self.add_slot(1, 2, pair=make_pair(
            self.group, self.other_teacher, "Физика"
        ))
        self.rule(max_day_pairs=1)
        self.change("REPLACE", new_teacher=self.other_teacher)
        warnings = group_change_warnings(self.group, [LESSON])

        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].startswith("Петров П. П.:"))


# ---------------------------------------------------------------------------
# Страницы
# ---------------------------------------------------------------------------

class LoadPageTests(LoadBase):
    url = "teachers_load"

    def open(self, user=None, query="", today=LESSON):
        self.client.force_login(user or self.admin)

        with today_is(today):
            return self.client.get(reverse(self.url) + query)

    def test_admin_sees_everybody(self):
        response = self.open()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Иванов")
        self.assertContains(response, "Петров")

    def test_numbers_for_the_week_and_the_semester(self):
        rows = self.open().context["rows"]
        ivanov = next(
            row for row in rows if row["teacher"] == self.teacher
        )

        self.assertEqual(ivanov["week"].hours, 2)
        self.assertEqual(ivanov["semester"].hours, 24)
        self.assertTrue(
            next(row for row in rows if row["teacher"] == self.other_teacher)["idle"]
        )

    def test_a_teacher_sees_only_their_own_row(self):
        response = self.open(self.teacher_user)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["rows"]), 1)
        self.assertEqual(response.context["rows"][0]["teacher"], self.teacher)
        self.assertNotContains(response, "Петров")

    def test_a_student_is_refused(self):
        self.assertEqual(self.open(self.anna).status_code, 403)

    def test_a_guest_is_sent_to_login(self):
        response = self.client.get(reverse(self.url))

        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_the_date_chooses_the_week(self):
        response = self.open(query="?date=2026-10-20")

        self.assertContains(response, "date=2026-10-27")

    def test_a_junk_date_means_today(self):
        self.assertEqual(self.open(query="?date=junk").status_code, 200)

    def test_without_a_semester_the_column_is_empty(self):
        Semester.objects.all().delete()
        response = self.open()

        self.assertContains(response, "Семестров пока нет")
        self.assertIsNone(response.context["semester"])

    def test_the_shift_filter(self):
        Shift.objects.create(shift_id=2)
        response = self.open(query="?shift=2")
        ivanov = next(
            row for row in response.context["rows"]
            if row["teacher"] == self.teacher
        )

        self.assertEqual(response.context["selected_shift_id"], 2)
        self.assertEqual(ivanov["week"].pairs, 0)

    def test_a_junk_shift_is_ignored(self):
        self.assertIsNone(
            self.open(query="?shift=junk").context["selected_shift_id"]
        )

    def test_without_a_rule_the_page_says_so(self):
        response = self.open()

        self.assertContains(response, "Предел нагрузки не задан")
        self.assertContains(response, reverse("constructor_rules"))

    def test_a_teacher_is_not_offered_the_rules(self):
        response = self.open(self.teacher_user)

        self.assertNotContains(response, reverse("constructor_rules"))

    def test_warnings_are_shown_next_to_the_teacher(self):
        self.add_slot(1, 2)
        self.add_slot(1, 3)
        self.rule(max_day_pairs=2)
        response = self.open()

        self.assertContains(response, "3\u00a0пар при пределе 2")
        self.assertContains(response, "Предупреждаем, если больше")

    def test_a_shift_filter_does_not_hide_warnings(self):
        Shift.objects.create(shift_id=2)
        self.add_slot(1, 2)
        self.add_slot(1, 3)
        self.rule(max_day_pairs=2)
        rows = self.open(query="?shift=2").context["rows"]
        ivanov = next(row for row in rows if row["teacher"] == self.teacher)

        self.assertEqual(len(ivanov["warnings"]), 1)

    def test_a_replacement_is_shown_for_both(self):
        self.change("REPLACE", new_teacher=self.other_teacher)
        rows = {
            row["teacher"].pk: row for row in self.open().context["rows"]
        }

        self.assertEqual(rows[self.other_teacher.pk]["week"].taken, 1)
        self.assertEqual(rows[self.teacher.pk]["week"].lost, 1)

    def test_the_mode_switch_is_on_the_schedule_page(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("teachers"))

        self.assertContains(response, reverse("teachers_load"))
        self.assertContains(response, "Нагрузка")

    def test_the_mode_switch_is_hidden_from_students(self):
        self.client.force_login(self.anna)
        response = self.client.get(reverse("teachers"))

        self.assertNotContains(response, reverse("teachers_load"))

    def test_the_switch_goes_back_to_the_schedule(self):
        response = self.open(query="?shift=1&date=2026-10-20")

        self.assertContains(response, reverse("teachers"))
        self.assertContains(response, "aria-current=\"page\">Нагрузка")


class RulesPageTests(LoadBase):
    url = "constructor_rules"

    def post(self, **data):
        self.client.force_login(self.admin)

        return self.client.post(reverse(self.url), data)

    def test_teacher_is_refused(self):
        self.client.force_login(self.teacher_user)

        self.assertEqual(self.client.get(reverse(self.url)).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse(self.url), {"max_week_hours": "36"}
            ).status_code,
            403,
        )
        self.assertTrue(LoadRule.current().is_empty)

    def test_the_form_opens_empty(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse(self.url))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Нагрузка преподавателей")
        self.assertEqual(response.context["week_value"], "")

    def test_saving(self):
        response = self.post(max_week_hours="36", max_day_pairs="4")
        rule = LoadRule.current()

        self.assertEqual(response.status_code, 302)
        self.assertEqual((rule.max_week_hours, rule.max_day_pairs), (36, 4))

    def test_saved_values_come_back(self):
        self.post(max_week_hours="36", max_day_pairs="4")
        response = self.client.get(reverse(self.url))

        self.assertEqual(response.context["week_value"], 36)
        self.assertContains(response, 'value="36"')

    def test_blank_means_no_limit(self):
        self.rule(max_week_hours=36, max_day_pairs=4)
        self.post(max_week_hours="", max_day_pairs="")

        self.assertTrue(LoadRule.current().is_empty)

    def test_text_is_refused_and_nothing_changes(self):
        self.rule(max_week_hours=36)
        response = self.post(max_week_hours="много", max_day_pairs="4")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "нужно целое число")
        self.assertEqual(LoadRule.current().max_week_hours, 36)
        self.assertIsNone(LoadRule.current().max_day_pairs)

    def test_zero_and_huge_values_are_refused(self):
        for week, day in (("0", ""), ("", "0"), ("101", ""), ("", "13"), ("-3", "")):
            with self.subTest(week=week, day=day):
                response = self.post(max_week_hours=week, max_day_pairs=day)

                self.assertEqual(response.status_code, 200)
                self.assertTrue(LoadRule.current().is_empty)

    def test_the_tab_is_on_the_other_constructor_pages(self):
        self.client.force_login(self.admin)
        link = reverse(self.url)

        self.assertContains(self.client.get(reverse("constructor_grades")), link)
        self.assertContains(self.client.get(reverse("constructor_schedule")), link)


class EditorWarningTests(LoadBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.physics = make_pair(cls.group, cls.teacher, "Физика")

    def save_grid(self, cells):
        self.client.force_login(self.admin)

        with today_is(LESSON):
            return self.client.post(
                reverse("group_edit", kwargs={"group_id": self.group.pk}),
                {f"cell_{key}": pair.pk for key, pair in cells.items()},
            )

    def texts(self, response):
        return [str(item) for item in get_messages(response.wsgi_request)]

    def test_a_crowded_day_is_a_warning_and_still_saves(self):
        self.rule(max_day_pairs=1)
        response = self.save_grid({"1_1": self.pair, "1_2": self.physics})
        texts = self.texts(response)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Day.objects.filter(group=self.group).count(), 2)
        self.assertTrue(any(
            item.startswith("Нагрузка.") and "по шаблону 2 пар" in item
            for item in texts
        ))

    def test_hours_per_week(self):
        self.rule(max_week_hours=2)
        texts = self.texts(
            self.save_grid({"1_1": self.pair, "2_1": self.physics})
        )

        self.assertTrue(any("по шаблону 4 ч" in item for item in texts))

    def test_no_rule_no_warning(self):
        texts = self.texts(
            self.save_grid({"1_1": self.pair, "1_2": self.physics})
        )

        self.assertFalse(any(item.startswith("Нагрузка.") for item in texts))

    def test_other_groups_of_the_teacher_are_counted(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="В-03", group_course=self.group.group_course,
            shift=self.group.shift,
        )
        Day.objects.create(
            group=other, pair=self.pair, pair_number=2,
            weekday=Weekday.objects.get(pk=1),
        )
        self.rule(max_day_pairs=1)
        texts = self.texts(self.save_grid({"1_1": self.pair}))

        self.assertTrue(any("по шаблону 2 пар" in item for item in texts))


class ChangeFlowWarningTests(LoadBase):
    def replace(self, day=date(2026, 10, 26)):
        self.client.force_login(self.admin)

        with today_is(LESSON):
            return self.client.post(
                reverse("group_change", kwargs={"group_id": self.group.pk}),
                {
                    "kind": "replace", "date": day.isoformat(), "number": 1,
                    "new_teacher": self.other_teacher.pk,
                },
            )

    def texts(self, response):
        return [str(item) for item in get_messages(response.wsgi_request)]

    def test_a_replacement_over_the_limit_warns(self):
        self.add_slot(1, 2, pair=make_pair(
            self.group, self.other_teacher, "Химия"
        ))
        self.rule(max_day_pairs=1)
        texts = self.texts(self.replace())

        self.assertIn("Замена сохранена.", texts)
        self.assertTrue(any(
            item.startswith("Нагрузка. Петров П. П.:") for item in texts
        ))

    def test_without_a_rule_nothing_extra_is_said(self):
        texts = self.texts(self.replace())

        self.assertEqual(texts, ["Замена сохранена."])
