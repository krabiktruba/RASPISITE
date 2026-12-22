"""Учебный год и периоды (раунд 51)."""

import colorsys
from datetime import date

from django.urls import reverse

from . import palette, periods
from .actionlog import acting_as
from .forms import AcademicYearForm, PeriodForm
from .models import (
    LOG_AREA_CALENDAR,
    PERIOD_HIDES,
    PERIOD_NONE,
    PERIOD_SESSION,
    AcademicYear,
    ActionLog,
    Group,
    Period,
    Semester,
)
from .tests import BaseTestCase
from .workshop_edit import delete_warning, item_label


def lightness(color):
    red, green, blue = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))

    return colorsys.rgb_to_hls(red, green, blue)[1]


class PaletteTests(BaseTestCase):
    def test_lightness_is_fixed_whatever_the_admin_picks(self):
        for picked in ("#ff0000", "#00ff00", "#0000ff", "#ffff00",
                       "#fafa00", "#3b9be0", "#e8b923"):
            fixed = palette.fix_color(picked)

            self.assertAlmostEqual(
                lightness(fixed), palette.BASE_LIGHTNESS, delta=0.02,
                msg=picked,
            )

    def test_greys_stay_neutral(self):
        for picked in ("#000000", "#ffffff", "#5b6472", "#808080"):
            fixed = palette.fix_color(picked)

            self.assertEqual(fixed[1:3], fixed[3:5])
            self.assertEqual(fixed[3:5], fixed[5:7])

    def test_fix_is_stable(self):
        once = palette.fix_color("#3b9be0")

        self.assertEqual(palette.fix_color(once), once)

    def test_bad_color_is_rejected(self):
        for bad in ("", "red", "#12", "#12345g", None):
            with self.assertRaises(ValueError):
                palette.fix_color(bad)

    def test_tones_order_from_light_to_dark(self):
        tones = palette.tones("#2f9e5b")

        self.assertGreater(lightness(tones["soft"]), lightness(tones["base"]))
        self.assertGreater(lightness(tones["base"]), lightness(tones["ink"]))

    def test_presets_are_valid_and_unique(self):
        keys = [key for key, _label, _color in palette.PERIOD_PRESETS]

        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(
            [label for _key, label, _color in palette.PERIOD_PRESETS],
            ["Каникулы", "Практика", "Сессия", "Праздник"],
        )

        for _key, _label, color in palette.PERIOD_PRESETS:
            palette.fix_color(color)


class AcademicYearTests(BaseTestCase):
    def form(self, start, end, instance=None):
        return AcademicYearForm(
            {"start_date": start, "end_date": end}, instance=instance
        )

    def test_name_is_built_from_years(self):
        year = AcademicYear(
            start_date=date(2026, 9, 1), end_date=date(2027, 6, 30)
        )

        self.assertEqual(year.name, "2026/27")
        self.assertEqual(str(year), "2026/27")

        year.end_date = date(2026, 12, 31)

        self.assertEqual(year.name, "2026")

    def test_valid_year_is_saved(self):
        form = self.form("2026-09-01", "2027-06-30")

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().name, "2026/27")

    def test_end_must_be_after_start(self):
        for end in ("2026-08-31", "2026-09-01"):
            form = self.form("2026-09-01", end)

            self.assertFalse(form.is_valid())
            self.assertIn("позже начала", str(form.errors))

    def test_year_cannot_be_too_long(self):
        form = self.form("2025-09-01", "2027-06-30")

        self.assertFalse(form.is_valid())
        self.assertIn("не бывает длиннее", str(form.errors))

    def test_years_cannot_overlap_but_may_touch_nothing(self):
        AcademicYear.objects.create(
            start_date=date(2026, 9, 1), end_date=date(2027, 6, 30)
        )
        overlap = self.form("2027-06-30", "2028-06-01")

        self.assertFalse(overlap.is_valid())
        self.assertIn("2026/27", str(overlap.errors))
        self.assertTrue(self.form("2027-09-01", "2028-06-30").is_valid())

    def test_editing_a_year_does_not_clash_with_itself(self):
        year = AcademicYear.objects.create(
            start_date=date(2026, 9, 1), end_date=date(2027, 6, 30)
        )

        self.assertTrue(
            self.form("2026-09-02", "2027-06-29", instance=year).is_valid()
        )

    def test_semesters_of_the_year(self):
        year = AcademicYear.objects.create(
            start_date=date(2026, 9, 1), end_date=date(2027, 6, 30)
        )
        Semester.objects.create(
            semester_number=5, start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 31),
        )
        Semester.objects.create(
            semester_number=6, start_date=date(2027, 1, 12),
            end_date=date(2027, 6, 30),
        )
        Semester.objects.create(
            semester_number=7, start_date=date(2027, 9, 1),
            end_date=date(2027, 12, 31),
        )

        self.assertEqual(
            [item.semester_number for item in year.semesters()], [5, 6]
        )

    def test_year_at_and_current_year(self):
        first = AcademicYear.objects.create(
            start_date=date(2025, 9, 1), end_date=date(2026, 6, 30)
        )
        second = AcademicYear.objects.create(
            start_date=date(2026, 9, 1), end_date=date(2027, 6, 30)
        )

        self.assertEqual(periods.year_at(date(2026, 10, 19)), second)
        self.assertIsNone(periods.year_at(date(2026, 7, 15)))
        # Лето между годами: ближайший будущий
        self.assertEqual(periods.current_year(date(2026, 7, 15)), second)
        # После последнего года: последний прошедший
        self.assertEqual(periods.current_year(date(2030, 1, 1)), second)
        self.assertEqual(periods.current_year(date(2025, 10, 1)), first)

    def test_current_year_without_years(self):
        self.assertIsNone(periods.current_year(date(2026, 10, 19)))


class PeriodFormTests(BaseTestCase):
    def data(self, **extra):
        data = {
            "name": "Практика",
            "color": "#3b9be0",
            "effect": PERIOD_HIDES,
            "start_date": "2026-11-02",
            "end_date": "2026-11-27",
            "description": "",
            "for_all_groups": "on",
        }
        data.update(extra)

        return data

    def test_valid_period_for_the_whole_college(self):
        form = PeriodForm(self.data())

        self.assertTrue(form.is_valid(), form.errors)
        period = form.save()

        self.assertTrue(period.for_all_groups)
        self.assertEqual(period.groups.count(), 0)

    def test_color_is_normalized_on_save(self):
        form = PeriodForm(self.data(color="#ffff00"))

        self.assertTrue(form.is_valid(), form.errors)
        saved = form.save().color

        self.assertEqual(saved, palette.fix_color("#ffff00"))
        self.assertNotEqual(saved, "#ffff00")

    def test_bad_color_is_an_error(self):
        form = PeriodForm(self.data(color="red"))

        self.assertFalse(form.is_valid())
        self.assertIn("color", form.errors)

    def test_name_is_required_and_trimmed(self):
        self.assertFalse(PeriodForm(self.data(name="   ")).is_valid())

        form = PeriodForm(self.data(name="  Весенние   каникулы "))

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().name, "Весенние каникулы")

    def test_dates_are_checked(self):
        form = PeriodForm(self.data(end_date="2026-11-01"))

        self.assertFalse(form.is_valid())
        self.assertIn("раньше начала", str(form.errors))

        one_day = PeriodForm(self.data(end_date="2026-11-02"))

        self.assertTrue(one_day.is_valid(), one_day.errors)

        too_long = PeriodForm(self.data(end_date="2028-01-01"))

        self.assertFalse(too_long.is_valid())
        self.assertIn("не бывает длиннее", str(too_long.errors))

    def test_selected_groups_are_saved(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01", group_course=self.course, shift=self.shift
        )
        data = self.data(groups=[self.group.pk, other.pk])
        del data["for_all_groups"]
        form = PeriodForm(data)

        self.assertTrue(form.is_valid(), form.errors)
        period = form.save()

        self.assertFalse(period.for_all_groups)
        self.assertEqual(set(period.groups.all()), {self.group, other})

    def test_not_everyone_and_no_groups_is_an_error(self):
        data = self.data()
        del data["for_all_groups"]
        form = PeriodForm(data)

        self.assertFalse(form.is_valid())
        self.assertIn("groups", form.errors)

    def test_whole_college_drops_the_groups(self):
        form = PeriodForm(self.data(groups=[self.group.pk]))

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().groups.count(), 0)

    def test_description_is_cleaned(self):
        form = PeriodForm(self.data(description="  Приказ   № 5 \n"))

        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().description, "Приказ № 5")

        long = PeriodForm(self.data(description="я" * 301))

        self.assertFalse(long.is_valid())

    def test_unknown_effect_is_rejected(self):
        self.assertFalse(PeriodForm(self.data(effect="boom")).is_valid())


class PeriodQueryTests(BaseTestCase):
    def setUp(self):
        self.other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01", group_course=self.course, shift=self.shift
        )
        self.breaks = Period.objects.create(
            name="Каникулы", effect=PERIOD_HIDES,
            start_date=date(2026, 12, 28), end_date=date(2027, 1, 10),
        )
        self.practice = Period.objects.create(
            name="Практика", effect=PERIOD_HIDES, for_all_groups=False,
            start_date=date(2026, 11, 2), end_date=date(2026, 11, 27),
        )
        self.practice.groups.add(self.group)
        self.session = Period.objects.create(
            name="Сессия", effect=PERIOD_SESSION,
            start_date=date(2026, 12, 14), end_date=date(2026, 12, 26),
        )
        self.color_only = Period.objects.create(
            name="Семестр", effect=PERIOD_NONE,
            start_date=date(2026, 9, 1), end_date=date(2026, 12, 26),
        )

    def names(self, items):
        return [item.name for item in items]

    def test_without_group_only_common_periods(self):
        found = periods.periods_on(date(2026, 11, 10))

        self.assertEqual(self.names(found), ["Семестр"])

    def test_group_sees_its_own_and_common_periods(self):
        found = periods.periods_on(date(2026, 11, 10), self.group)

        self.assertEqual(self.names(found), ["Семестр", "Практика"])
        self.assertEqual(
            self.names(periods.periods_on(date(2026, 11, 10), self.other)),
            ["Семестр"],
        )

    def test_group_is_not_duplicated(self):
        self.practice.groups.add(self.other)

        found = periods.periods_between(
            date(2026, 11, 1), date(2026, 11, 30), self.group
        )

        self.assertEqual(self.names(found).count("Практика"), 1)

    def test_range_borders_are_included(self):
        self.assertTrue(periods.periods_on(date(2026, 11, 27), self.group))
        self.assertTrue(periods.periods_on(date(2026, 11, 2), self.group))
        self.assertEqual(
            periods.periods_on(date(2026, 11, 28), self.group), [
                self.color_only
            ],
        )

    def test_hides_lessons_ignores_color_only_periods(self):
        self.assertIsNone(periods.hides_lessons(date(2026, 10, 19)))
        self.assertEqual(
            periods.hides_lessons(date(2026, 11, 10), self.group),
            self.practice,
        )
        self.assertIsNone(periods.hides_lessons(date(2026, 11, 10)))

    def test_session_flag(self):
        self.assertTrue(periods.is_session(date(2026, 12, 15)))
        self.assertFalse(periods.is_session(date(2026, 11, 10)))

    def test_deleting_a_group_keeps_the_period(self):
        self.group.delete()

        self.assertTrue(Period.objects.filter(pk=self.practice.pk).exists())
        self.assertEqual(self.practice.groups.count(), 0)


class WorkshopPeriodPageTests(BaseTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def post(self, action, **fields):
        data = {"action": action, "time_shift": 1, "time_mode": "study"}
        data.update(fields)

        return self.client.post(reverse("workshop"), data, follow=True)

    def test_new_cards_are_on_the_page(self):
        response = self.client.get(reverse("workshop"))
        cards = response.context["cards"]

        self.assertEqual(cards["academic_year"]["title"], "Учебные годы")
        self.assertEqual(cards["period"]["title"], "Периоды")
        self.assertContains(response, "edit=academic_year")
        self.assertContains(response, "edit=period")
        self.assertContains(response, 'value="add_period"')
        self.assertContains(response, 'value="add_academic_year"')

    def test_period_form_has_group_search_and_presets(self):
        response = self.client.get(reverse("workshop"))

        self.assertContains(response, "data-color-presets")
        self.assertContains(response, 'data-color="#5b6472"')
        self.assertContains(response, "Найти группу")
        self.assertContains(response, "А-01")
        self.assertContains(response, "Весь колледж")

    def test_add_academic_year(self):
        response = self.post(
            "add_academic_year",
            **{"academic_year-start_date": "2026-09-01",
               "academic_year-end_date": "2027-06-30"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(AcademicYear.objects.get().name, "2026/27")

    def test_overlapping_year_is_refused_on_the_page(self):
        AcademicYear.objects.create(
            start_date=date(2026, 9, 1), end_date=date(2027, 6, 30)
        )
        response = self.post(
            "add_academic_year",
            **{"academic_year-start_date": "2027-01-01",
               "academic_year-end_date": "2027-12-01"},
        )

        self.assertEqual(AcademicYear.objects.count(), 1)
        self.assertContains(response, "пересекаются")

    def test_add_period_for_selected_groups(self):
        self.post(
            "add_period",
            **{"period-name": "Практика", "period-color": "#3b9be0",
               "period-effect": PERIOD_HIDES,
               "period-start_date": "2026-11-02",
               "period-end_date": "2026-11-27",
               "period-groups": [self.group.pk]},
        )
        period = Period.objects.get()

        self.assertFalse(period.for_all_groups)
        self.assertEqual(list(period.groups.all()), [self.group])

    def test_add_period_for_everyone(self):
        self.post(
            "add_period",
            **{"period-name": "Каникулы", "period-color": "#5b6472",
               "period-effect": PERIOD_HIDES,
               "period-start_date": "2026-12-28",
               "period-end_date": "2027-01-10",
               "period-for_all_groups": "on"},
        )

        self.assertTrue(Period.objects.get().for_all_groups)

    def test_period_without_groups_is_refused_on_the_page(self):
        response = self.post(
            "add_period",
            **{"period-name": "Практика", "period-color": "#3b9be0",
               "period-effect": PERIOD_HIDES,
               "period-start_date": "2026-11-02",
               "period-end_date": "2026-11-27"},
        )

        self.assertEqual(Period.objects.count(), 0)
        self.assertContains(response, "Отметьте группы")

    def test_edit_and_delete_a_period(self):
        period = Period.objects.create(
            name="Практика", start_date=date(2026, 11, 2),
            end_date=date(2026, 11, 27),
        )
        page = self.client.get(
            reverse("workshop") + f"?edit=period&item={period.pk}"
        )

        self.assertContains(page, "Практика")
        self.assertContains(page, 'value="update_item"')

        self.post(
            "update_item", edit="period", item=period.pk,
            **{"period-name": "Производственная практика",
               "period-color": "#3b9be0", "period-effect": PERIOD_HIDES,
               "period-start_date": "2026-11-02",
               "period-end_date": "2026-11-30",
               "period-for_all_groups": "on"},
        )
        period.refresh_from_db()

        self.assertEqual(period.name, "Производственная практика")
        self.assertEqual(period.end_date, date(2026, 11, 30))

        confirm = self.post("delete_item", edit="period", item=period.pk)

        self.assertContains(confirm, "Удалить «Производственная практика")
        self.assertTrue(Period.objects.exists())

        self.post("delete_confirmed", edit="period", item=period.pk)

        self.assertFalse(Period.objects.exists())

    def test_labels_and_warnings(self):
        year = AcademicYear.objects.create(
            start_date=date(2026, 9, 1), end_date=date(2027, 6, 30)
        )
        period = Period.objects.create(
            name="Практика", for_all_groups=False,
            start_date=date(2026, 11, 2), end_date=date(2026, 11, 27),
        )

        self.assertEqual(
            item_label("academic_year", year),
            "2026/27 · 01.09.2026 — 30.06.2027",
        )
        self.assertIn("не весь колледж", item_label("period", period))
        self.assertIn("семестры", delete_warning("academic_year", year))
        self.assertIn("расписание", delete_warning("period", period))

    def test_only_staff_can_open_the_cards(self):
        self.client.force_login(self.user)

        self.assertEqual(
            self.client.post(
                reverse("workshop"), {"action": "add_period"}
            ).status_code,
            403,
        )


class PeriodLogTests(BaseTestCase):
    def test_period_and_year_changes_are_logged(self):
        with acting_as(self.admin):
            year = AcademicYear.objects.create(
                start_date=date(2026, 9, 1), end_date=date(2027, 6, 30)
            )
            period = Period.objects.create(
                name="Практика", start_date=date(2026, 11, 2),
                end_date=date(2026, 11, 27),
            )
            period.name = "Производственная практика"
            period.save()
            year.delete()

        rows = list(ActionLog.objects.order_by("pk"))

        self.assertEqual(
            [(row.action, row.object_type) for row in rows],
            [("create", "AcademicYear"), ("create", "Period"),
             ("update", "Period"), ("delete", "AcademicYear")],
        )
        self.assertTrue(all(r.area == LOG_AREA_CALENDAR for r in rows))
        self.assertEqual(
            rows[2].changes[0],
            {"f": "Название", "o": "Практика",
             "n": "Производственная практика"},
        )
