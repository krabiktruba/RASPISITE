"""Журнал действий (раунд 49)."""

from datetime import date, timedelta
from io import StringIO
from unittest import mock

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.urls import reverse
from django.utils import timezone

from diary.models import Mark

from . import actionlog
from .actionlog import KEEP_DAYS, acting_as
from .models import (
    LOG_AREA_CHOICES,
    ActionLog,
    Calendar,
    Day,
    Group,
    GroupTag,
    Pair,
    Profile,
    ScheduleChange,
    Weekday,
)
from .tests import BaseTestCase, fake_today, tag_code

MONDAY = date(2026, 10, 19)


class RecordingTests(BaseTestCase):
    def make_group(self, name="Б-01"):
        return Group.objects.create(
            group_tag=self.faculty,
            group_name=name, group_course=self.course, shift=self.shift
        )

    def test_nothing_is_logged_without_an_acting_user(self):
        self.make_group()

        self.assertEqual(ActionLog.objects.count(), 0)

    def test_create_update_delete_of_a_group(self):
        with acting_as(self.admin):
            group = self.make_group()
            group.room = "101"
            group.save()
            group.save()  # без изменений — в журнал не попадает
            group.delete()

        create, update, delete = ActionLog.objects.order_by("pk")

        self.assertEqual(create.action, "create")
        self.assertEqual(create.area, "people")
        self.assertEqual(create.actor, self.admin)
        self.assertEqual(create.actor_name, "admin2")
        self.assertEqual(create.group_name, "Б-01")
        self.assertIn("«Б-01»", create.summary)

        self.assertEqual(update.action, "update")
        self.assertEqual(
            update.changes, [{"f": "Кабинет группы", "o": "", "n": "101"}]
        )

        # Группы уже нет: ссылка не ставится, название остаётся текстом
        self.assertEqual(delete.action, "delete")
        self.assertIsNone(delete.group)
        self.assertEqual(delete.group_name, "Б-01")

    def test_deleting_a_group_is_one_row_not_a_hundred(self):
        with acting_as(self.admin):
            self.group.delete()

        rows = list(ActionLog.objects.all())

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].action, "delete")
        self.assertEqual(rows[0].object_type, "Group")

    def test_queryset_delete_logs_every_object(self):
        with acting_as(self.admin):
            Day.objects.filter(group=self.group).delete()

        row = ActionLog.objects.get()

        self.assertEqual(row.area, "schedule")
        self.assertEqual(row.group, self.group)
        self.assertIn("Понедельник", row.summary)

    def test_login_timestamp_is_not_logged(self):
        with acting_as(self.admin):
            self.user.save(update_fields=["last_login"])

        self.assertEqual(ActionLog.objects.count(), 0)

    def test_password_is_never_written_to_the_log(self):
        with acting_as(self.admin):
            self.user.set_password("Another-pass-98765")
            self.user.save()

        row = ActionLog.objects.get()
        text = str(row.changes) + row.summary

        self.assertEqual(row.area, "accounts")
        self.assertEqual(
            row.changes, [{"f": "Пароль", "o": "", "n": "изменён"}]
        )
        self.assertNotIn("pbkdf2", text)
        self.assertNotIn("Another-pass", text)

    def test_role_gets_the_group_of_the_student(self):
        with acting_as(self.admin):
            Profile.objects.create(
                user=self.user, role="student", group=self.group
            )

        row = ActionLog.objects.get()

        self.assertEqual(row.group, self.group)
        self.assertEqual(row.area, "accounts")

    def test_mark_is_logged_with_group_date_and_old_value(self):
        Profile.objects.create(
            user=self.user, role="student", group=self.group
        )

        with acting_as(self.admin):
            mark = Mark.objects.create(
                student=self.user, pair=self.pair, lesson_date=MONDAY,
                pair_number=1, kind="score", score=4,
            )
            mark.score = 5
            mark.save()

        created, updated = ActionLog.objects.order_by("pk")

        self.assertEqual(created.area, "diary")
        self.assertEqual(created.group, self.group)
        self.assertEqual(created.on_date, MONDAY)
        self.assertEqual(
            updated.changes, [{"f": "Балл", "o": "4", "n": "5"}]
        )

    def test_calendar_rows_made_by_the_site_are_skipped(self):
        with acting_as(self.admin):
            day = Calendar.objects.create(
                date=MONDAY, weekday=Weekday.objects.get(pk=1)
            )

            self.assertEqual(ActionLog.objects.count(), 0)

            day.is_holiday = True
            day.holiday_name = "Праздник"
            day.save()

        row = ActionLog.objects.get()

        self.assertEqual(row.area, "calendar")
        self.assertEqual(row.on_date, MONDAY)
        self.assertEqual(len(row.changes), 2)

    def test_attaching_pair_to_groups_is_logged(self):
        other = self.make_group()

        with acting_as(self.admin):
            self.pair.groups.set([other])

        summaries = set(ActionLog.objects.values_list("summary", flat=True))

        self.assertEqual(
            summaries,
            {
                "Добавлено: привязка предмета к группе «Математика → Б-01»",
                "Удалено: привязка предмета к группе «Математика → А-01»",
            },
        )

    def test_unknown_models_are_not_logged(self):
        with acting_as(self.admin):
            Pair.objects.count()
            self.course.save()

        self.assertEqual(ActionLog.objects.count(), 0)

    def test_too_many_rows_are_folded_into_one(self):
        with mock.patch.object(actionlog, "MAX_PER_REQUEST", 3), \
                acting_as(self.admin):
            for number in range(5):
                GroupTag.objects.create(code=tag_code(f"Тег {number}"), tag_name=f"Тег {number}")

        rows = list(ActionLog.objects.order_by("pk"))

        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[-1].area, "system")
        self.assertIn("Ещё 2", rows[-1].summary)

    def test_log_failure_does_not_break_the_action(self):
        with acting_as(self.admin), mock.patch.object(
            ActionLog.objects, "create", side_effect=DatabaseError
        ), self.assertLogs(actionlog.logger, "ERROR"):
            group = self.make_group()

        self.assertTrue(Group.objects.filter(pk=group.pk).exists())
        self.assertEqual(ActionLog.objects.count(), 0)

    def test_every_area_has_a_label(self):
        areas = {value for value, _label in LOG_AREA_CHOICES}

        for spec in actionlog.SPECS.values():
            self.assertIn(spec.area, areas)


class RecordingThroughViewsTests(BaseTestCase):
    """Запрос администратора записывается через middleware."""

    def setUp(self):
        self.client.force_login(self.admin)

    def test_group_editor_logs_each_changed_cell(self):
        url = reverse("group_edit", args=[self.group.pk])

        self.client.post(url, {
            "cell_1_1": self.pair.pk, "room_1_1": "205",
            "cell_2_3": self.pair.pk,
        })
        # Правило нагрузки, созданное автоматически, пишется отдельной строкой
        cells = ActionLog.objects.exclude(object_type="LoadRule")
        rows = list(cells.order_by("pk"))

        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row.group == self.group for row in rows))
        self.assertTrue(all(row.actor == self.admin for row in rows))
        self.assertIn(
            {"f": "Кабинет", "o": "", "n": "205"}, rows[0].changes
        )
        self.assertEqual(rows[1].action, "create")

        ActionLog.objects.all().delete()
        self.client.post(url, {})

        self.assertEqual(
            list(
                ActionLog.objects.exclude(object_type="LoadRule")
                .values_list("action", flat=True)
            ),
            ["delete", "delete"],
        )

    def test_one_off_change_gets_group_and_lesson_date(self):
        with fake_today(MONDAY):
            self.client.post(
                reverse("group_change", args=[self.group.pk]),
                {"kind": "cancel", "date": "2026-10-19", "number": 1},
            )
        row = ActionLog.objects.get(area="changes")

        self.assertEqual(row.group, self.group)
        self.assertEqual(row.on_date, MONDAY)
        self.assertEqual(row.actor_name, "admin2")
        self.assertTrue(ScheduleChange.objects.exists())

    def test_workshop_tag_is_logged_as_reference(self):
        self.client.post(reverse("workshop"), {
            "action": "add_group_tag", "group_tag-code": "ОЧ",
            "group_tag-tag_name": "Очное",
        })
        row = ActionLog.objects.get()

        self.assertEqual(row.area, "reference")
        self.assertEqual(row.actor, self.admin)

    def test_anonymous_requests_are_not_logged(self):
        self.client.logout()
        self.client.post(reverse("workshop"), {
            "action": "add_group_tag", "group_tag-code": "ОЧ",
            "group_tag-tag_name": "Очное",
        })

        self.assertEqual(ActionLog.objects.count(), 0)


class LogPageTests(BaseTestCase):
    def setUp(self):
        self.client.force_login(self.admin)
        self.other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01", group_course=self.course, shift=self.shift
        )
        now = timezone.now()

        self.rows = [
            ActionLog.objects.create(
                created_at=now - timedelta(days=days), actor=actor,
                actor_name=name, area=area, action=action,
                summary=summary, group=group,
                group_name=group.group_name if group else "",
                changes=[{"f": "Кабинет", "o": "1", "n": "2"}],
            )
            for days, actor, name, area, action, summary, group in (
                (0, self.admin, "admin2", "schedule", "update",
                 "Изменено: пара в расписании «Алгебра»", self.group),
                (3, self.admin, "admin2", "reference", "create",
                 "Добавлено: тег групп «Очное»", None),
                (10, self.user, "student", "diary", "delete",
                 "Удалено: оценка «Иванов»", self.other),
            )
        ]

    def get(self, **params):
        return self.client.get(reverse("action_log"), params)

    def summaries(self, response):
        return [row.summary for row in response.context["rows"]]

    def test_only_admin_sees_the_page(self):
        self.client.force_login(self.user)
        self.assertEqual(self.get().status_code, 403)

        self.client.logout()
        self.assertEqual(self.get().status_code, 302)

    def test_rows_are_newest_first_with_old_and_new_values(self):
        response = self.get()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self.summaries(response), [row.summary for row in self.rows]
        )
        self.assertContains(response, "<del>1</del>")
        self.assertContains(response, "<ins>2</ins>")
        self.assertContains(response, "Кабинет:")

    def test_filters(self):
        cases = (
            ({"area": "diary"}, ["Удалено: оценка «Иванов»"]),
            ({"action": "create"}, ["Добавлено: тег групп «Очное»"]),
            ({"user": "student"}, ["Удалено: оценка «Иванов»"]),
            ({"group": self.group.pk},
             ["Изменено: пара в расписании «Алгебра»"]),
            ({"q": "очное"}, ["Добавлено: тег групп «Очное»"]),
        )

        for params, expected in cases:
            self.assertEqual(
                self.summaries(self.get(**params)), expected, params
            )

    def test_date_filter_uses_the_date_of_the_action(self):
        today = timezone.localdate()
        response = self.get(
            **{"from": (today - timedelta(days=5)).isoformat()}
        )

        self.assertEqual(len(self.summaries(response)), 2)

        response = self.get(**{
            "from": (today - timedelta(days=5)).isoformat(),
            "to": (today - timedelta(days=1)).isoformat(),
        })

        self.assertEqual(
            self.summaries(response), ["Добавлено: тег групп «Очное»"]
        )

    def test_reversed_dates_are_swapped(self):
        today = timezone.localdate()
        response = self.get(**{
            "from": today.isoformat(),
            "to": (today - timedelta(days=5)).isoformat(),
        })

        self.assertEqual(len(self.summaries(response)), 2)

    def test_garbage_in_filters_is_ignored(self):
        response = self.get(
            area="drop table", action="x", user="nobody", group="abc",
            **{"from": "yesterday", "to": "32.13.2026"},
        )

        self.assertEqual(len(self.summaries(response)), 3)
        self.assertFalse(response.context["has_filters"])

    def test_empty_result_says_so(self):
        response = self.get(q="такого нет")

        self.assertContains(response, "По этим условиям записей нет.")

    def test_pages_keep_filters(self):
        ActionLog.objects.bulk_create(
            ActionLog(
                actor_name="admin2", area="schedule", action="update",
                summary=f"Запись {number}",
            )
            for number in range(60)
        )
        response = self.get(area="schedule", page=2)

        self.assertEqual(response.context["page_obj"].number, 2)
        self.assertEqual(len(response.context["rows"]), 11)
        self.assertContains(response, "?area=schedule&amp;page=1")

    def test_group_link_and_deleted_group_name(self):
        ActionLog.objects.create(
            actor_name="admin2", area="people", action="delete",
            summary="Удалено: группа «В-01»", group_name="В-01",
        )
        response = self.get()

        self.assertContains(
            response, reverse("group_card", args=[self.group.pk])
        )
        self.assertContains(response, "В-01")
        self.assertContains(response, "(нет в базе)")

    def test_menu_link_is_for_admin_only(self):
        self.assertContains(
            self.client.get(reverse("groups")), reverse("action_log")
        )

        self.client.force_login(self.user)

        self.assertNotContains(
            self.client.get(reverse("groups")), reverse("action_log")
        )


class RetentionTests(BaseTestCase):
    def make(self, days):
        return ActionLog.objects.create(
            created_at=timezone.now() - timedelta(days=days),
            actor_name="admin2", area="system", action="other",
            summary=f"{days} дн. назад",
        )

    def test_two_years_are_kept(self):
        self.assertEqual(KEEP_DAYS, 730)

    def test_command_removes_only_old_rows(self):
        self.make(800)
        fresh = self.make(100)
        out = StringIO()

        call_command("prune_action_log", stdout=out)

        self.assertEqual(list(ActionLog.objects.all()), [fresh])
        self.assertIn("Удалено записей старше 730 дн.: 1", out.getvalue())

    def test_days_option_and_validation(self):
        self.make(40)
        self.make(10)

        call_command("prune_action_log", "--days", "30", stdout=StringIO())

        self.assertEqual(ActionLog.objects.count(), 1)

        with self.assertRaises(CommandError):
            call_command("prune_action_log", "--days", "0")


class ModelRulesTests(BaseTestCase):
    def test_area_and_action_are_checked_by_the_database(self):
        for field, value in (("area", "everything"), ("action", "explode")):
            data = {
                "area": "system", "action": "other", "summary": "x",
                field: value,
            }
            row = ActionLog(**data)

            with self.assertRaises(ValidationError):
                for constraint in ActionLog._meta.constraints:
                    constraint.validate(ActionLog, row)

    def test_deleting_the_actor_keeps_the_row_readable(self):
        row = ActionLog.objects.create(
            actor=self.user, actor_name="student", area="system",
            action="other", summary="x",
        )

        self.user.delete()
        row.refresh_from_db()

        self.assertIsNone(row.actor)
        self.assertEqual(row.actor_name, "student")
