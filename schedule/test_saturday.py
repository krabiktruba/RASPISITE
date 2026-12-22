"""Суббота: «Выходной», рабочая суббота, календарь, кнопки дня (R59)."""

from datetime import date

from django.urls import reverse

from . import saturday
from .access import set_group
from .models import Calendar, Day, Group, ScheduleChange, Semester, Weekday
from .tests import MONDAY, BaseTestCase, fake_today, make_pair, make_teacher
from .weeks import WEEK_EVERY, WEEK_LOWER, WEEK_UPPER, week_kind

SATURDAY = date(2026, 10, 24)
NEXT_SATURDAY = date(2026, 10, 31)


class SaturdayBase(BaseTestCase):
    def setUp(self):
        self.client.force_login(self.admin)
        today = fake_today(MONDAY)
        today.start()
        self.addCleanup(today.stop)

    def add_saturday(self, group=None, week=WEEK_EVERY, number=2, name="Лекция"):
        group = group or self.group
        pair = make_pair(group, self.teacher, name)

        return Day.objects.create(
            group=group, pair=pair, pair_number=number, week=week,
            weekday=Weekday.objects.get(pk=6),
        )

    def calendar(self, day):
        return Calendar.objects.get_or_create(
            date=day, defaults={"weekday": day.isoweekday()}
        )[0]

    def week_page(self, group=None, **extra):
        return self.client.get(
            reverse("group_schedule", args=[(group or self.group).pk]),
            {"date": MONDAY.isoformat(), **extra},
        )

    def saturday_of(self, response):
        return response.context["schedule_days"][5]


class HelperTests(SaturdayBase):
    def test_free_and_working_flags(self):
        self.assertTrue(saturday.free_saturday(SATURDAY, [None, None]))
        self.assertFalse(saturday.free_saturday(SATURDAY, [None, {"x": 1}]))
        self.assertTrue(saturday.working_saturday(SATURDAY, [{"x": 1}]))
        self.assertFalse(saturday.working_saturday(SATURDAY, []))
        self.assertFalse(saturday.free_saturday(MONDAY, []))
        self.assertFalse(saturday.working_saturday(MONDAY, [{"x": 1}]))

    def test_no_saturday_lessons_no_working_saturdays(self):
        self.assertEqual(
            saturday.working_saturdays(MONDAY, NEXT_SATURDAY), set()
        )

    def test_range_without_a_saturday(self):
        self.add_saturday()

        self.assertEqual(
            saturday.working_saturdays(MONDAY, date(2026, 10, 23)), set()
        )

    def test_weekly_template_makes_every_saturday_working(self):
        self.add_saturday()

        self.assertEqual(
            saturday.working_saturdays(MONDAY, NEXT_SATURDAY),
            {SATURDAY, NEXT_SATURDAY},
        )

    def semester(self):
        # С 1 сентября: суббота 24 октября — нижняя неделя, 31 октября — верхняя
        Semester.objects.create(
            semester_number=1, start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 31),
        )

    def test_upper_week_template_only_on_upper_weeks(self):
        self.semester()
        self.add_saturday(week=WEEK_UPPER)

        self.assertEqual(week_kind(SATURDAY), WEEK_LOWER)
        self.assertEqual(
            saturday.working_saturdays(MONDAY, NEXT_SATURDAY),
            {NEXT_SATURDAY},
        )

    def test_lower_week_template_only_on_lower_weeks(self):
        self.semester()
        self.add_saturday(week=WEEK_LOWER)

        self.assertEqual(
            saturday.working_saturdays(MONDAY, NEXT_SATURDAY), {SATURDAY}
        )

    def test_group_filter(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        self.add_saturday(group=other)

        self.assertEqual(
            saturday.working_saturdays(MONDAY, NEXT_SATURDAY, self.group),
            set(),
        )
        self.assertEqual(
            saturday.working_saturdays(MONDAY, NEXT_SATURDAY, other),
            {SATURDAY, NEXT_SATURDAY},
        )
        self.assertEqual(
            len(saturday.working_saturdays(MONDAY, NEXT_SATURDAY)), 2
        )

    def test_moved_in_day_makes_that_saturday_working(self):
        ScheduleChange.objects.create(
            calendar=self.calendar(MONDAY), group=self.group, pair=self.pair,
            old_pair_number=1, new_calendar=self.calendar(SATURDAY),
            new_pair_number=1, change_type="MOVE",
        )

        self.assertEqual(
            saturday.working_saturdays(MONDAY, NEXT_SATURDAY), {SATURDAY}
        )

    def test_other_change_kinds_do_not_count(self):
        ScheduleChange.objects.create(
            calendar=self.calendar(SATURDAY), group=self.group,
            pair=self.pair, old_pair_number=1, change_type="CANCEL",
        )

        self.assertEqual(
            saturday.working_saturdays(MONDAY, NEXT_SATURDAY), set()
        )


class GroupWeekTests(SaturdayBase):
    def test_empty_saturday_is_a_day_off_card(self):
        response = self.week_page()
        day = self.saturday_of(response)

        self.assertTrue(day["free_saturday"])
        self.assertFalse(day["working_saturday"])
        self.assertContains(response, 'class="day-free"')
        self.assertContains(response, "Выходной")
        self.assertContains(response, "is-free")

    def test_other_days_are_never_days_off(self):
        days = self.week_page().context["schedule_days"]

        self.assertFalse(any(day["free_saturday"] for day in days[:5]))

    def test_saturday_with_pairs_is_working(self):
        self.add_saturday()

        response = self.week_page()
        day = self.saturday_of(response)

        self.assertTrue(day["working_saturday"])
        self.assertFalse(day["free_saturday"])
        self.assertContains(response, "Рабочая суббота")
        self.assertNotContains(response, "Выходной")

    def test_holiday_saturday_is_neither(self):
        Calendar.objects.update_or_create(
            date=SATURDAY,
            defaults={"weekday": 6, "is_holiday": True,
                      "holiday_name": "Праздник"},
        )

        day = self.saturday_of(self.week_page())

        self.assertFalse(day["free_saturday"])
        self.assertFalse(day["working_saturday"])

    def test_other_weeks_template_does_not_leak(self):
        Semester.objects.create(
            semester_number=1, start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 31),
        )
        self.add_saturday(week=WEEK_UPPER)  # 24 октября — нижняя неделя

        day = self.saturday_of(self.week_page())

        self.assertFalse(day["working_saturday"])
        self.assertTrue(day["free_saturday"])

    def test_day_off_in_edit_mode_keeps_cells_and_offers_to_make_it_working(self):
        response = self.week_page(edit="1")
        link = (
            f'{reverse("bulk_changes")}?group={self.group.pk}'
            f'&amp;dst={SATURDAY.isoformat()}#move-day'
        )

        self.assertNotContains(response, 'class="day-free"')
        self.assertContains(response, "Сделать рабочей")
        self.assertContains(response, link)
        self.assertNotContains(response, "pairs is-free")

    def test_working_day_offers_to_move_the_whole_day(self):
        response = self.week_page(edit="1")
        link = (
            f'{reverse("bulk_changes")}?group={self.group.pk}'
            f'&amp;src={MONDAY.isoformat()}#move-day'
        )

        self.assertContains(response, link)

    def test_header_buttons_are_for_admin_edit_mode_only(self):
        self.assertNotContains(self.week_page(), "Сделать рабочей")

        set_group(self.user, self.group)
        self.client.force_login(self.user)

        self.assertNotContains(self.week_page(edit="1"), "Сделать рабочей")
        # Ссылки массовых правок с параметром src в шапке нет
        page = self.week_page(edit="1")
        self.assertNotContains(page, "?src=")
        self.assertNotContains(page, "&amp;src=")

    def test_moving_a_day_to_saturday_makes_it_working(self):
        response = self.client.post(reverse("bulk_changes"), {
            "kind": "move_day", "group": self.group.pk,
            "src": MONDAY.isoformat(), "dst": SATURDAY.isoformat(),
        })

        self.assertEqual(response.status_code, 302)

        page = self.week_page()
        day = self.saturday_of(page)

        self.assertTrue(day["working_saturday"])
        self.assertEqual(day["pairs"][0]["lesson"]["subject"], "Математика")
        self.assertContains(page, "Рабочая суббота")

    def test_deeper_pair_rows_stay_in_markup_for_a_day_off(self):
        # Строки пар только прячутся стилем: пустую субботу можно заполнить
        # в режиме правок, где они видны
        day = self.saturday_of(self.week_page())

        self.assertEqual(len(day["pairs"]), 4)


class DailyAndTeacherTests(SaturdayBase):
    def test_daily_page_marks_groups_without_saturday_pairs(self):
        self.add_saturday()
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )

        response = self.client.get(
            reverse("groups"), {"date": SATURDAY.isoformat()}
        )
        by_name = {
            item["group"].group_name: item
            for item in response.context["schedule_groups"]
        }

        self.assertTrue(by_name["А-01"]["working_saturday"])
        self.assertFalse(by_name["А-01"]["free_saturday"])
        self.assertTrue(by_name[other.group_name]["free_saturday"])
        self.assertContains(response, "Выходной")
        self.assertContains(response, "Рабочая суббота")

    def test_daily_page_on_a_weekday_has_no_saturday_flags(self):
        response = self.client.get(
            reverse("groups"), {"date": MONDAY.isoformat()}
        )

        for item in response.context["schedule_groups"]:
            self.assertFalse(item["free_saturday"])
            self.assertFalse(item["working_saturday"])

    def test_teacher_page_saturday(self):
        response = self.client.get(
            reverse("teachers"),
            {"teacher": self.teacher.pk, "date": MONDAY.isoformat()},
        )
        day = response.context["schedule_days"][5]

        self.assertTrue(day["free_saturday"])
        self.assertContains(response, "Выходной")

        self.add_saturday()
        response = self.client.get(
            reverse("teachers"),
            {"teacher": self.teacher.pk, "date": MONDAY.isoformat()},
        )
        day = response.context["schedule_days"][5]

        self.assertTrue(day["working_saturday"])
        self.assertFalse(day["free_saturday"])
        self.assertContains(response, "Рабочая суббота")

    def test_other_teacher_has_a_day_off(self):
        self.add_saturday()
        other = make_teacher("Петров П. П.", "petrov@gmail.com")

        response = self.client.get(
            reverse("teachers"),
            {"teacher": other.pk, "date": MONDAY.isoformat()},
        )

        self.assertTrue(response.context["schedule_days"][5]["free_saturday"])


class BulkPrefillTests(SaturdayBase):
    def test_get_parameters_fill_the_form(self):
        response = self.client.get(reverse("bulk_changes"), {
            "group": self.group.pk, "dst": SATURDAY.isoformat(),
            "src": MONDAY.isoformat(),
        })

        self.assertContains(response, f'value="{SATURDAY.isoformat()}"')
        self.assertContains(response, f'value="{MONDAY.isoformat()}"')
        self.assertContains(response, f'value="{self.group.pk}" selected')

    def test_page_without_parameters_is_empty(self):
        response = self.client.get(reverse("bulk_changes"))

        self.assertNotContains(response, f'value="{SATURDAY.isoformat()}"')
        self.assertEqual(response.context["values"], {})

    def test_unknown_parameters_are_ignored(self):
        response = self.client.get(reverse("bulk_changes"), {"x": "<b>"})

        self.assertEqual(response.context["values"], {})

    def test_parameters_are_escaped(self):
        response = self.client.get(
            reverse("bulk_changes"), {"src": '"><script>'}
        )

        # Чужой код из адреса не попадает на страницу ни целиком, ни частью
        self.assertNotContains(response, '"><script>')
        self.assertNotContains(response, '<script>"')
        self.assertContains(response, "&quot;&gt;&lt;script&gt;")


class CalendarTests(SaturdayBase):
    def cells(self, response):
        return {
            cell["iso"]: cell
            for week in response.context["calendar_weeks"] for cell in week
        }

    def month(self, **extra):
        return self.client.get(
            reverse("calendar"), {"year": 2026, "month": 10, **extra}
        )

    def test_no_saturday_pairs_no_tint(self):
        cells = self.cells(self.month())

        self.assertFalse(any(cell["is_working"] for cell in cells.values()))

    def test_working_saturdays_are_tinted_with_a_tip(self):
        self.add_saturday()

        response = self.month()
        cells = self.cells(response)

        self.assertTrue(cells["2026-10-24"]["is_working"])
        self.assertTrue(cells["2026-10-31"]["is_working"])
        self.assertFalse(cells["2026-10-23"]["is_working"])
        self.assertContains(response, "is-working")
        self.assertContains(response, 'title="Рабочая суббота')

    def test_holiday_wins_over_working_saturday(self):
        self.add_saturday()
        Calendar.objects.update_or_create(
            date=SATURDAY,
            defaults={"weekday": 6, "is_holiday": True,
                      "holiday_name": "Праздник"},
        )

        self.assertFalse(self.cells(self.month())["2026-10-24"]["is_working"])

    def test_chosen_group_limits_the_tint(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        self.add_saturday(group=other)

        mine = self.cells(self.month(group=self.group.pk))
        theirs = self.cells(self.month(group=other.pk))
        general = self.cells(self.month(group=""))

        self.assertFalse(mine["2026-10-24"]["is_working"])
        self.assertTrue(theirs["2026-10-24"]["is_working"])
        self.assertTrue(general["2026-10-24"]["is_working"])

    def test_year_view_tints_too(self):
        self.add_saturday()

        response = self.client.get(reverse("calendar_year"), {"year": 2026})
        october = response.context["months"][9]
        cells = {
            cell["number"]: cell
            for week in october["weeks"] for cell in week if cell
        }

        self.assertTrue(cells[24]["is_working"])
        self.assertFalse(cells[23]["is_working"])
        self.assertContains(response, 'title="Рабочая суббота"')
