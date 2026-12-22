"""Уведомления на сайте (раунд 50)."""

from datetime import date

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from diary.models import Mark

from . import notifications
from .actionlog import acting_as
from .models import (
    NOTE_KIND_CHOICES,
    NOTE_MARK,
    NOTE_SCHEDULE,
    ROLE_STUDENT,
    Calendar,
    Notification,
    Profile,
    ScheduleChange,
    Teacher,
)
from .tests import PASSWORD, BaseTestCase, make_teacher

MONDAY = date(2026, 10, 19)
TUESDAY = date(2026, 10, 20)

User = get_user_model()


class NotifyBase(BaseTestCase):
    def setUp(self):
        Profile.objects.create(
            user=self.user, role=ROLE_STUDENT, group=self.group
        )
        self.other_group_user = User.objects.create_user(
            "outsider", password=PASSWORD
        )
        Profile.objects.create(
            user=self.other_group_user, role=ROLE_STUDENT, group=None
        )
        self.teacher_user = User.objects.get(
            profile__teacher=self.teacher
        )
        self.day = Calendar.objects.create(date=MONDAY, weekday=1)

    def change(self, **fields):
        data = {
            "calendar": self.day, "group": self.group, "pair": self.pair,
            "old_pair_number": 1, "change_type": "CANCEL",
        }
        data.update(fields)

        with acting_as(self.admin):
            return ScheduleChange.objects.create(**data)

    def titles(self, user):
        return list(
            Notification.objects.filter(user=user)
            .order_by("pk").values_list("title", flat=True)
        )


class NotifyApiTests(NotifyBase):
    def test_notify_skips_duplicates_actor_and_inactive(self):
        inactive = User.objects.create_user("gone", password=PASSWORD)
        inactive.is_active = False
        inactive.save()

        count = notifications.notify(
            [self.user, self.user, self.admin, inactive],
            NOTE_SCHEDULE, "Заголовок", "Текст", exclude=self.admin,
        )

        self.assertEqual(count, 1)
        self.assertEqual(Notification.objects.get().user, self.user)

    def test_notify_trims_long_values(self):
        notifications.notify(
            [self.user], NOTE_SCHEDULE, "т" * 500, "x" * 900, url="/" * 400
        )
        row = Notification.objects.get()

        self.assertEqual(len(row.title), notifications.TITLE_MAX)
        self.assertEqual(len(row.text), notifications.TEXT_MAX)
        self.assertEqual(len(row.url), 300)

    def test_unread_count(self):
        self.assertEqual(notifications.unread_count(self.user), 0)
        notifications.notify([self.user], NOTE_MARK, "a")
        notifications.notify([self.user], NOTE_MARK, "b")
        Notification.objects.filter(title="a").update(read_at=timezone.now())

        self.assertEqual(notifications.unread_count(self.user), 1)

    def test_unread_count_for_anonymous_is_zero(self):
        from django.contrib.auth.models import AnonymousUser

        self.assertEqual(notifications.unread_count(AnonymousUser()), 0)

    def test_kind_constraint(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Notification.objects.create(
                user=self.user, kind="bogus", title="x"
            )

    def test_is_read_property(self):
        notifications.notify([self.user], NOTE_MARK, "a")
        row = Notification.objects.get()

        self.assertFalse(row.is_read)
        row.read_at = timezone.now()

        self.assertTrue(row.is_read)

    def test_deleting_a_user_removes_their_notifications(self):
        notifications.notify([self.user], NOTE_MARK, "a")
        self.user.delete()

        self.assertEqual(Notification.objects.count(), 0)


class ScheduleChangeNotifyTests(NotifyBase):
    def test_nothing_without_an_acting_user(self):
        ScheduleChange.objects.create(
            calendar=self.day, group=self.group, pair=self.pair,
            old_pair_number=1, change_type="CANCEL",
        )

        self.assertEqual(Notification.objects.count(), 0)

    def test_cancel_goes_to_students_and_teacher(self):
        self.change()

        self.assertEqual(self.titles(self.user), ["Отмена пары"])
        self.assertEqual(self.titles(self.teacher_user), ["Отмена пары"])
        self.assertEqual(self.titles(self.other_group_user), [])
        self.assertEqual(self.titles(self.admin), [])

        note = Notification.objects.get(user=self.user)

        self.assertEqual(note.kind, NOTE_SCHEDULE)
        self.assertEqual(note.on_date, MONDAY)
        self.assertIn("Математика", note.text)
        self.assertIn("19.10.2026", note.text)
        self.assertIn("отменена", note.text)
        self.assertTrue(
            note.url.startswith(
                reverse("group_schedule", args=[self.group.pk])
            )
        )

    def test_actor_does_not_notify_themselves(self):
        with acting_as(self.user):
            ScheduleChange.objects.create(
                calendar=self.day, group=self.group, pair=self.pair,
                old_pair_number=1, change_type="CANCEL",
            )

        self.assertEqual(self.titles(self.user), [])
        self.assertEqual(self.titles(self.teacher_user), ["Отмена пары"])

    def test_move_mentions_new_date_and_number(self):
        new_day = Calendar.objects.create(date=TUESDAY, weekday=2)
        self.change(
            change_type="MOVE", new_calendar=new_day, new_pair_number=3
        )

        note = Notification.objects.get(user=self.user)

        self.assertEqual(note.title, "Перенос пары")
        self.assertIn("20.10.2026", note.text)
        self.assertIn("пара 3", note.text)
        self.assertEqual(self.titles(self.teacher_user), ["Перенос пары"])

    def test_replace_tells_each_side_their_part(self):
        substitute = make_teacher("Петров П. П.", "teacherpetrov@gmail.com")
        substitute_user = User.objects.get(profile__teacher=substitute)
        self.change(change_type="REPLACE", new_teacher=substitute)

        student = Notification.objects.get(user=self.user)
        old = Notification.objects.get(user=self.teacher_user)
        new = Notification.objects.get(user=substitute_user)

        self.assertEqual(student.title, "Замена")
        self.assertIn("Петров П. П.", student.text)
        self.assertIn("вместо Иванов И. И.", student.text)
        self.assertIn("вас заменяет Петров П. П.", old.text)
        self.assertIn("вы заменяете Иванов И. И.", new.text)

    def test_teacher_without_account_is_fine(self):
        lonely = Teacher.objects.create(teacher_name="Без входа")
        self.change(change_type="REPLACE", new_teacher=lonely)

        self.assertEqual(self.titles(self.user), ["Замена"])

    def test_updating_a_change_does_not_notify_again(self):
        change = self.change()
        change.old_pair_number = 2

        with acting_as(self.admin):
            change.save()

        self.assertEqual(self.titles(self.user), ["Отмена пары"])

    def test_inactive_student_is_skipped(self):
        self.user.is_active = False
        self.user.save()
        self.change()

        self.assertEqual(self.titles(self.user), [])


class MarkNotifyTests(NotifyBase):
    def mark(self, score=4, actor=None):
        with acting_as(actor or self.admin):
            return Mark.objects.create(
                student=self.user, pair=self.pair, lesson_date=MONDAY,
                pair_number=1, kind="score", score=score,
            )

    def test_new_mark_notifies_the_student(self):
        self.mark()
        note = Notification.objects.get(user=self.user)

        self.assertEqual(note.kind, NOTE_MARK)
        self.assertEqual(note.title, "Новая оценка")
        self.assertIn("Математика: 4", note.text)
        self.assertEqual(note.url, reverse("diary_home"))
        self.assertEqual(note.on_date, MONDAY)

    def test_changed_score_is_reported_with_the_old_value(self):
        mark = self.mark(4)

        with acting_as(self.admin):
            mark.score = 5
            mark.save()

        note = Notification.objects.filter(user=self.user).latest("pk")

        self.assertEqual(note.title, "Оценка изменена")
        self.assertIn("4 → 5", note.text)

    def test_saving_without_changes_is_silent(self):
        mark = self.mark(4)

        with acting_as(self.admin):
            mark.save()

        self.assertEqual(Notification.objects.count(), 1)

    def test_absence_marks_are_not_notified(self):
        with acting_as(self.admin):
            Mark.objects.create(
                student=self.user, pair=self.pair, lesson_date=MONDAY,
                pair_number=1, kind="absent",
            )

        self.assertEqual(Notification.objects.count(), 0)

    def test_no_actor_no_notification(self):
        Mark.objects.create(
            student=self.user, pair=self.pair, lesson_date=MONDAY,
            pair_number=1, kind="score", score=3,
        )

        self.assertEqual(Notification.objects.count(), 0)

    def test_student_does_not_notify_themselves(self):
        self.mark(actor=self.user)

        self.assertEqual(Notification.objects.count(), 0)


class NotificationsPageTests(NotifyBase):
    def setUp(self):
        super().setUp()
        self.url = reverse("notifications")

        for number in range(3):
            notifications.notify(
                [self.user], NOTE_SCHEDULE, f"Событие {number}",
                "текст", url="/groups/",
            )

        notifications.notify([self.user], NOTE_MARK, "Оценка")
        notifications.notify([self.admin], NOTE_MARK, "Чужое")
        self.client.force_login(self.user)

    def own(self):
        return Notification.objects.filter(user=self.user)

    def post(self, **data):
        return self.client.post(self.url, data)

    def test_login_required(self):
        self.client.logout()
        response = self.client.get(self.url)

        self.assertRedirects(
            response, f"{reverse('login')}?next={self.url}",
            fetch_redirect_response=False,
        )

    def test_shows_only_own_notifications_newest_first(self):
        response = self.client.get(self.url)
        titles = [row.title for row in response.context["rows"]]

        self.assertEqual(
            titles, ["Оценка", "Событие 2", "Событие 1", "Событие 0"]
        )
        self.assertNotContains(response, "Чужое")
        self.assertEqual(response.context["unread_total"], 4)

    def test_filters(self):
        response = self.client.get(self.url, {"kind": NOTE_MARK})

        self.assertEqual(response.context["found_count"], 1)

        self.own().filter(title="Оценка").update(read_at=timezone.now())
        response = self.client.get(self.url, {"unread": "1"})

        self.assertEqual(response.context["found_count"], 3)

        response = self.client.get(self.url, {"kind": "bogus"})

        self.assertEqual(response.context["found_count"], 4)
        self.assertFalse(response.context["has_filters"])

    def test_empty_states(self):
        self.client.force_login(self.other_group_user)
        response = self.client.get(self.url)

        self.assertContains(response, "Уведомлений пока нет")

        response = self.client.get(self.url, {"kind": NOTE_SCHEDULE})

        self.assertContains(response, "По этим условиям уведомлений нет")

    def test_pagination(self):
        from .views import NOTES_PER_PAGE

        Notification.objects.bulk_create([
            Notification(user=self.user, kind=NOTE_MARK, title=f"n{n}")
            for n in range(NOTES_PER_PAGE)
        ])
        response = self.client.get(self.url)

        self.assertEqual(len(response.context["rows"]), NOTES_PER_PAGE)
        self.assertContains(response, "pagination")

        response = self.client.get(self.url, {"page": 2})

        self.assertEqual(len(response.context["rows"]), 4)

    def test_mark_read_and_unread(self):
        note = self.own().get(title="Событие 0")

        self.post(action="read", id=note.pk)
        note.refresh_from_db()

        self.assertTrue(note.is_read)

        self.post(action="unread", id=note.pk)
        note.refresh_from_db()

        self.assertFalse(note.is_read)

    def test_read_keeps_the_first_read_time(self):
        note = self.own().get(title="Событие 0")
        self.post(action="read", id=note.pk)
        note.refresh_from_db()
        first = note.read_at
        self.post(action="read", id=note.pk)
        note.refresh_from_db()

        self.assertEqual(note.read_at, first)

    def test_delete(self):
        note = self.own().get(title="Событие 0")
        self.post(action="delete", id=note.pk)

        self.assertFalse(Notification.objects.filter(pk=note.pk).exists())

    def test_cannot_touch_somebody_elses_notification(self):
        foreign = Notification.objects.get(user=self.admin)

        for action in ("read", "delete", "open"):
            self.post(action=action, id=foreign.pk)

        foreign.refresh_from_db()

        self.assertFalse(foreign.is_read)

    def test_open_marks_read_and_redirects_inside_the_site(self):
        note = self.own().get(title="Событие 0")
        response = self.post(action="open", id=note.pk)

        self.assertRedirects(
            response, "/groups/", fetch_redirect_response=False
        )
        note.refresh_from_db()

        self.assertTrue(note.is_read)

    def test_open_never_leaves_the_site(self):
        for bad in ("https://evil.example/", "//evil.example/", ""):
            note = Notification.objects.create(
                user=self.user, kind=NOTE_SCHEDULE, title="bad", url=bad
            )
            response = self.post(action="open", id=note.pk)

            self.assertRedirects(
                response, self.url, fetch_redirect_response=False
            )

    def test_read_all_and_delete_read(self):
        self.post(action="read_all")

        self.assertEqual(self.own().filter(read_at__isnull=True).count(), 0)
        self.assertEqual(
            Notification.objects.get(user=self.admin).read_at, None
        )

        self.post(action="delete_read")

        self.assertEqual(self.own().count(), 0)
        self.assertEqual(Notification.objects.count(), 1)

    def test_unread_stay_when_deleting_read(self):
        self.own().filter(title="Оценка").update(read_at=timezone.now())
        self.post(action="delete_read")

        self.assertEqual(self.own().count(), 3)

    def test_unknown_action_and_bad_id_do_nothing(self):
        self.post(action="boom", id="1")
        self.post(action="delete", id="abc")
        self.post(action="delete")

        self.assertEqual(self.own().count(), 4)

    def test_next_is_limited_to_the_notifications_page(self):
        note = self.own().get(title="Событие 0")

        for target in ("https://evil.example/", "//evil.example",
                       "/groups/"):
            response = self.post(action="read", id=note.pk, next=target)

            self.assertRedirects(
                response, self.url, fetch_redirect_response=False
            )

        response = self.post(
            action="read", id=note.pk, next=f"{self.url}?unread=1"
        )

        self.assertRedirects(
            response, f"{self.url}?unread=1", fetch_redirect_response=False
        )

    def test_get_does_not_change_anything(self):
        self.client.get(self.url, {"action": "read_all"})

        self.assertEqual(self.own().filter(read_at__isnull=True).count(), 4)

    def test_every_kind_has_a_label(self):
        self.assertEqual(
            [value for value, _ in NOTE_KIND_CHOICES],
            ["schedule", "mark", "note", "exam", "practice", "system"],
        )


class BellTests(NotifyBase):
    def test_no_bell_for_anonymous(self):
        response = self.client.get(reverse("login"))

        self.assertNotContains(response, "nav-bell")

    def test_bell_without_unread_has_no_badge(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("groups"))

        self.assertContains(response, 'class="nav-bell')
        self.assertContains(response, f'href="{reverse("notifications")}"')
        self.assertNotContains(response, "nav-bell-count")

    def test_bell_shows_unread_count(self):
        notifications.notify([self.user], NOTE_MARK, "a")
        notifications.notify([self.user], NOTE_MARK, "b")
        self.client.force_login(self.user)
        response = self.client.get(reverse("groups"))

        self.assertContains(response, '<span class="nav-bell-count">2</span>')
        self.assertContains(response, "непрочитанных 2")

    def test_bell_caps_at_99(self):
        Notification.objects.bulk_create([
            Notification(user=self.user, kind=NOTE_MARK, title="x")
            for _ in range(120)
        ])
        self.client.force_login(self.user)
        response = self.client.get(reverse("groups"))

        self.assertContains(response, "99+")

    def test_read_notifications_do_not_count(self):
        notifications.notify([self.user], NOTE_MARK, "a")
        Notification.objects.update(read_at=timezone.now())
        self.client.force_login(self.user)
        response = self.client.get(reverse("groups"))

        self.assertNotContains(response, "nav-bell-count")

    def test_bell_is_highlighted_on_its_page(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("notifications"))

        self.assertContains(response, "nav-bell is-current")


class NotificationStyleTests(NotifyBase):
    def test_css_has_the_classes_the_template_uses(self):
        from pathlib import Path

        root = Path(__file__).parent
        css = (root / "static" / "style.css").read_text(encoding="utf-8")
        html = (root / "templates" / "notifications.html").read_text(
            encoding="utf-8"
        )

        for name in (
            "nav-bell", "nav-bell-count", "notes-list", "note-item",
            "note-btn", "note-btn-light", "note-btn-danger", "note-kind",
            "note-dot", "note-empty",
        ):
            self.assertIn(f".{name}", css)

        self.assertNotIn('class="button', html)
