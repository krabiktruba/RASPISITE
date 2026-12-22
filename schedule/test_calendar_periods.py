"""Периоды в календаре: окраска, подсказки, легенда, выбор группы (R52)."""

from datetime import date, timedelta
from types import SimpleNamespace

from django.urls import reverse

from . import periods
from .access import set_group
from .models import PERIOD_HIDES, PERIOD_NONE, Group, Period
from .tests import MONDAY, BaseTestCase, fake_today


def make_period(name, start, end, color="#3b9be0", groups=(), **extra):
    period = Period.objects.create(
        name=name, color=color, start_date=start, end_date=end,
        effect=extra.pop("effect", PERIOD_HIDES),
        for_all_groups=not groups, **extra,
    )
    period.groups.set(groups)

    return period


def fake(name, color, start=date(2026, 11, 2), end=date(2026, 11, 3),
         description=""):
    return SimpleNamespace(
        name=name, color=color, start_date=start, end_date=end,
        description=description,
    )


class PaintTests(BaseTestCase):
    def test_periods_by_day_clips_to_the_range(self):
        item = fake("Практика", "#3b9be0", date(2026, 10, 29),
                    date(2026, 11, 3))
        days = periods.periods_by_day([item], date(2026, 11, 1),
                                      date(2026, 11, 30))

        self.assertEqual(
            sorted(days), [date(2026, 11, 1), date(2026, 11, 2),
                           date(2026, 11, 3)]
        )

    def test_one_period_fills_the_cell(self):
        painted = periods.paint([fake("Практика", "#3b9be0")])

        self.assertTrue(painted["bg"].startswith("#"))
        self.assertIn("--period-bg", painted["style"])
        self.assertIn("--period-edge", painted["style"])

    def test_overlap_splits_the_cell_top_to_bottom(self):
        painted = periods.paint([
            fake("Практика", "#3b9be0"), fake("Сессия", "#2f9e5b"),
        ])

        self.assertTrue(painted["bg"].startswith("linear-gradient(to bottom"))
        self.assertIn("0% 50%", painted["bg"])
        self.assertIn("50% 100%", painted["bg"])

    def test_no_more_than_three_bands(self):
        painted = periods.paint([
            fake(str(n), color) for n, color in enumerate(
                ("#3b9be0", "#2f9e5b", "#e8b923", "#d9480f")
            )
        ])

        self.assertEqual(painted["bg"].count("%"), 6)

    def test_nothing_to_paint(self):
        self.assertIsNone(periods.paint([]))

    def test_damaged_color_does_not_break_the_page(self):
        painted = periods.paint([fake("Странный", "not-a-color")])

        self.assertIsNotNone(painted)
        self.assertNotIn("not-a-color", painted["style"])

    def test_tip_text(self):
        self.assertEqual(periods.period_tip([]), "")
        self.assertEqual(
            periods.period_tip([fake("Практика", "#3b9be0")]),
            "Период: Практика",
        )
        self.assertEqual(
            periods.period_tip(
                [fake("Практика", "#3b9be0", description="на предприятии")]
            ),
            "Период: Практика — на предприятии",
        )
        self.assertEqual(
            periods.period_tip([fake("А", "#3b9be0"), fake("Б", "#2f9e5b")]),
            "Периоды: А; Б",
        )

    def test_legend_is_deduplicated_by_name_and_color(self):
        legend = periods.legend_items([
            fake("Практика", "#3b9be0"), fake("Практика", "#3b9be0"),
            fake("Практика", "#2f9e5b"), fake("Каникулы", "#5b6472"),
        ])

        self.assertEqual(
            [item["name"] for item in legend],
            ["Практика", "Практика", "Каникулы"],
        )
        self.assertIn("--swatch-bg", legend[0]["style"])


class MonthCalendarTests(BaseTestCase):
    def get(self, user=None, **params):
        self.client.force_login(user or self.admin)
        params = {"year": 2026, "month": 11, **params}

        with fake_today(MONDAY):
            return self.client.get(reverse("calendar"), params)

    def cells(self, response):
        return {
            cell["iso"]: cell
            for week in response.context["calendar_weeks"] for cell in week
        }

    def test_common_period_paints_its_days_only(self):
        make_period("Каникулы", date(2026, 11, 2), date(2026, 11, 6))
        cells = self.cells(self.get())

        for day in range(2, 7):
            cell = cells[f"2026-11-{day:02d}"]

            self.assertIn("--period-bg", cell["period_style"])
            self.assertEqual(cell["period_tip"], "Период: Каникулы")

        self.assertEqual(cells["2026-11-09"]["period_style"], "")
        self.assertEqual(cells["2026-11-09"]["period_tip"], "")

    def test_page_markup(self):
        make_period("Каникулы", date(2026, 11, 2), date(2026, 11, 6))
        response = self.get()

        self.assertContains(response, "has-period")
        self.assertContains(response, 'style="--period-bg:')
        self.assertContains(response, 'title="Период: Каникулы"')

    def test_group_period_needs_the_group(self):
        make_period("Практика П-1", date(2026, 11, 2), date(2026, 11, 6),
                    groups=[self.group])

        general = self.cells(self.get())
        chosen = self.cells(self.get(group=self.group.pk))

        self.assertEqual(general["2026-11-03"]["period_style"], "")
        self.assertIn("--period-bg", chosen["2026-11-03"]["period_style"])

    def test_student_sees_the_own_group_by_default(self):
        make_period("Практика П-1", date(2026, 11, 2), date(2026, 11, 6),
                    groups=[self.group])
        set_group(self.user, self.group)

        cells = self.cells(self.get(self.user))

        self.assertIn("--period-bg", cells["2026-11-03"]["period_style"])

    def test_student_can_switch_to_the_common_calendar(self):
        make_period("Практика П-1", date(2026, 11, 2), date(2026, 11, 6),
                    groups=[self.group])
        set_group(self.user, self.group)

        response = self.get(self.user, group="")

        self.assertEqual(
            self.cells(response)["2026-11-03"]["period_style"], ""
        )
        self.assertIsNone(response.context["selected_group"])

    def test_other_groups_periods_are_not_shown(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01", group_course=self.course, shift=self.shift
        )
        make_period("Практика Б", date(2026, 11, 2), date(2026, 11, 6),
                    groups=[other])

        cells = self.cells(self.get(group=self.group.pk))

        self.assertEqual(cells["2026-11-03"]["period_style"], "")

    def test_bad_group_value_is_ignored(self):
        for value in ("abc", "99999", "-1"):
            response = self.get(group=value)

            self.assertEqual(response.status_code, 200)
            self.assertIsNone(response.context["selected_group"])

    def test_overlapping_periods_split_the_cell(self):
        make_period("Практика", date(2026, 11, 2), date(2026, 11, 13))
        make_period("Сессия", date(2026, 11, 9), date(2026, 11, 20),
                    color="#2f9e5b")
        cells = self.cells(self.get())

        self.assertNotIn("linear-gradient", cells["2026-11-03"]["period_style"])
        self.assertIn("linear-gradient", cells["2026-11-10"]["period_style"])
        self.assertEqual(
            cells["2026-11-10"]["period_tip"], "Периоды: Практика; Сессия"
        )

    def test_period_tip_keeps_holiday_and_duty_text(self):
        from .models import Calendar

        Calendar.objects.create(
            date=date(2026, 11, 4), weekday=3, is_holiday=True,
            holiday_name="День единства",
        )
        make_period("Каникулы", date(2026, 11, 2), date(2026, 11, 6))
        cells = self.cells(self.get())

        self.assertEqual(
            cells["2026-11-04"]["period_tip"],
            "Период: Каникулы · День единства",
        )

    def test_today_keeps_its_marker_over_the_fill(self):
        make_period("Практика", MONDAY - timedelta(days=3),
                    MONDAY + timedelta(days=3))
        response = self.get(month=10)

        self.assertContains(response, "is-today has-period")

    def test_legend_lists_only_periods_of_the_shown_month(self):
        make_period("Каникулы", date(2026, 11, 2), date(2026, 11, 6))
        make_period("Практика", date(2026, 12, 7), date(2026, 12, 18))

        november = self.get()
        december = self.get(month=12)

        self.assertEqual(
            [i["name"] for i in november.context["period_legend"]],
            ["Каникулы"],
        )
        self.assertContains(november, "legend-box is-period")
        self.assertEqual(
            [i["name"] for i in december.context["period_legend"]],
            ["Практика"],
        )

    def test_legend_without_periods_has_only_the_base_items(self):
        response = self.get()

        self.assertEqual(response.context["period_legend"], [])
        self.assertNotContains(response, "legend-box is-period")

    def test_color_only_period_is_painted_too(self):
        make_period("Семестр", date(2026, 11, 2), date(2026, 11, 6),
                    effect=PERIOD_NONE)

        self.assertIn(
            "--period-bg",
            self.cells(self.get())["2026-11-03"]["period_style"],
        )

    def test_group_selector_and_preserved_links(self):
        response = self.get(group=self.group.pk)
        html = response.content.decode()

        self.assertIn('id="calendar-group"', html)
        self.assertIn("Общий календарь", html)
        self.assertIn(f'value="{self.group.pk}" selected', html)
        self.assertIn(f"group={self.group.pk}", html)
        self.assertIn(f"month=12&amp;group={self.group.pk}", html)

    def test_day_links_go_to_the_chosen_group(self):
        cells = self.cells(self.get(group=self.group.pk))

        self.assertTrue(
            cells["2026-11-03"]["url"].startswith(
                reverse("group_schedule", args=[self.group.pk])
            )
        )
        self.assertIn("date=2026-11-03", cells["2026-11-03"]["url"])

    def test_day_links_without_choice_are_unchanged(self):
        cells = self.cells(self.get())

        self.assertTrue(
            cells["2026-11-03"]["url"].startswith(reverse("groups"))
        )


class YearCalendarTests(BaseTestCase):
    def get(self, **params):
        self.client.force_login(self.admin)

        with fake_today(MONDAY):
            return self.client.get(
                reverse("calendar_year"), {"year": 2026, **params}
            )

    def test_year_is_painted_with_tips_and_legend(self):
        make_period("Каникулы", date(2026, 12, 28), date(2027, 1, 10))
        make_period("Практика", date(2026, 11, 2), date(2026, 11, 27),
                    groups=[self.group])
        response = self.get()

        self.assertContains(response, "mini-cell")
        self.assertContains(response, 'title="Период: Каникулы"')
        self.assertEqual(
            [i["name"] for i in response.context["period_legend"]],
            ["Каникулы"],
        )

        chosen = self.get(group=self.group.pk)

        self.assertEqual(
            [i["name"] for i in chosen.context["period_legend"]],
            ["Практика", "Каникулы"],
        )

    def test_year_period_only_inside_this_year(self):
        make_period("Каникулы", date(2026, 12, 28), date(2027, 1, 10))
        months = self.get().context["months"]
        painted = [
            cell["number"] for week in months[0]["weeks"] for cell in week
            if cell and cell["period_style"]
        ]

        self.assertEqual(painted, [])

        december = [
            cell["number"] for week in months[11]["weeks"] for cell in week
            if cell and cell["period_style"]
        ]

        self.assertEqual(december, [28, 29, 30, 31])

    def test_year_navigation_keeps_the_group(self):
        html = self.get(group=self.group.pk).content.decode()

        self.assertIn(f"?year=2025&amp;group={self.group.pk}", html)
        self.assertIn(f"?year=2027&amp;group={self.group.pk}", html)
        self.assertIn(
            f"month=10&amp;group={self.group.pk}", html
        )

    def test_selector_form_posts_the_year(self):
        html = self.get().content.decode()

        self.assertIn('name="year" value="2026"', html)
        self.assertIn('id="calendar-group"', html)

    def test_query_count_stays_small(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        make_period("Каникулы", date(2026, 12, 28), date(2027, 1, 10))
        self.client.force_login(self.admin)

        # Вход (сессия, last_login) в счёт не идёт: считаем только страницу
        with CaptureQueriesContext(connection) as ctx:
            with fake_today(MONDAY):
                self.client.get(reverse("calendar_year"), {"year": 2026})

        self.assertLess(len(ctx), 14)
