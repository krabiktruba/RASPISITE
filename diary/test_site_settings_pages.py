"""Настройки и сверка, архив выпускников, срок правки оценок (раунд 85)."""

from datetime import date, timedelta

from django.urls import reverse
from schedule import archive, elevator, moves, reconcile, score_scale, site_settings
from schedule.models import (
    AcademicYear,
    ActionLog,
    BreakHours,
    Group,
    Period,
    Semester,
    SiteSetting,
    StudyHours,
)

from .models import Mark
from .tests import AFTER, LESSON, GroupBase, make_student, today_is


class SettingsBase(GroupBase):
    def setUp(self):
        super().setUp()
        site_settings.clear_cache()
        self.addCleanup(site_settings.clear_cache)

    def post(self, user=None, **values):
        self.client.force_login(user or self.admin)
        data = {"action": "save"}
        data.update(values)

        return self.client.post(reverse("site_settings"), data)


class SettingsPageTests(SettingsBase):
    def test_guest_is_sent_to_login(self):
        self.assertEqual(self.client.get(reverse("site_settings")).status_code, 302)

    def test_only_the_admin_opens_it(self):
        for user in (self.teacher_user, self.anna):
            self.client.force_login(user)

            self.assertEqual(
                self.client.get(reverse("site_settings")).status_code, 403
            )
            self.assertEqual(
                self.client.post(reverse("site_settings"), {"archive_years": "9"}).status_code,
                403,
            )

        self.assertEqual(SiteSetting.objects.count(), 0)

    def test_the_page_shows_every_setting_with_its_default(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("site_settings"))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "site_settings.html")

        for definition in site_settings.DEFINITIONS:
            self.assertContains(response, f'name="{definition.key}"')
            self.assertContains(response, definition.label)

    def test_saving_stores_only_what_differs(self):
        response = self.post(move_window_days="30", archive_years="5", mark_edit_days="")

        self.assertRedirects(
            response, reverse("site_settings"), fetch_redirect_response=False
        )
        self.assertEqual(
            dict(SiteSetting.objects.values_list("key", "value")),
            {"move_window_days": 30},
        )
        self.assertEqual(site_settings.get("move_window_days"), 30)
        self.assertEqual(site_settings.get("archive_years"), 5)

    def test_who_and_when_are_kept(self):
        self.post(move_window_days="30")

        row = SiteSetting.objects.get(key="move_window_days")

        self.assertTrue(row.updated_by)

    def test_clearing_a_field_returns_the_standard(self):
        self.post(move_window_days="30")
        self.post(move_window_days="")

        self.assertEqual(SiteSetting.objects.count(), 0)
        self.assertEqual(site_settings.get("move_window_days"), 14)

    def test_reset_everything(self):
        self.post(move_window_days="30", archive_years="9")
        self.client.post(reverse("site_settings"), {"action": "reset"})

        self.assertEqual(SiteSetting.objects.count(), 0)

    def test_a_bad_value_saves_nothing_and_is_shown(self):
        response = self.post(move_window_days="30", archive_years="0")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "От 1 до 75")
        self.assertContains(response, 'value="30"')
        self.assertEqual(SiteSetting.objects.count(), 0)

    def test_bounds_that_do_not_decrease_are_refused(self):
        response = self.post(five_5_from="60", five_4_from="70", five_3_from="50")

        self.assertContains(response, "Границы должны убывать")
        self.assertEqual(SiteSetting.objects.count(), 0)

    def test_a_change_goes_to_the_action_log(self):
        self.post(move_window_days="30")

        self.assertTrue(
            ActionLog.objects.filter(summary__contains="Настройки сайта").exists()
        )

    def test_no_change_no_log(self):
        self.post(move_window_days="")

        self.assertFalse(
            ActionLog.objects.filter(summary__contains="Настройки сайта").exists()
        )

    def test_the_workshop_links_to_the_pages(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("workshop"))

        self.assertContains(response, reverse("site_settings"))
        self.assertContains(response, reverse("graduate_archive"))


class SettingsAreUsedTests(SettingsBase):
    def test_grade_bounds_change_the_five_point_scale(self):
        self.assertEqual(score_scale.five_point(86), 4)

        self.post(five_5_from="85", five_4_from="65", five_3_from="45")

        self.assertEqual(score_scale.five_point(86), 5)
        self.assertEqual(score_scale.five_point(46), 3)

    def test_the_move_window_follows_the_setting(self):
        today = date(2026, 10, 19)
        far = today + timedelta(days=20)

        self.assertTrue(moves.click_window_error(far, today))

        self.post(move_window_days="30")

        self.assertEqual(moves.click_window_error(far, today), "")
        self.assertIn("30", moves.click_window_error(today + timedelta(days=31), today))
        self.assertEqual(moves.window_end(today), today + timedelta(days=30))


class MarkEditWindowTests(SettingsBase):
    def attempt(self, user, today=AFTER):
        return self.save(user, {self.anna: "80"}, today=today)

    def test_without_a_limit_a_teacher_may_edit_later(self):
        self.attempt(self.teacher_user)

        self.assertEqual(Mark.objects.filter(student=self.anna).count(), 1)

    def test_after_the_window_a_teacher_is_refused(self):
        self.post(mark_edit_days="3")
        response = self.attempt(self.teacher_user, today=LESSON + timedelta(days=10))

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Mark.objects.count(), 0)

    def test_inside_the_window_a_teacher_may_edit(self):
        self.post(mark_edit_days="3")
        self.attempt(self.teacher_user, today=LESSON + timedelta(days=3))

        self.assertEqual(Mark.objects.filter(student=self.anna).count(), 1)

    def test_the_admin_may_edit_after_the_window(self):
        self.post(mark_edit_days="3")
        self.attempt(self.admin, today=LESSON + timedelta(days=30))

        self.assertEqual(Mark.objects.filter(student=self.anna).count(), 1)

    def test_the_column_says_why_it_is_closed(self):
        self.post(mark_edit_days="3")
        response = self.open_group(
            self.teacher_user, today=LESSON + timedelta(days=10)
        )

        self.assertContains(response, "срок вышел")

    def test_the_admin_does_not_see_the_label(self):
        self.post(mark_edit_days="3")
        response = self.open_group(self.admin, today=LESSON + timedelta(days=10))

        self.assertNotContains(response, "срок вышел")


class ReconcileTests(SettingsBase):
    def levels(self, today=date(2026, 10, 19)):
        return {item["title"]: item["level"] for item in reconcile.run(today)}

    def test_an_empty_calendar_is_a_problem(self):
        levels = self.levels()

        self.assertEqual(levels["Учебный год"], reconcile.PROBLEM)

    def test_a_filled_calendar_is_ok(self):
        AcademicYear.objects.create(
            start_date=date(2026, 9, 1), end_date=date(2027, 6, 30)
        )
        Semester.objects.create(
            semester_number=1, start_date=date(2026, 9, 1), end_date=date(2026, 12, 25)
        )
        Semester.objects.create(
            semester_number=2, start_date=date(2027, 1, 12), end_date=date(2027, 6, 30)
        )
        Period.objects.create(
            name="Каникулы", start_date=date(2026, 10, 26), end_date=date(2026, 11, 1)
        )
        levels = self.levels()

        self.assertEqual(levels["Учебный год"], reconcile.OK)
        self.assertEqual(levels["Семестры"], reconcile.OK)
        self.assertEqual(levels["Каникулы, практика, сессия"], reconcile.OK)

    def test_one_semester_is_a_warning(self):
        AcademicYear.objects.create(
            start_date=date(2026, 9, 1), end_date=date(2027, 6, 30)
        )
        Semester.objects.create(
            semester_number=1, start_date=date(2026, 9, 1), end_date=date(2026, 12, 25)
        )

        self.assertEqual(self.levels()["Семестры"], reconcile.WARN)

    def test_bells(self):
        shift = self.group.shift
        title = f"Звонки, смена {shift.shift_id}"

        self.assertEqual(self.levels()[title], reconcile.WARN)

        for number in range(1, 5):
            StudyHours.objects.create(
                shift=shift, pair_number=number,
                pair_start_time=f"{7 + number}:00", pair_end_time=f"{7 + number}:45",
            )

        for number in range(1, 4):
            BreakHours.objects.create(
                shift=shift, break_number=number,
                break_start_time=f"{7 + number}:45", break_end_time=f"{8 + number}:00",
            )

        self.assertEqual(self.levels()[title], reconcile.OK)

    def test_a_group_name_off_the_pattern_is_reported(self):
        Group.objects.create(
            group_tag=self.faculty,
            group_name="Кружок", group_course=self.group.group_course,
            shift=self.group.shift,
        )
        items = {item["title"]: item for item in reconcile.run(date(2026, 10, 19))}

        self.assertEqual(items["Названия групп"]["level"], reconcile.WARN)
        self.assertIn("Кружок", items["Названия групп"]["text"])

    def test_graduated_groups_are_not_reported(self):
        Group.objects.create(
            group_tag=self.faculty,
            group_name="ПО-407 (вып. 2026)", group_course=self.group.group_course,
            shift=self.group.shift,
        )

        texts = " ".join(item["text"] for item in reconcile.run(date(2026, 10, 19)))

        self.assertNotIn("вып.", texts)

    def test_students_without_a_group(self):
        student = make_student("nogroup", "Без", "Группы", None)

        self.assertEqual(student.profile.group, None)
        self.assertEqual(self.levels()["Студенты без группы"], reconcile.WARN)

    def test_changed_settings_are_listed(self):
        self.post(archive_years="9")
        items = {item["title"]: item for item in reconcile.run(date(2026, 10, 19))}

        self.assertIn("9", items["Настройки"]["text"])

    def test_the_summary_counts(self):
        counts = reconcile.counts(reconcile.run(date(2026, 10, 19)))

        self.assertGreaterEqual(counts[reconcile.PROBLEM], 1)

    def test_the_page_shows_the_check(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("site_settings"))

        self.assertContains(response, "Учебный год")
        self.assertContains(response, "recon-problem")


class ArchiveTests(SettingsBase):
    def graduate(self, name, year):
        return Group.objects.create(
            group_tag=self.faculty,
            group_name=elevator.graduated_name(name, year),
            group_course=self.group.group_course, shift=self.group.shift,
        )

    def test_only_graduated_groups_are_listed(self):
        graduated = self.graduate("ПО-407", 2020)
        rows = archive.rows(date(2026, 10, 19))

        self.assertEqual([row["group"] for row in rows], [graduated])

    def test_students_are_counted_and_the_term_is_computed(self):
        graduated = self.graduate("ПО-407", 2020)
        make_student("old1", "Старый", "Один", graduated)
        make_student("old2", "Старый", "Два", graduated)
        row = archive.rows(date(2026, 10, 19))[0]

        self.assertEqual(row["students"], 2)
        self.assertEqual(row["year"], 2020)
        self.assertEqual(row["keep_until"], 2025)
        self.assertTrue(row["expired"])

    def test_a_recent_graduate_is_kept(self):
        self.graduate("ПО-407", 2026)

        self.assertFalse(archive.rows(date(2026, 10, 19))[0]["expired"])

    def test_the_term_follows_the_setting(self):
        self.graduate("ПО-407", 2020)
        self.post(archive_years="10")

        self.assertFalse(archive.rows(date(2026, 10, 19))[0]["expired"])

    def test_the_last_year_of_the_term_is_still_kept(self):
        self.graduate("ПО-407", 2021)

        self.assertFalse(archive.rows(date(2026, 12, 31))[0]["expired"])
        self.assertTrue(archive.rows(date(2027, 1, 1))[0]["expired"])

    def test_newest_first(self):
        self.graduate("ПО-407", 2020)
        self.graduate("ПО-307", 2024)

        self.assertEqual(
            [row["year"] for row in archive.rows(date(2026, 10, 19))], [2024, 2020]
        )

    def test_the_page(self):
        self.graduate("ПО-407", 2020)
        self.client.force_login(self.admin)

        with today_is(date(2026, 10, 19)):
            response = self.client.get(reverse("graduate_archive"))

        self.assertContains(response, "ПО-407 (вып. 2020)")
        self.assertContains(response, "вышел")

    def test_the_empty_page(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("graduate_archive"))

        self.assertContains(response, "Выпущенных групп пока нет")

    def test_only_the_admin_opens_it(self):
        self.client.force_login(self.teacher_user)

        self.assertEqual(self.client.get(reverse("graduate_archive")).status_code, 403)

    def test_the_names_the_elevator_writes_are_read_back(self):
        name = elevator.graduated_name("ПО-407", 2027)

        self.assertEqual(archive.graduated_year(name), 2027)


class NavigationTests(SettingsBase):
    def test_the_pages_belong_to_the_admin_zone(self):
        from schedule.context import BACK_PARENTS, zone_of

        for name in ("site_settings", "graduate_archive"):
            self.assertEqual(zone_of(name)[0], "admin")
            self.assertEqual(BACK_PARENTS[name]({}), reverse("workshop"))
