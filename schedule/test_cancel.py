"""Отмена пар и дня: причина, форма, авто-отмена дня (раунд 56)."""

from datetime import date

from django.contrib.messages import constants as message_levels
from django.contrib.messages import get_messages
from django.urls import reverse

from diary.models import MARK_SCORE, Mark

from .changes import STATUS_CANCEL, day_cancelled
from .models import Calendar, Day, Group, ScheduleChange, Weekday
from .tests import MONDAY, BaseTestCase, fake_today, make_pair, make_teacher

TUESDAY = date(2026, 10, 20)


class DayCancelledTests(BaseTestCase):
    def lesson(self, status):
        return {"status": status}

    def test_empty_day_is_not_cancelled(self):
        self.assertFalse(day_cancelled([]))
        self.assertFalse(day_cancelled([None, None]))

    def test_all_cancelled(self):
        cancel = self.lesson(STATUS_CANCEL)

        self.assertTrue(day_cancelled([cancel, None, cancel]))

    def test_one_normal_lesson_keeps_the_day(self):
        self.assertFalse(
            day_cancelled([self.lesson(STATUS_CANCEL), self.lesson("")])
        )

    def test_replaced_or_moved_lessons_keep_the_day(self):
        for status in ("replace", "moved-to", "moved-from"):
            with self.subTest(status=status):
                self.assertFalse(day_cancelled([
                    self.lesson(STATUS_CANCEL), self.lesson(status),
                ]))


class CancelBase(BaseTestCase):
    def setUp(self):
        self.client.force_login(self.admin)
        today = fake_today(MONDAY)
        today.start()
        self.addCleanup(today.stop)

        self.petrov = make_teacher("Петров П. П.", "petrov@gmail.com")
        self.physics = make_pair(self.group, self.petrov, "Физика")
        Day.objects.create(
            group=self.group, pair=self.physics, pair_number=2,
            weekday=Weekday.objects.get(pk=1),
        )

    def post(self, number=1, **extra):
        return self.client.post(
            reverse("group_change", args=[self.group.pk]),
            {"kind": "cancel", "date": MONDAY.isoformat(), "number": number,
             **extra},
        )

    def messages(self, response, level=None):
        return [
            str(message) for message in get_messages(response.wsgi_request)
            if level is None or message.level == level
        ]

    def week(self, **extra):
        return self.client.get(
            reverse("group_schedule", args=[self.group.pk]),
            {"date": MONDAY.isoformat(), **extra},
        )


class ReasonTests(CancelBase):
    def test_reason_is_saved_and_normalised(self):
        self.post(reason="  Отключили   свет  ")

        self.assertEqual(ScheduleChange.objects.get().reason, "Отключили свет")

    def test_reason_is_optional(self):
        response = self.post()

        self.assertEqual(ScheduleChange.objects.get().reason, "")
        self.assertEqual(self.messages(response, message_levels.ERROR), [])

    def test_long_reason_is_refused_and_the_form_stays_open(self):
        response = self.post(reason="я" * 201)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn(
            "не больше 200", self.messages(response, message_levels.ERROR)[0]
        )
        self.assertIn("act=cancel", response.url)
        self.assertIn("reason=", response.url)

    def test_limit_value_is_accepted(self):
        self.post(reason="я" * 200)

        self.assertEqual(len(ScheduleChange.objects.get().reason), 200)

    def test_reason_goes_to_the_pair_note(self):
        self.post(reason="Отключили свет")

        context = self.week().context
        lesson = context["schedule_days"][0]["pairs"][0]["lesson"]

        self.assertEqual(lesson["status"], STATUS_CANCEL)
        self.assertEqual(lesson["note"], "Пара отменена: Отключили свет")

    def test_note_without_reason_is_the_old_text(self):
        self.post()

        lesson = self.week().context["schedule_days"][0]["pairs"][0]["lesson"]

        self.assertEqual(lesson["note"], "Пара отменена")

    def test_cancelling_again_replaces_the_reason(self):
        self.post(reason="Первая")
        self.post(reason="Вторая")

        self.assertEqual(ScheduleChange.objects.count(), 1)
        self.assertEqual(ScheduleChange.objects.get().reason, "Вторая")

    def test_restore_removes_the_cancel_with_its_reason(self):
        self.post(reason="Первая")
        self.client.post(
            reverse("group_change", args=[self.group.pk]),
            {"kind": "restore", "date": MONDAY.isoformat(), "number": 1},
        )

        self.assertFalse(ScheduleChange.objects.exists())

    def test_reason_is_in_the_action_log_fields(self):
        from .actionlog import SPECS

        names = [field[0] for field in SPECS[ScheduleChange].fields]

        self.assertIn("reason", names)


class CancelFormTests(CancelBase):
    def form_page(self, **extra):
        return self.week(
            edit="1", act="cancel", slot=MONDAY.isoformat(), number=1, **extra
        )

    def test_cancel_button_opens_the_form_instead_of_cancelling(self):
        response = self.week(edit="1")

        self.assertContains(response, "act=cancel")
        self.assertNotContains(response, 'value="cancel"')

    def test_form_has_reason_field_and_button(self):
        response = self.form_page()

        self.assertContains(response, 'name="reason"')
        self.assertContains(response, "Причина (необязательно)")
        self.assertContains(response, "Отменить пару")
        self.assertNotContains(response, "data-free-teachers")

    def test_form_keeps_the_entered_reason(self):
        response = self.form_page(reason="Болен")

        self.assertContains(response, 'value="Болен"')

    def test_form_of_a_cancelled_pair_shows_its_reason(self):
        self.post(reason="Болен")

        response = self.form_page()

        self.assertEqual(response.context["edit_form"]["values"]["reason"],
                         "Болен")

    def test_student_cannot_open_the_form(self):
        self.client.force_login(self.user)

        response = self.form_page()

        self.assertIsNone(response.context["edit_form"])


class WholeDayTests(CancelBase):
    def days(self):
        return {
            item["date"]: item for item in self.week().context["schedule_days"]
        }

    def test_one_cancelled_pair_does_not_cancel_the_day(self):
        self.post(number=1)

        self.assertFalse(self.days()[MONDAY]["cancelled"])
        self.assertNotContains(self.week(), "День отменён")

    def test_all_pairs_cancelled_cancels_the_day(self):
        self.post(number=1)
        self.post(number=2)

        response = self.week()

        self.assertTrue(self.days()[MONDAY]["cancelled"])
        self.assertContains(response, 'class="day-cancelled"')
        self.assertContains(response, "День отменён")

    def test_message_when_the_last_pair_is_cancelled(self):
        first = self.post(number=1)
        last = self.post(number=2)

        self.assertEqual(self.messages(first, message_levels.WARNING), [])
        self.assertIn(
            "отменённый день",
            self.messages(last, message_levels.WARNING)[0],
        )

    def test_restoring_a_pair_brings_the_day_back(self):
        self.post(number=1)
        self.post(number=2)
        self.client.post(
            reverse("group_change", args=[self.group.pk]),
            {"kind": "restore", "date": MONDAY.isoformat(), "number": 2},
        )

        self.assertFalse(self.days()[MONDAY]["cancelled"])

    def test_day_without_pairs_is_not_cancelled(self):
        self.assertFalse(self.days()[TUESDAY]["cancelled"])

    def test_other_group_is_not_affected(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        Day.objects.create(
            group=other, pair=make_pair(other, self.teacher, "Химия"),
            pair_number=3, weekday=Weekday.objects.get(pk=1),
        )
        self.post(number=1)
        self.post(number=2)

        response = self.client.get(
            reverse("group_schedule", args=[other.pk]),
            {"date": MONDAY.isoformat()},
        )

        self.assertFalse(response.context["schedule_days"][0]["cancelled"])

    def test_daily_page_shows_the_banner_per_group(self):
        self.post(number=1)
        self.post(number=2)

        response = self.client.get(
            reverse("groups"), {"date": MONDAY.isoformat()}
        )

        self.assertContains(response, "День отменён")


class MarksStayTests(CancelBase):
    def test_existing_marks_are_not_deleted_by_a_cancel(self):
        Mark.objects.create(
            student=self.user, pair=self.pair, lesson_date=MONDAY,
            pair_number=1, kind=MARK_SCORE, score=5,
        )

        self.post(reason="Болен")

        self.assertEqual(Mark.objects.count(), 1)


class CancelNotifyTests(CancelBase):
    def test_reason_is_in_the_notification(self):
        from .access import set_group
        from .models import Notification

        set_group(self.user, self.group)
        self.post(reason="Отключили свет")

        text = Notification.objects.get(user=self.user).text

        self.assertIn("пара отменена", text)
        self.assertIn("Причина: Отключили свет.", text)


class CalendarRowTests(CancelBase):
    def test_cancel_creates_the_calendar_row(self):
        Calendar.objects.filter(date=MONDAY).delete()

        self.post()

        self.assertTrue(Calendar.objects.filter(date=MONDAY).exists())
