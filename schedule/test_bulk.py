"""Массовые правки, список правок и откат (раунд 58)."""

from datetime import date, timedelta

from django.contrib.messages import constants as message_levels
from django.contrib.messages import get_messages
from django.urls import reverse

from diary.models import MARK_SCORE, Mark

from .access import set_group
from .models import Calendar, Day, Group, ScheduleChange, TeacherTag, Weekday
from .tests import MONDAY, BaseTestCase, fake_today, make_pair, make_teacher
from .views import bulk_pages

TUESDAY = date(2026, 10, 20)
WEDNESDAY = date(2026, 10, 21)
SUNDAY = date(2026, 10, 25)
NEXT_MONDAY = date(2026, 10, 26)


class BulkBase(BaseTestCase):
    def setUp(self):
        self.client.force_login(self.admin)
        today = fake_today(MONDAY)
        today.start()
        self.addCleanup(today.stop)

        self.petrov = make_teacher("Петров П. П.", "petrov@gmail.com")
        self.physics = make_pair(self.group, self.petrov, "Физика")
        self.add_day(self.group, self.physics, 1, 2)  # пн, пара 2

        self.other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        self.algebra = make_pair(self.other, self.teacher, "Алгебра")
        self.add_day(self.other, self.algebra, 1, 3)  # пн, пара 3, Иванов

    def add_day(self, group, pair, weekday, number):
        return Day.objects.create(
            group=group, pair=pair, pair_number=number,
            weekday=Weekday.objects.get(pk=weekday),
        )

    def calendar(self, day):
        return Calendar.objects.get_or_create(
            date=day, defaults={"weekday": day.isoweekday()}
        )[0]

    def make_change(self, group, pair, number, kind, day=MONDAY, **extra):
        return ScheduleChange.objects.create(
            calendar=self.calendar(day), group=group, pair=pair,
            old_pair_number=number, change_type=kind, **extra,
        )

    def messages(self, response, level=None):
        return [
            str(message) for message in get_messages(response.wsgi_request)
            if level is None or message.level == level
        ]

    def post_bulk(self, **data):
        return self.client.post(reverse("bulk_changes"), data)


class MoveDayTests(BulkBase):
    def move(self, src=MONDAY, dst=TUESDAY, group=None):
        return self.post_bulk(
            kind="move_day", group=(group or self.group).pk,
            src=src.isoformat(), dst=dst.isoformat(),
        )

    def test_every_pair_moves_with_its_number(self):
        response = self.move()

        self.assertRedirects(response, reverse("bulk_changes"))
        moves = ScheduleChange.objects.filter(change_type="MOVE")
        self.assertEqual(
            sorted(moves.values_list("old_pair_number", "new_pair_number")),
            [(1, 1), (2, 2)],
        )
        self.assertEqual(
            {m.new_calendar.date for m in moves}, {TUESDAY}
        )
        self.assertIn("Перенесено пар: 2", self.messages(response)[0])

    def test_other_group_is_untouched(self):
        self.move()

        self.assertFalse(
            ScheduleChange.objects.filter(group=self.other).exists()
        )

    def test_all_or_nothing_when_a_teacher_is_busy(self):
        self.add_day(self.other, make_pair(self.other, self.petrov, "Химия"),
                     2, 2)  # вторник, пара 2: Петров ведёт Б-02

        response = self.move()

        self.assertFalse(ScheduleChange.objects.exists())
        text = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertIn("Пара 2 (Физика)", text)
        self.assertIn("Петров П. П. в это время ведёт группу Б-02", text)

    def test_all_or_nothing_when_a_target_slot_is_taken(self):
        self.add_day(self.group, make_pair(self.group, self.teacher, "Ист"),
                     2, 1)

        response = self.move()

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("у группы уже занята", response.content.decode())

    def test_marks_move_with_the_day(self):
        set_group(self.user, self.group)
        Mark.objects.create(
            student=self.user, pair=self.pair, lesson_date=MONDAY,
            pair_number=1, kind=MARK_SCORE, score=80,
        )

        self.move()

        mark = Mark.objects.get()
        self.assertEqual((mark.lesson_date, mark.pair_number), (TUESDAY, 1))

    def test_cancelled_pair_stays_where_it_was(self):
        self.make_change(self.group, self.physics, 2, "CANCEL")

        self.move()

        moves = ScheduleChange.objects.filter(change_type="MOVE")
        self.assertEqual(moves.count(), 1)
        self.assertEqual(moves.get().old_pair_number, 1)

    def test_replaced_pair_blocks_the_move(self):
        self.make_change(self.group, self.physics, 2, "REPLACE",
                         new_teacher=self.teacher)

        response = self.move()

        self.assertEqual(
            ScheduleChange.objects.filter(change_type="MOVE").count(), 0
        )
        self.assertIn("стоит замена", response.content.decode())

    def test_day_without_movable_pairs(self):
        response = self.move(src=TUESDAY, dst=WEDNESDAY)

        self.assertIn("нет пар, которые можно перенести",
                      response.content.decode())

    def test_past_source_is_refused(self):
        with fake_today(TUESDAY):
            response = self.move()

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("прошедшие даты", response.content.decode())

    def test_past_target_is_refused(self):
        with fake_today(TUESDAY):
            response = self.move(src=TUESDAY, dst=MONDAY)

        self.assertIn("прошедшую дату", response.content.decode())

    def test_same_day_is_refused(self):
        response = self.move(dst=MONDAY)

        self.assertIn("на себя", response.content.decode())

    def test_sunday_target_is_refused(self):
        response = self.move(dst=SUNDAY)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("Воскресенье", response.content.decode())

    def test_holiday_source_is_refused(self):
        Calendar.objects.update_or_create(
            date=MONDAY,
            defaults={"weekday": 1, "is_holiday": True, "holiday_name": "Тест"},
        )

        response = self.move()

        self.assertIn("Праздничный день", response.content.decode())

    def test_missing_fields(self):
        response = self.post_bulk(kind="move_day", group="", src="", dst="")

        self.assertIn("Выберите группу", response.content.decode())

        response = self.post_bulk(kind="move_day", group=self.group.pk)

        self.assertIn("Укажите обе даты", response.content.decode())

    def test_form_keeps_what_was_entered(self):
        response = self.move(dst=MONDAY)

        self.assertContains(response, f'value="{MONDAY.isoformat()}"')


class ReplacePeriodTests(BulkBase):
    def replace(self, first=MONDAY, last=WEDNESDAY, old=None, new=None):
        return self.post_bulk(
            kind="replace_period", old_teacher=(old or self.teacher).pk,
            new_teacher=(new or self.petrov).pk,
            first=first.isoformat(), last=last.isoformat(),
        )

    def replaced(self):
        return ScheduleChange.objects.filter(change_type="REPLACE")

    def test_replaces_in_every_group(self):
        response = self.replace()

        self.assertRedirects(response, reverse("bulk_changes"))
        # Иванов: пн пара 1 (А-01) и пн пара 3 (Б-02)
        self.assertEqual(
            sorted(self.replaced().values_list("group__group_name",
                                               "old_pair_number")),
            [("А-01", 1), ("Б-02", 3)],
        )
        self.assertEqual(
            set(self.replaced().values_list("new_teacher", flat=True)),
            {self.petrov.pk},
        )
        self.assertIn("Замен поставлено: 2", self.messages(response)[0])

    def test_only_the_replaced_teachers_pairs(self):
        self.replace()

        self.assertFalse(
            self.replaced().filter(pair=self.physics).exists()
        )

    def test_period_limits_the_dates(self):
        self.replace(first=TUESDAY, last=WEDNESDAY)

        self.assertFalse(ScheduleChange.objects.exists())

    def test_every_week_of_the_period_is_covered(self):
        self.replace(first=MONDAY, last=NEXT_MONDAY)

        self.assertEqual(self.replaced().count(), 4)

    def test_busy_substitute_leaves_the_pair_without_replacement(self):
        # Петров в понедельник на 3-й паре сам ведёт пару в другой группе
        third = Group.objects.create(
            group_tag=self.faculty,
            group_name="В-03", group_course=self.course, shift=self.shift
        )
        self.add_day(third, make_pair(third, self.petrov, "Химия"), 1, 3)

        response = self.replace()

        self.assertEqual(self.replaced().count(), 1)
        self.assertEqual(self.replaced().get().group.group_name, "А-01")
        warning = self.messages(response, message_levels.WARNING)[0]
        self.assertIn("Остались без замены (1)", warning)
        self.assertIn("пара 3", warning)
        self.assertIn("Б-02", warning)

    def test_existing_change_is_not_overwritten(self):
        self.make_change(self.group, self.pair, 1, "CANCEL")

        response = self.replace()

        self.assertEqual(self.replaced().count(), 1)
        self.assertEqual(
            ScheduleChange.objects.filter(change_type="CANCEL").count(), 1
        )
        warning = self.messages(response, message_levels.WARNING)[0]
        self.assertIn("уже есть правка (отмена)", warning)

    def test_second_run_adds_nothing(self):
        self.replace()
        response = self.replace()

        self.assertEqual(self.replaced().count(), 2)
        self.assertIn("Ни одной замены",
                      self.messages(response, message_levels.INFO)[0])

    def test_holiday_is_skipped(self):
        Calendar.objects.update_or_create(
            date=MONDAY, defaults={"weekday": 1, "is_holiday": True},
        )

        self.replace()

        self.assertFalse(ScheduleChange.objects.exists())

    def test_one_teacher_two_groups_in_one_slot(self):
        # Иванов ведёт обе группы на пн, 1-й паре: одного заменяющего на оба
        # слота сразу поставить нельзя (он уже занят первой группой)
        self.add_day(self.other, make_pair(self.other, self.teacher, "Лекция"),
                     1, 1)

        response = self.replace()

        replaced = self.replaced().filter(old_pair_number=1)
        self.assertEqual(
            [c.group.group_name for c in replaced], ["А-01"]
        )
        warning = self.messages(response, message_levels.WARNING)[0]
        self.assertIn("19 окт, пара 1, группа Б-02", warning)
        self.assertIn("ведёт группу А-01", warning)

    def test_different_tag_is_refused(self):
        math = TeacherTag.objects.create(tag_name="Математика")
        sport = TeacherTag.objects.create(tag_name="Спорт")
        self.teacher.teacher_tag = math
        self.teacher.save()
        self.petrov.teacher_tag = sport
        self.petrov.save()

        response = self.replace()

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("с тем же тегом", response.content.decode())

    def test_same_teacher_is_refused(self):
        response = self.replace(new=self.teacher)

        self.assertIn("двух разных", response.content.decode())

    def test_reversed_period_is_refused(self):
        response = self.replace(first=WEDNESDAY, last=MONDAY)

        self.assertIn("Конец периода раньше", response.content.decode())

    def test_past_start_is_refused(self):
        with fake_today(TUESDAY):
            response = self.replace()

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("прошедшие даты", response.content.decode())

    def test_period_length_limit(self):
        last = MONDAY + timedelta(days=bulk_pages.PERIOD_MAX_DAYS)

        too_long = self.replace(last=last)
        self.assertIn("не длиннее", too_long.content.decode())

        ok = self.replace(last=last - timedelta(days=1))
        self.assertEqual(ok.status_code, 302)

    def test_missing_fields(self):
        response = self.post_bulk(kind="replace_period")

        self.assertIn("Выберите заменяемого", response.content.decode())

        response = self.post_bulk(
            kind="replace_period", old_teacher=self.teacher.pk,
            new_teacher=self.petrov.pk,
        )

        self.assertIn("Укажите обе даты", response.content.decode())

    def test_teacher_without_account_is_not_accepted(self):
        from .models import Teacher

        ghost = Teacher.objects.create(teacher_name="Без Аккаунта")

        response = self.replace(new=ghost)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("Выберите заменяемого", response.content.decode())


class BulkPageTests(BulkBase):
    def test_page_opens_for_admin(self):
        response = self.client.get(reverse("bulk_changes"))

        self.assertContains(response, "Перенос всего дня")
        self.assertContains(response, "Замена преподавателя на период")
        self.assertContains(response, "Иванов И. И.")

    def test_teacher_tags_are_shown_in_the_lists(self):
        tag = TeacherTag.objects.create(tag_name="Математика")
        self.teacher.teacher_tag = tag
        self.teacher.save()

        self.assertContains(
            self.client.get(reverse("bulk_changes")), "(Математика)"
        )

    def test_unknown_kind_is_404(self):
        self.assertEqual(self.post_bulk(kind="boom").status_code, 404)

    def test_student_is_refused(self):
        self.client.force_login(self.user)

        for name in ("bulk_changes", "changes_list"):
            self.assertEqual(
                self.client.get(reverse(name)).status_code, 403
            )

        self.assertEqual(
            self.post_bulk(kind="move_day").status_code, 403
        )

    def test_anonymous_goes_to_login(self):
        self.client.logout()

        for name in ("bulk_changes", "changes_list"):
            response = self.client.get(reverse(name))

            self.assertEqual(response.status_code, 302)
            self.assertIn("login", response.url)

    def test_edit_mode_links_to_both_pages(self):
        response = self.client.get(
            reverse("group_schedule", args=[self.group.pk]),
            {"date": MONDAY.isoformat(), "edit": "1"},
        )

        self.assertContains(response, reverse("bulk_changes"))
        self.assertContains(
            response, f'{reverse("changes_list")}?group={self.group.pk}'
        )


class ChangesListTests(BulkBase):
    def get(self, **params):
        return self.client.get(reverse("changes_list"), params)

    def test_lists_changes_from_today(self):
        self.make_change(self.group, self.pair, 1, "CANCEL", reason="Болен")
        self.make_change(self.group, self.pair, 1, "CANCEL", day=TUESDAY)

        response = self.get()

        self.assertEqual(response.context["found_count"], 2)
        self.assertContains(response, "Болен")

    def test_past_changes_are_hidden_by_default(self):
        self.make_change(self.group, self.pair, 1, "CANCEL",
                         day=MONDAY - timedelta(days=7))

        self.assertEqual(self.get().context["found_count"], 0)
        self.assertEqual(
            self.get(**{"from": "2026-10-01"}).context["found_count"], 1
        )

    def test_filters(self):
        self.make_change(self.group, self.pair, 1, "CANCEL")
        self.make_change(self.other, self.algebra, 3, "REPLACE",
                         new_teacher=self.petrov)

        self.assertEqual(
            self.get(group=self.other.pk).context["found_count"], 1
        )
        self.assertEqual(
            self.get(kind="REPLACE").context["found_count"], 1
        )
        self.assertEqual(self.get(kind="junk").context["found_count"], 2)
        self.assertEqual(
            self.get(to=MONDAY.isoformat()).context["found_count"], 2
        )
        self.assertEqual(
            self.get(**{"from": "2026-10-20"}).context["found_count"], 0
        )

    def test_details_for_every_kind(self):
        self.make_change(self.group, self.pair, 1, "CANCEL", reason="Болен")
        self.make_change(
            self.group, self.physics, 2, "MOVE",
            new_calendar=self.calendar(TUESDAY), new_pair_number=3,
        )
        self.make_change(self.other, self.algebra, 3, "REPLACE",
                         new_teacher=self.petrov, new_pair_name="Новая")

        details = {
            item["label"]: item["detail"]
            for item in self.get().context["items"]
        }

        self.assertEqual(details["Отмена"], "Болен")
        self.assertEqual(details["Перенос"], "→ 20 окт, пара 3")
        self.assertEqual(
            details["Замена"],
            "Иванов И. И. → Петров П. П.; название: Новая",
        )

    def test_rollback_button_only_for_today_and_later(self):
        self.make_change(self.group, self.pair, 1, "CANCEL")
        self.make_change(self.group, self.pair, 1, "CANCEL",
                         day=MONDAY - timedelta(days=1))

        response = self.get(**{"from": "2026-10-01"})

        # Кнопка одна (слово есть ещё и в подписи под заголовком)
        self.assertContains(response, ">Откатить</button>", count=1)

    def test_pagination(self):
        for index in range(bulk_pages.CHANGES_PER_PAGE + 1):
            self.make_change(
                self.group, self.pair, 1, "CANCEL",
                day=MONDAY + timedelta(days=index),
            )

        first = self.get()
        second = self.get(page=2)

        self.assertEqual(
            len(first.context["items"]), bulk_pages.CHANGES_PER_PAGE
        )
        self.assertEqual(len(second.context["items"]), 1)
        self.assertContains(first, "page=2")


class RollbackTests(BulkBase):
    def rollback(self, change, **extra):
        return self.client.post(
            reverse("change_rollback", args=[change.pk]), extra
        )

    def test_cancel_is_rolled_back(self):
        change = self.make_change(self.group, self.pair, 1, "CANCEL")

        response = self.rollback(change)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertRedirects(response, reverse("changes_list"))
        self.assertIn("Правка снята", self.messages(response)[0])

    def test_replace_is_rolled_back(self):
        change = self.make_change(self.group, self.pair, 1, "REPLACE",
                                  new_teacher=self.petrov)

        self.rollback(change)

        self.assertFalse(ScheduleChange.objects.exists())

    def test_move_rollback_brings_the_marks_back(self):
        set_group(self.user, self.group)
        Mark.objects.create(
            student=self.user, pair=self.pair, lesson_date=TUESDAY,
            pair_number=3, kind=MARK_SCORE, score=80,
        )
        change = self.make_change(
            self.group, self.pair, 1, "MOVE",
            new_calendar=self.calendar(TUESDAY), new_pair_number=3,
        )

        self.rollback(change)

        mark = Mark.objects.get()
        self.assertEqual((mark.lesson_date, mark.pair_number), (MONDAY, 1))
        self.assertFalse(ScheduleChange.objects.exists())

    def test_only_that_change_is_removed(self):
        keep = self.make_change(self.other, self.algebra, 3, "CANCEL")
        change = self.make_change(self.group, self.pair, 1, "CANCEL")

        self.rollback(change)

        self.assertEqual(
            list(ScheduleChange.objects.values_list("pk", flat=True)),
            [keep.pk],
        )

    def test_past_change_is_not_rolled_back(self):
        change = self.make_change(self.group, self.pair, 1, "CANCEL",
                                  day=MONDAY - timedelta(days=1))

        response = self.rollback(change)

        self.assertTrue(ScheduleChange.objects.filter(pk=change.pk).exists())
        self.assertIn("прошедшие даты",
                      self.messages(response, message_levels.ERROR)[0])

    def test_get_is_not_allowed(self):
        change = self.make_change(self.group, self.pair, 1, "CANCEL")

        response = self.client.get(
            reverse("change_rollback", args=[change.pk])
        )

        self.assertEqual(response.status_code, 404)
        self.assertTrue(ScheduleChange.objects.exists())

    def test_unknown_change_is_404(self):
        self.assertEqual(
            self.client.post(
                reverse("change_rollback", args=[9999])
            ).status_code,
            404,
        )

    def test_returns_to_the_filtered_list(self):
        change = self.make_change(self.group, self.pair, 1, "CANCEL")
        back = f'{reverse("changes_list")}?group={self.group.pk}'

        self.assertRedirects(
            self.rollback(change, next=back), back,
            fetch_redirect_response=False,
        )

    def test_outside_next_is_ignored(self):
        change = self.make_change(self.group, self.pair, 1, "CANCEL")

        for step, target in enumerate(
            ("https://evil.example/", "//evil.example/", "/users/"), start=1
        ):
            with self.subTest(target=target):
                # Правка на отдельный день: откат снимает именно её
                last = self.make_change(
                    self.group, self.pair, 1, "CANCEL",
                    day=MONDAY + timedelta(days=step),
                )
                response = self.rollback(last, next=target)

                self.assertEqual(response.url, reverse("changes_list"))

        self.assertTrue(ScheduleChange.objects.filter(pk=change.pk).exists())

    def test_student_is_refused(self):
        change = self.make_change(self.group, self.pair, 1, "CANCEL")
        self.client.force_login(self.user)

        self.assertEqual(self.rollback(change).status_code, 403)
        self.assertTrue(ScheduleChange.objects.exists())
