"""Периоды в расписании: бледные пары и плашка периода (раунд 53)."""

from datetime import date
from types import SimpleNamespace

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from . import periods
from .models import (
    PERIOD_HIDES,
    PERIOD_NONE,
    PERIOD_SESSION,
    Calendar,
    Group,
)
from .test_calendar_periods import make_period
from .tests import MONDAY, BaseTestCase, fake_today


def fake(name, effect=PERIOD_HIDES, color="#3b9be0", description=""):
    return SimpleNamespace(
        name=name, effect=effect, color=color, description=description,
        start_date=date(2026, 10, 12), end_date=date(2026, 10, 30),
    )


class VeilAndPlateTests(BaseTestCase):
    def test_veil_only_for_hiding_periods(self):
        self.assertIsNone(periods.veil_of([]))
        self.assertIsNone(periods.veil_of([fake("Семестр", PERIOD_NONE)]))
        self.assertIsNone(periods.veil_of([fake("Сессия", PERIOD_SESSION)]))

        veil = periods.veil_of([fake("Практика")])

        self.assertEqual(veil["label"], "Практика")
        self.assertIn("--veil-bg", veil["style"])
        self.assertIn("--veil-ink", veil["style"])

    def test_veil_label_lists_each_name_once(self):
        veil = periods.veil_of([
            fake("Практика"), fake("Каникулы"), fake("Практика"),
            fake("Семестр", PERIOD_NONE),
        ])

        self.assertEqual(veil["label"], "Практика · Каникулы")

    def test_plates_skip_color_only_periods(self):
        plates = periods.plates_of([
            fake("Семестр", PERIOD_NONE),
            fake("Практика", description="на предприятии"),
            fake("Сессия", PERIOD_SESSION),
        ])

        self.assertEqual([p["name"] for p in plates], ["Практика", "Сессия"])
        self.assertEqual(plates[0]["dates"], "12.10.2026 — 30.10.2026")
        self.assertEqual(plates[0]["description"], "на предприятии")
        self.assertIn("--plate-bg", plates[0]["style"])

    def test_damaged_color_is_replaced(self):
        item = fake("Странный", color="oops")

        self.assertNotIn("oops", periods.plates_of([item])[0]["style"])
        self.assertNotIn("oops", periods.veil_of([item])["style"])


class PeriodsForGroupsTests(BaseTestCase):
    def setUp(self):
        self.other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01", group_course=self.course, shift=self.shift
        )

    def test_common_and_own_periods(self):
        common = make_period("Каникулы", date(2026, 10, 12), date(2026, 10, 30))
        own = make_period("Практика", date(2026, 10, 12), date(2026, 10, 30),
                          groups=[self.group])
        found = periods.periods_for_groups(
            [self.group, self.other], date(2026, 10, 19), date(2026, 10, 24)
        )

        self.assertEqual(found[self.group.pk], [common, own])
        self.assertEqual(found[self.other.pk], [common])

    def test_period_outside_the_range_is_ignored(self):
        make_period("Каникулы", date(2026, 12, 28), date(2027, 1, 10))
        found = periods.periods_for_groups(
            [self.group], date(2026, 10, 19), date(2026, 10, 24)
        )

        self.assertEqual(found[self.group.pk], [])

    def test_no_groups_no_queries(self):
        with CaptureQueriesContext(connection) as ctx:
            self.assertEqual(
                periods.periods_for_groups([], MONDAY, MONDAY), {}
            )

        self.assertEqual(len(ctx), 0)

    def test_two_queries_whatever_the_number_of_groups(self):
        make_period("Практика", date(2026, 10, 12), date(2026, 10, 30),
                    groups=[self.group, self.other])
        extra = [
            Group.objects.create(
                group_tag=self.faculty,
                group_name=f"В-{n}", group_course=self.course,
                shift=self.shift,
            )
            for n in range(5)
        ]

        with CaptureQueriesContext(connection) as ctx:
            periods.periods_for_groups(
                [self.group, self.other, *extra], MONDAY, MONDAY
            )

        self.assertEqual(len(ctx), 2)


class GroupWeekTests(BaseTestCase):
    def get(self, group=None, day=MONDAY):
        self.client.force_login(self.user)
        group = group or self.group

        with fake_today(MONDAY):
            return self.client.get(
                reverse("group_schedule", args=[group.pk]),
                {"date": day.isoformat()},
            )

    def monday(self, response):
        return response.context["schedule_days"][0]

    def test_hiding_period_veils_pairs_and_shows_a_plate(self):
        make_period("Практика", date(2026, 10, 12), date(2026, 10, 30),
                    description="на предприятии")
        response = self.get()
        monday = self.monday(response)

        self.assertEqual(monday["veil"]["label"], "Практика")
        self.assertEqual(monday["plates"][0]["name"], "Практика")
        self.assertContains(response, 'class="pairs is-veiled"')
        self.assertContains(response, 'data-veil="Практика"')
        self.assertContains(response, "period-plate")
        self.assertContains(response, "на предприятии")
        self.assertContains(response, "12.10.2026 — 30.10.2026")

    def test_every_day_of_the_period_is_veiled(self):
        make_period("Практика", date(2026, 10, 19), date(2026, 10, 21))
        days = self.get().context["schedule_days"]

        self.assertEqual(
            [bool(day["veil"]) for day in days[:5]],
            [True, True, True, False, False],
        )

    def test_no_period_no_veil(self):
        response = self.get()

        self.assertIsNone(self.monday(response)["veil"])
        self.assertNotContains(response, "is-veiled")
        self.assertNotContains(response, "period-plate")

    def test_color_only_period_changes_nothing(self):
        make_period("Семестр", date(2026, 10, 12), date(2026, 10, 30),
                    effect=PERIOD_NONE)
        response = self.get()

        self.assertIsNone(self.monday(response)["veil"])
        self.assertEqual(self.monday(response)["plates"], [])

    def test_session_gets_a_plate_but_pairs_stay_normal(self):
        make_period("Сессия", date(2026, 10, 12), date(2026, 10, 30),
                    effect=PERIOD_SESSION)
        response = self.get()

        self.assertIsNone(self.monday(response)["veil"])
        self.assertEqual(self.monday(response)["plates"][0]["name"], "Сессия")

    def test_period_of_another_group_does_not_touch_this_one(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01", group_course=self.course, shift=self.shift
        )
        make_period("Практика Б", date(2026, 10, 12), date(2026, 10, 30),
                    groups=[other])

        self.assertIsNone(self.monday(self.get())["veil"])
        self.assertEqual(
            self.monday(self.get(group=other))["veil"]["label"],
            "Практика Б",
        )

    def test_two_hiding_periods_share_the_label(self):
        make_period("Практика", date(2026, 10, 12), date(2026, 10, 30))
        make_period("Каникулы", date(2026, 10, 19), date(2026, 10, 25))
        monday = self.monday(self.get())

        self.assertEqual(monday["veil"]["label"], "Практика · Каникулы")
        self.assertEqual(len(monday["plates"]), 2)

    def test_day_off_keeps_the_plate_but_has_no_pairs_to_veil(self):
        Calendar.objects.create(
            date=MONDAY, weekday=1, is_holiday=True, holiday_name="Праздник"
        )
        make_period("Практика", date(2026, 10, 12), date(2026, 10, 30))
        monday = self.monday(self.get())

        self.assertIsNone(monday["veil"])
        self.assertEqual(monday["pairs"], [])
        self.assertEqual(len(monday["plates"]), 1)

    def test_admin_edit_mode_still_works(self):
        make_period("Практика", date(2026, 10, 12), date(2026, 10, 30))
        self.client.force_login(self.admin)

        with fake_today(MONDAY):
            response = self.client.get(
                reverse("group_schedule", args=[self.group.pk]),
                {"date": MONDAY.isoformat(), "edit": "1"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "is-veiled")
        self.assertContains(response, "pair-actions")


class DailyPageTests(BaseTestCase):
    def get(self):
        self.client.force_login(self.user)

        with fake_today(MONDAY):
            return self.client.get(
                reverse("groups"), {"date": MONDAY.isoformat()}
            )

    def test_only_the_groups_with_a_period_are_veiled(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01", group_course=self.course, shift=self.shift
        )
        make_period("Практика", date(2026, 10, 12), date(2026, 10, 30),
                    groups=[self.group])
        response = self.get()
        by_name = {
            item["group"].group_name: item
            for item in response.context["schedule_groups"]
        }

        self.assertEqual(by_name["А-01"]["veil"]["label"], "Практика")
        self.assertIsNone(by_name[other.group_name]["veil"])
        self.assertEqual(response.content.decode().count("is-veiled"), 1)
        self.assertContains(response, "period-plate")

    def test_college_wide_period_veils_everybody(self):
        Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01", group_course=self.course, shift=self.shift
        )
        make_period("Каникулы", date(2026, 10, 12), date(2026, 10, 30))
        response = self.get()

        self.assertTrue(all(
            item["veil"] for item in response.context["schedule_groups"]
        ))

    def test_extra_groups_do_not_add_queries(self):
        make_period("Каникулы", date(2026, 10, 12), date(2026, 10, 30))
        self.get()  # прогрев: кэши настроек и прочее считаются один раз

        with CaptureQueriesContext(connection) as one:
            self.get()

        for number in range(4):
            Group.objects.create(
                group_tag=self.faculty,
                group_name=f"В-{number}", group_course=self.course,
                shift=self.shift,
            )

        with CaptureQueriesContext(connection) as many:
            self.get()

        self.assertEqual(len(one), len(many))


class TeacherPageTests(BaseTestCase):
    def get(self):
        self.client.force_login(self.admin)

        with fake_today(MONDAY):
            return self.client.get(
                reverse("teachers"),
                {"teacher": self.teacher.pk, "date": MONDAY.isoformat()},
            )

    def first_lesson(self, response):
        return response.context["schedule_days"][0]["pairs"][0]["lessons"][0]

    def test_lesson_of_a_group_on_practice_is_pale(self):
        make_period("Практика", date(2026, 10, 12), date(2026, 10, 30),
                    groups=[self.group])
        response = self.get()

        self.assertEqual(self.first_lesson(response)["pale"], "Практика")
        self.assertContains(response, "is-pale")
        self.assertContains(response, "status-pale")

    def test_normal_lesson_is_not_pale(self):
        response = self.get()

        self.assertEqual(self.first_lesson(response)["pale"], "")
        self.assertNotContains(response, "is-pale")

    def test_period_outside_the_day_does_not_count(self):
        make_period("Практика", date(2026, 10, 20), date(2026, 10, 30),
                    groups=[self.group])

        self.assertEqual(self.first_lesson(self.get())["pale"], "")
