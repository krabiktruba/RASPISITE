"""Перенос пары кликом, обмен, окно правок, оценки при переносе (раунд 54)."""

from datetime import date, timedelta

from django.contrib.messages import constants as message_levels
from django.contrib.messages import get_messages
from django.urls import reverse

from diary.models import Mark

from . import moves
from .access import set_group
from .models import Calendar, Day, Group, ScheduleChange, Weekday
from .tests import (
    MONDAY,
    BaseTestCase,
    fake_today,
    make_pair,
    make_teacher,
)

TUESDAY = date(2026, 10, 20)


class WindowRuleTests(BaseTestCase):
    def test_past_dates_are_not_editable(self):
        self.assertTrue(moves.edit_date_error(MONDAY - timedelta(days=1), MONDAY))
        self.assertEqual(moves.edit_date_error(MONDAY, MONDAY), "")
        self.assertEqual(moves.edit_date_error(TUESDAY, MONDAY), "")

    def test_click_window_borders(self):
        last = MONDAY + timedelta(days=moves.MOVE_WINDOW_DAYS)

        self.assertEqual(moves.click_window_error(MONDAY, MONDAY), "")
        self.assertEqual(moves.click_window_error(last, MONDAY), "")
        self.assertIn(
            "не дальше",
            moves.click_window_error(last + timedelta(days=1), MONDAY),
        )
        self.assertIn(
            "прошедшую",
            moves.click_window_error(MONDAY - timedelta(days=1), MONDAY),
        )

    def test_far_warning_only_beyond_the_window(self):
        last = MONDAY + timedelta(days=moves.MOVE_WINDOW_DAYS)

        self.assertEqual(moves.far_warning(last, MONDAY), "")
        self.assertIn(
            "дальше чем на 14",
            moves.far_warning(last + timedelta(days=1), MONDAY),
        )


class MoveBase(BaseTestCase):
    """Группа с несколькими парами и вторая группа для конфликтов."""

    def setUp(self):
        self.client.force_login(self.admin)
        today = fake_today(MONDAY)
        today.start()
        self.addCleanup(today.stop)

        self.teacher2 = make_teacher("Петров П. П.", "teacherpetrov@gmail.com")
        self.physics = make_pair(self.group, self.teacher2, "Физика")
        self.add_day(self.group, self.physics, 2, 2)  # вторник, пара 2
        self.other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )

    def add_day(self, group, pair, weekday, number, room=""):
        return Day.objects.create(
            group=group, pair=pair, pair_number=number,
            weekday=Weekday.objects.get(pk=weekday), room=room,
        )

    def post(self, kind, number=1, day="2026-10-19", group=None, **extra):
        group = group or self.group

        return self.client.post(
            reverse("group_change", args=[group.pk]),
            {"kind": kind, "date": day, "number": number, **extra},
        )

    def click(self, new_date, new_number, kind="move", **extra):
        return self.post(
            kind, new_date=new_date, new_number=new_number, click="1",
            **extra,
        )

    def messages(self, response, level=None):
        return [
            str(message) for message in get_messages(response.wsgi_request)
            if level is None or message.level == level
        ]

    def errors(self, response):
        return self.messages(response, message_levels.ERROR)


class PastEditTests(MoveBase):
    def test_cancel_in_the_past_is_refused(self):
        with fake_today(TUESDAY):
            response = self.post("cancel")

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("прошедшие даты", self.errors(response)[0])

    def test_today_can_be_edited(self):
        self.post("cancel")

        self.assertEqual(ScheduleChange.objects.count(), 1)

    def test_every_kind_is_refused_in_the_past(self):
        self.post("cancel")

        with fake_today(TUESDAY):
            for kind, extra in (
                ("restore", {}),
                ("replace", {"new_teacher": self.teacher2.pk}),
                ("move", {"new_date": "2026-10-21", "new_number": 1}),
                ("swap", {"new_date": "2026-10-20", "new_number": 2}),
            ):
                response = self.post(kind, **extra)

                self.assertIn("прошедшие даты", self.errors(response)[0])

        self.assertEqual(ScheduleChange.objects.count(), 1)

    def test_move_target_in_the_past_is_refused_by_the_form_too(self):
        with fake_today(TUESDAY):
            response = self.post(
                "move", day="2026-10-20", number=2,
                new_date="2026-10-19", new_number=3,
            )

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertTrue(self.errors(response))


class ClickMoveTests(MoveBase):
    def test_click_moves_the_pair_to_an_empty_cell(self):
        response = self.click("2026-10-20", 3)
        change = ScheduleChange.objects.get()

        self.assertEqual(change.change_type, "MOVE")
        self.assertEqual(change.new_calendar.date, TUESDAY)
        self.assertEqual(change.new_pair_number, 3)
        self.assertEqual(response.status_code, 302)
        self.assertIn("Перенос сохранён.", self.messages(response)[0])

    def test_window_end_is_allowed_and_next_day_is_not(self):
        last = MONDAY + timedelta(days=moves.MOVE_WINDOW_DAYS)  # понедельник

        self.click(last.isoformat(), 3)

        self.assertEqual(ScheduleChange.objects.count(), 1)

        ScheduleChange.objects.all().delete()
        response = self.click((last + timedelta(days=1)).isoformat(), 1)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("Кликом можно", self.errors(response)[0])
        self.assertIn("act=pick", response.url)

    def test_click_beyond_the_window_fails_but_form_goes_on_with_a_warning(self):
        far = (MONDAY + timedelta(days=21)).isoformat()
        refused = self.click(far, 3)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("Кликом можно", self.errors(refused)[0])

        accepted = self.post("move", new_date=far, new_number=3)

        self.assertEqual(ScheduleChange.objects.count(), 1)
        self.assertTrue(
            any("дальше чем на 14" in text for text in
                self.messages(accepted, message_levels.WARNING))
        )

    def test_busy_cell_is_refused_and_pick_mode_stays_open(self):
        response = self.click("2026-10-20", 2)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("уже занята", self.errors(response)[0])
        self.assertIn("act=pick", response.url)

    def test_busy_teacher_blocks_the_move(self):
        self.add_day(self.other, self.pair, 2, 3)  # тот же преподаватель в Б-02
        response = self.click("2026-10-20", 3)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn(self.teacher.teacher_name, self.errors(response)[0])
        self.assertIn("Б-02", self.errors(response)[0])

    def test_busy_room_blocks_the_move(self):
        self.group.room = "204"
        self.group.save()
        teacher3 = make_teacher("Сидоров С. С.", "teachersidorov@gmail.com")
        chemistry = make_pair(self.other, teacher3, "Химия")
        self.add_day(self.other, chemistry, 2, 3, room="204")

        response = self.click("2026-10-20", 3)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("Кабинет 204", self.errors(response)[0])
        self.assertIn("Б-02", self.errors(response)[0])

    def test_free_room_or_cancelled_lesson_does_not_block(self):
        self.group.room = "204"
        self.group.save()
        teacher3 = make_teacher("Сидоров С. С.", "teachersidorov@gmail.com")
        chemistry = make_pair(self.other, teacher3, "Химия")
        self.add_day(self.other, chemistry, 2, 3, room="204")
        self.add_day(self.other, chemistry, 2, 4, room="305")

        self.click("2026-10-20", 4)  # другой кабинет

        self.assertEqual(ScheduleChange.objects.count(), 1)

        # Химия в 204 отменена на этот вторник: кабинет свободен
        ScheduleChange.objects.all().delete()
        ScheduleChange.objects.create(
            calendar=Calendar.objects.get_or_create(
                date=TUESDAY, defaults={"weekday": 2}
            )[0],
            group=self.other, pair=chemistry, old_pair_number=3,
            change_type="CANCEL",
        )
        self.click("2026-10-20", 3)

        self.assertEqual(
            ScheduleChange.objects.filter(change_type="MOVE").count(), 1
        )

    def test_holiday_target_is_refused(self):
        Calendar.objects.create(
            date=TUESDAY, weekday=2, is_holiday=True, holiday_name="Праздник"
        )
        response = self.click("2026-10-20", 3)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertTrue(self.errors(response))

    def test_other_groups_lessons_are_not_touched(self):
        self.click("2026-10-20", 3)

        self.assertEqual(
            list(ScheduleChange.objects.values_list("group_id", flat=True)),
            [self.group.pk],
        )


class MarksMoveTests(MoveBase):
    def setUp(self):
        super().setUp()
        set_group(self.user, self.group)
        self.mark = Mark.objects.create(
            student=self.user, pair=self.pair, lesson_date=MONDAY,
            pair_number=1, kind="score", score=80,
        )
        # Оценка другой пары в том же слоте и оценка в чужой группе
        self.outsider = self.make_student("outsider", self.other)
        self.foreign = Mark.objects.create(
            student=self.outsider, pair=self.pair, lesson_date=MONDAY,
            pair_number=1, kind="score", score=50,
        )

    def make_student(self, name, group):
        from django.contrib.auth import get_user_model

        from .tests import PASSWORD

        user = get_user_model().objects.create_user(name, password=PASSWORD)
        set_group(user, group)

        return user

    def slot(self, mark):
        mark.refresh_from_db()

        return mark.lesson_date, mark.pair_number

    def test_marks_travel_with_the_pair(self):
        self.click("2026-10-20", 3)

        self.assertEqual(self.slot(self.mark), (TUESDAY, 3))
        self.assertEqual(self.slot(self.foreign), (MONDAY, 1))

    def test_restore_brings_the_marks_back(self):
        self.click("2026-10-20", 3)
        self.post("restore")

        self.assertEqual(self.slot(self.mark), (MONDAY, 1))
        self.assertFalse(ScheduleChange.objects.exists())

    def test_moving_again_carries_the_marks_to_the_new_slot(self):
        self.click("2026-10-20", 3)
        self.post("move", new_date="2026-10-20", new_number=4)

        self.assertEqual(self.slot(self.mark), (TUESDAY, 4))
        self.assertEqual(ScheduleChange.objects.count(), 1)

    def test_cancel_after_move_returns_marks(self):
        self.click("2026-10-20", 3)
        self.post("cancel")

        self.assertEqual(self.slot(self.mark), (MONDAY, 1))

    def test_refused_move_leaves_marks_alone(self):
        self.click("2026-10-20", 2)

        self.assertEqual(self.slot(self.mark), (MONDAY, 1))

    def test_moving_marks_does_not_send_notifications(self):
        from .models import Notification

        before = Notification.objects.filter(kind="mark").count()
        self.click("2026-10-20", 3)

        self.assertEqual(Notification.objects.filter(kind="mark").count(), before)


class SwapTests(MoveBase):
    def setUp(self):
        super().setUp()
        set_group(self.user, self.group)

    def swap(self, new_date="2026-10-20", new_number=2, **extra):
        return self.click(new_date, new_number, kind="swap", **extra)

    def test_two_pairs_trade_places(self):
        response = self.swap()
        changes = list(ScheduleChange.objects.order_by("pk"))

        self.assertEqual(len(changes), 2)
        self.assertEqual(
            {(c.calendar.date, c.old_pair_number, c.new_calendar.date,
              c.new_pair_number) for c in changes},
            {(MONDAY, 1, TUESDAY, 2), (TUESDAY, 2, MONDAY, 1)},
        )
        self.assertIn("поменялись", self.messages(response)[0])

    def test_schedule_after_swap(self):
        self.swap()
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("group_schedule", args=[self.group.pk]),
            {"date": "2026-10-19"},
        )
        days = response.context["schedule_days"]

        self.assertEqual(days[0]["pairs"][0]["lesson"]["subject"], "Физика")
        self.assertEqual(days[1]["pairs"][1]["lesson"]["subject"], "Математика")

    def test_marks_of_both_pairs_swap(self):
        mine = Mark.objects.create(
            student=self.user, pair=self.pair, lesson_date=MONDAY,
            pair_number=1, kind="score", score=80,
        )
        theirs = Mark.objects.create(
            student=self.user, pair=self.physics, lesson_date=TUESDAY,
            pair_number=2, kind="score", score=90,
        )
        self.swap()
        mine.refresh_from_db()
        theirs.refresh_from_db()

        self.assertEqual((mine.lesson_date, mine.pair_number), (TUESDAY, 2))
        self.assertEqual((theirs.lesson_date, theirs.pair_number), (MONDAY, 1))

    def test_restore_of_one_part_returns_its_marks(self):
        mine = Mark.objects.create(
            student=self.user, pair=self.pair, lesson_date=MONDAY,
            pair_number=1, kind="score", score=80,
        )
        self.swap()
        self.post("restore")
        mine.refresh_from_db()

        self.assertEqual((mine.lesson_date, mine.pair_number), (MONDAY, 1))

    def test_swap_with_an_empty_slot_is_refused(self):
        response = self.swap(new_number=4)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("нет пары для обмена", self.errors(response)[0])

    def test_swap_with_itself_is_refused(self):
        response = self.swap(new_date="2026-10-19", new_number=1)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertTrue(self.errors(response))

    def test_swap_needs_pairs_without_other_changes(self):
        self.post("cancel", day="2026-10-20", number=2)
        response = self.swap()

        self.assertEqual(ScheduleChange.objects.count(), 1)
        self.assertIn("без других правок", self.errors(response)[0])

    def test_swap_beyond_the_window_is_refused(self):
        far = MONDAY + timedelta(days=21)
        self.add_day(self.group, self.physics, 1, 3)
        response = self.swap(new_date=far.isoformat(), new_number=3)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("Кликом можно", self.errors(response)[0])

    def test_busy_teacher_blocks_the_swap(self):
        # Петров в Б-02 ведёт в понедельник на первой паре
        self.add_day(self.other, self.physics, 1, 1)
        response = self.swap()

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("Петров П. П.", self.errors(response)[0])

    def test_same_pair_is_refused(self):
        self.add_day(self.group, self.pair, 2, 3)
        response = self.swap(new_number=3)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("та же самая пара", self.errors(response)[0])


class RoomConflictTests(MoveBase):
    def test_no_room_never_conflicts(self):
        self.assertIsNone(
            moves.room_conflict("", TUESDAY, 2, [], self.group.pk)
        )

    def test_same_group_is_ignored(self):
        self.add_day(self.group, self.pair, 2, 3, room="204")

        self.assertIsNone(
            moves.room_conflict("204", TUESDAY, 3, [], self.group.pk)
        )

    def test_room_names_are_compared_loosely(self):
        self.add_day(self.other, self.pair, 2, 3, room=" Спортзал ")

        self.assertEqual(
            moves.room_conflict("спортзал", TUESDAY, 3, [], self.group.pk),
            "Б-02",
        )

    def test_group_room_counts_when_the_pair_has_no_own_room(self):
        self.other.room = "204"
        self.other.save()
        self.add_day(self.other, self.pair, 2, 3)

        self.assertEqual(
            moves.room_conflict("204", TUESDAY, 3, [], self.group.pk), "Б-02"
        )

    def test_lesson_moved_into_the_room_counts(self):
        self.other.room = "204"
        self.other.save()
        calendar_monday = Calendar.objects.create(date=MONDAY, weekday=1)
        calendar_tuesday = Calendar.objects.create(date=TUESDAY, weekday=2)
        change = ScheduleChange.objects.create(
            calendar=calendar_monday, group=self.other, pair=self.pair,
            old_pair_number=1, new_calendar=calendar_tuesday,
            new_pair_number=3, change_type="MOVE",
        )

        from .changes import load_changes

        self.assertEqual(
            moves.room_conflict(
                "204", TUESDAY, 3, load_changes(TUESDAY, TUESDAY),
                self.group.pk,
            ),
            "Б-02",
        )
        self.assertIsNone(
            moves.room_conflict(
                "204", TUESDAY, 3, load_changes(TUESDAY, TUESDAY),
                self.group.pk, skip_change_id=change.pk,
            )
        )


class PickModePageTests(MoveBase):
    def page(self, **extra):
        params = {
            "date": "2026-10-19", "edit": "1", "act": "pick",
            "slot": "2026-10-19", "number": 1, **extra,
        }

        return self.client.get(
            reverse("group_schedule", args=[self.group.pk]), params
        )

    def cells(self, response):
        return {
            (day["iso"], pair["number"]): pair
            for day in response.context["schedule_days"]
            for pair in day["pairs"]
        }

    def test_banner_and_cell_states(self):
        response = self.page()
        cells = self.cells(response)

        self.assertTrue(response.context["picking"])
        self.assertContains(response, "Перенос кликом")
        self.assertEqual(cells[("2026-10-19", 1)]["target"], "source")
        self.assertEqual(cells[("2026-10-20", 3)]["target"], "free")
        self.assertEqual(cells[("2026-10-20", 2)]["target"], "busy")
        self.assertTrue(cells[("2026-10-20", 2)]["can_swap"])
        self.assertFalse(cells[("2026-10-19", 2)]["can_swap"])

    def test_buttons_are_rendered(self):
        response = self.page()

        self.assertContains(response, "target-button")
        self.assertContains(response, 'name="click" value="1"')
        self.assertContains(response, "Поменять")
        self.assertNotContains(response, 'class="change-inline"')

    def test_cells_outside_the_window_are_locked(self):
        far = MONDAY + timedelta(days=21)  # понедельник 09.11, там тоже есть пара
        response = self.page(date=far.isoformat(), slot=far.isoformat())
        targets = [
            cell["target"] for cell in self.cells(response).values()
        ]

        self.assertEqual(targets.count("source"), 1)
        self.assertEqual(targets.count("free"), 0)
        self.assertEqual(targets.count("busy"), 0)

    def test_past_cells_are_locked(self):
        with fake_today(TUESDAY):
            response = self.page()
            cells = self.cells(response)

        self.assertEqual(cells[("2026-10-19", 2)]["target"], "locked")
        self.assertEqual(cells[("2026-10-20", 3)]["target"], "free")

    def test_week_links_keep_the_chosen_pair(self):
        html = self.page().content.decode()

        self.assertIn("&amp;act=pick&amp;slot=2026-10-19&amp;number=1", html)
        self.assertIn("date=2026-10-26", html)

    def test_no_pick_mode_for_non_admin_or_empty_slot(self):
        empty = self.page(number=4)

        self.assertFalse(empty.context["picking"])

        self.client.force_login(self.user)

        self.assertFalse(self.page().context["picking"])

    def test_form_offers_the_click_mode(self):
        response = self.client.get(
            reverse("group_schedule", args=[self.group.pk]),
            {"date": "2026-10-19", "edit": "1", "act": "move",
             "slot": "2026-10-19", "number": 1},
        )

        self.assertContains(response, "Выбрать пустую пару кликом")

    def test_pick_mode_needs_no_extra_queries_per_cell(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as plain:
            self.client.get(
                reverse("group_schedule", args=[self.group.pk]),
                {"date": "2026-10-19", "edit": "1"},
            )

        with CaptureQueriesContext(connection) as pick:
            self.page()

        self.assertLessEqual(len(pick), len(plain) + 1)
