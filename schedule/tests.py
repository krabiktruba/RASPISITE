import re
from datetime import date, time, timedelta
from io import StringIO
from pathlib import Path
from unittest import mock
from urllib.parse import quote, urlencode

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.messages import constants as message_levels
from django.contrib.messages import get_messages
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from diary.models import Mark

from . import registration as reg
from .access import (
    full_name,
    home_group_id,
    own_group_id,
    own_teacher_id,
    real_teachers,
    set_group,
    set_role,
    user_role,
)
from .forms import MAX_FAILED_LOGINS
from .gmail import normalize_gmail
from .group_names import check_group_name, is_standard_name
from .models import (
    ROLE_ADMIN,
    ROLE_TEACHER,
    BreakHours,
    Calendar,
    Course,
    Day,
    Duty,
    Group,
    GroupTag,
    Pair,
    PairGroup,
    Profile,
    ScheduleChange,
    Semester,
    Shift,
    StudyHours,
    Teacher,
    TeacherTag,
    Weekday,
)
from .names import person_html, short_name, split_name
from .tags import (
    TAG_COLOR_DEFAULT,
    build_tag_css,
    color_class,
    normalize_color,
    text_color,
)

MONDAY = date(2026, 10, 19)
SUNDAY = date(2026, 10, 18)
PASSWORD = "Str0ng-pass-12345"


def fake_today(value):
    """Подменяет «сегодня» на нужную дату."""
    return mock.patch(
        "schedule.views.timezone.localdate",
        return_value=value,
    )


def tag_code(name):
    """Код факультета для тестов: две заглавные русские буквы из названия.

    Одно и то же название всегда даёт один код, разные — почти всегда
    разные.
    """
    import zlib

    alphabet = "АБВГДЕЖЗИКЛМНОПРСТУФХЦЧШЭЮЯ"
    number = zlib.crc32(name.encode("utf-8")) % (len(alphabet) ** 2)

    return alphabet[number // len(alphabet)] + alphabet[number % len(alphabet)]


def make_pair(group, teacher, name):
    """Пара, привязанная к группе (пары самостоятельные, связь отдельная)."""
    pair = Pair.objects.create(
        teacher=teacher, pair_name=name,
        faculty=group.group_tag, course=group.group_course,
    )
    PairGroup.objects.create(pair=pair, group=group)

    return pair


def make_teacher(name, email):
    """Преподаватель с учётной записью (как после формы «Пользователи»)."""
    user = get_user_model().objects.create_user(
        email, email=email, password=PASSWORD
    )
    teacher = Teacher.objects.create(teacher_name=name)
    Profile.objects.create(user=user, role=ROLE_TEACHER, teacher=teacher)

    return teacher


class BaseTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        names = [
            "Понедельник", "Вторник", "Среда",
            "Четверг", "Пятница", "Суббота",
        ]

        for number, name in enumerate(names, start=1):
            Weekday.objects.create(weekday_id=number, weekday_name=name)

        cls.course = Course.objects.create(course_id=1)
        cls.shift = Shift.objects.create(shift_id=1)

        StudyHours.objects.create(
            shift=cls.shift,
            pair_number=1,
            pair_start_time=time(8, 30),
            pair_end_time=time(10, 0),
        )

        cls.teacher = make_teacher("Иванов И. И.", "teacherivanov@gmail.com")

        cls.faculty = GroupTag.objects.create(
            code="ТТ", tag_name="Тестовый факультет"
        )

        cls.group = Group.objects.create(
            group_tag=cls.faculty,
            group_name="А-01",
            group_course=cls.course,
            shift=cls.shift,
        )

        pair = cls.pair = make_pair(cls.group, cls.teacher, "Математика")

        # Понедельник, первая пара
        Day.objects.create(
            group=cls.group,
            pair=pair,
            pair_number=1,
            weekday=Weekday.objects.get(pk=1),
        )

        User = get_user_model()
        cls.user = User.objects.create_user("student", password=PASSWORD)
        cls.admin = User.objects.create_user(
            "admin2", password=PASSWORD, is_staff=True
        )


class AuthTests(BaseTestCase):
    def test_anonymous_is_redirected_to_login(self):
        for name in ("groups", "teachers", "calendar", "workshop"):
            response = self.client.get(reverse(name))

            self.assertRedirects(
                response,
                f"{reverse('login')}?next={reverse(name)}",
            )

    def test_home_opens_main_page(self):
        self.client.force_login(self.user)
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "mainpage.html")

    def test_home_requires_login(self):
        response = self.client.get("/")

        self.assertRedirects(
            response,
            f"{reverse('login')}?next=/",
            fetch_redirect_response=False,
        )

    def test_brand_link_leads_to_main_page(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("groups"))

        self.assertContains(response, 'href="/" class="brand"')

    def test_workshop_is_staff_only(self):
        self.client.force_login(self.user)
        self.assertEqual(
            self.client.get(reverse("workshop")).status_code, 403
        )

        self.client.force_login(self.admin)
        self.assertEqual(
            self.client.get(reverse("workshop")).status_code, 200
        )


class GmailNormalizeTests(TestCase):
    """Проверка и приведение адреса Gmail к единому виду."""

    def test_case_spaces_and_dots_are_normalized(self):
        self.assertEqual(
            normalize_gmail("  Ivan.Petrov77@Gmail.COM "),
            "ivanpetrov77@gmail.com",
        )

    def test_googlemail_is_gmail(self):
        self.assertEqual(
            normalize_gmail("ivanpetrov77@googlemail.com"),
            "ivanpetrov77@gmail.com",
        )

    def test_bad_addresses_are_rejected(self):
        bad = [
            "",
            "   ",
            "ivanpetrov77",
            "ivanpetrov77@",
            "@gmail.com",
            "ivan@petrov77@gmail.com",
            "ivanpetrov77@yahoo.com",
            "ivanpetrov77@gmail.com.ru",
            "ivanpetrov77@mail.gmail.com",
            "ivanpetrov77+tag@gmail.com",
            "iv..anpetrov@gmail.com",
            ".ivanpetrov@gmail.com",
            "ivanpetrov.@gmail.com",
            "ivan@gmail.com",
            "a" * 31 + "@gmail.com",
            "иванпетров@gmail.com",
            "ivan petrov@gmail.com",
            "ivan_petrov@gmail.com",
            "a" * 250 + "@gmail.com",
        ]

        for value in bad:
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    normalize_gmail(value)

    def test_none_is_rejected(self):
        with self.assertRaises(ValidationError):
            normalize_gmail(None)


class LoginTests(TestCase):
    """Вход по почте Gmail, без регистрации."""

    EMAIL = "ivanpetrov77@gmail.com"

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            self.EMAIL, password=PASSWORD
        )

    def tearDown(self):
        cache.clear()

    def login(self, username, password=PASSWORD):
        return self.client.post(reverse("login"), {
            "username": username,
            "password": password,
        })

    def is_logged_in(self):
        return self.client.get(reverse("groups")).status_code == 200

    def test_login_and_logout(self):
        response = self.login(self.EMAIL)

        self.assertRedirects(
            response, reverse("groups"), fetch_redirect_response=False
        )
        self.assertTrue(self.is_logged_in())

        self.client.post(reverse("logout"))

        self.assertFalse(self.is_logged_in())

    def test_case_and_dots_do_not_matter(self):
        for variant in (
            "IVANPETROV77@GMAIL.COM",
            "ivan.petrov77@gmail.com",
            "  Ivan.Petrov77@Gmail.com ",
            "ivanpetrov77@googlemail.com",
        ):
            with self.subTest(variant=variant):
                self.client.post(reverse("logout"))
                response = self.login(variant)

                self.assertRedirects(
                    response,
                    reverse("groups"),
                    fetch_redirect_response=False,
                )
                self.assertTrue(self.is_logged_in())

    def test_not_gmail_is_rejected_even_with_right_password(self):
        get_user_model().objects.create_user(
            "student@mail.ru", password=PASSWORD
        )

        response = self.login("student@mail.ru")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Вход возможен только с почтой Gmail")
        self.assertFalse(self.is_logged_in())

    def test_bad_format_messages(self):
        for value, text in (
            ("ivanpetrov77", "Введите адрес вида имя@gmail.com."),
            ("ivanpetrov77@mail.ru", "только с почтой Gmail"),
            ("ivanpetrov77+x@gmail.com", "знака «+»"),
        ):
            with self.subTest(value=value):
                response = self.login(value)

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, text)

    def test_wrong_password_and_unknown_user_look_the_same(self):
        wrong = self.login(self.EMAIL, "wrong-password")
        unknown = self.login("nobodyhere77@gmail.com")

        for response in (wrong, unknown):
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Неверная почта или пароль.")

        self.assertFalse(self.is_logged_in())

    def test_empty_fields(self):
        response = self.login("", "")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.is_logged_in())

    def test_inactive_user_cannot_log_in(self):
        self.user.is_active = False
        self.user.save()

        response = self.login(self.EMAIL)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.is_logged_in())

    def test_too_many_failures_lock_login(self):
        for _ in range(MAX_FAILED_LOGINS):
            self.login(self.EMAIL, "wrong-password")

        response = self.login(self.EMAIL)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Слишком много неудачных попыток")
        self.assertFalse(self.is_logged_in())

    def test_lock_is_per_address(self):
        for _ in range(MAX_FAILED_LOGINS):
            self.login(self.EMAIL, "wrong-password")

        other = "second.user77@gmail.com"
        get_user_model().objects.create_user(
            "seconduser77@gmail.com", password=PASSWORD
        )

        response = self.login(other)

        self.assertRedirects(
            response, reverse("groups"), fetch_redirect_response=False
        )

    def test_success_resets_failures(self):
        for _ in range(MAX_FAILED_LOGINS - 1):
            self.login(self.EMAIL, "wrong-password")

        self.login(self.EMAIL)
        self.client.post(reverse("logout"))

        for _ in range(MAX_FAILED_LOGINS - 1):
            self.login(self.EMAIL, "wrong-password")

        self.assertRedirects(
            self.login(self.EMAIL),
            reverse("groups"),
            fetch_redirect_response=False,
        )

    def test_empty_password_does_not_reset_failures(self):
        for _ in range(MAX_FAILED_LOGINS):
            self.login(self.EMAIL, "wrong-password")

        self.login(self.EMAIL, "")

        self.assertContains(
            self.login(self.EMAIL), "Слишком много неудачных попыток"
        )

    def test_login_page_asks_for_gmail(self):
        page = self.client.get(reverse("login"))

        self.assertContains(page, "Почта Gmail")
        self.assertContains(page, 'type="email"')

    def test_login_page_links_to_registration(self):
        page = self.client.get(reverse("login"))

        self.assertContains(page, reverse("register"))
        self.assertContains(page, "Зарегистрироваться")
        self.assertNotContains(page, "Регистрации нет")

    def test_logged_in_user_skips_login_page(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("login"))

        self.assertRedirects(
            response, reverse("groups"), fetch_redirect_response=False
        )


class SetLoginCommandTests(TestCase):
    """Команда переноса старых логинов на Gmail."""

    def run_command(self, *args):
        out = StringIO()
        call_command("set_login", *args, stdout=out)

        return out.getvalue()

    def test_renames_user(self):
        User = get_user_model()
        User.objects.create_user("oldadmin", password=PASSWORD)

        self.run_command("oldadmin", "Admin.Boss77@gmail.com")

        user = User.objects.get(username="adminboss77@gmail.com")
        self.assertEqual(user.email, "adminboss77@gmail.com")
        self.assertTrue(user.check_password(PASSWORD))

    def test_rejects_not_gmail(self):
        get_user_model().objects.create_user("oldadmin")

        with self.assertRaises(CommandError):
            self.run_command("oldadmin", "boss@mail.ru")

    def test_rejects_taken_login(self):
        User = get_user_model()
        User.objects.create_user("oldadmin")
        User.objects.create_user("bossboss77@gmail.com")

        with self.assertRaises(CommandError):
            self.run_command("oldadmin", "boss.boss77@gmail.com")

    def test_unknown_user(self):
        with self.assertRaises(CommandError):
            self.run_command("nobody", "bossboss77@gmail.com")

    def test_list_shows_only_old_logins(self):
        User = get_user_model()
        User.objects.create_user("oldadmin")
        User.objects.create_user("bossboss77@gmail.com")

        out = self.run_command("--list")

        self.assertIn("oldadmin", out)
        self.assertNotIn("bossboss77@gmail.com", out)


class CalendarTests(BaseTestCase):
    def setUp(self):
        self.client.force_login(self.user)

    def test_month_matches_real_calendar(self):
        with fake_today(MONDAY):
            response = self.client.get(
                reverse("calendar"), {"year": 2026, "month": 10}
            )

        self.assertEqual(response.status_code, 200)

        weeks = response.context["calendar_weeks"]
        self.assertEqual(len(weeks), 5)

        # 1 октября 2026 — четверг
        self.assertEqual(weeks[0][3]["number"], 1)
        self.assertTrue(weeks[0][3]["in_month"])
        self.assertFalse(weeks[0][0]["in_month"])

        # Строки таблицы Calendar создаются с верным днём недели
        self.assertTrue(Calendar.objects.exists())

        for record in Calendar.objects.all():
            self.assertEqual(record.weekday, record.date.isoweekday())

    def test_wrong_weekday_is_fixed(self):
        Calendar.objects.create(date=date(2026, 10, 1), weekday=1)
        Calendar.objects.filter(date=date(2026, 10, 1)).update(weekday=1)

        with fake_today(MONDAY):
            self.client.get(
                reverse("calendar"), {"year": 2026, "month": 10}
            )

        self.assertEqual(
            Calendar.objects.get(date=date(2026, 10, 1)).weekday, 4
        )

    def test_holiday_is_shown(self):
        Calendar.objects.create(
            date=date(2026, 10, 20),
            weekday=2,
            is_holiday=True,
            holiday_name="Тестовый праздник",
        )

        with fake_today(MONDAY):
            response = self.client.get(
                reverse("calendar"), {"year": 2026, "month": 10}
            )

        self.assertContains(response, "Тестовый праздник")

    def test_today_is_marked(self):
        with fake_today(MONDAY):
            response = self.client.get(
                reverse("calendar"), {"year": 2026, "month": 10}
            )

        marked = [
            cell
            for week in response.context["calendar_weeks"]
            for cell in week
            if cell["is_today"]
        ]

        self.assertEqual(len(marked), 1)
        self.assertEqual(marked[0]["iso"], "2026-10-19")

    def test_invalid_params_fall_back_to_today(self):
        with fake_today(MONDAY):
            response = self.client.get(
                reverse("calendar"), {"year": "abc", "month": 99}
            )

        self.assertEqual(response.context["month"], 10)
        self.assertEqual(response.context["year"], 2026)


class DatesNextToWeekdaysTests(BaseTestCase):
    def setUp(self):
        self.client.force_login(self.user)

    def test_groups_tabs_have_dates(self):
        with fake_today(MONDAY):
            response = self.client.get(
                reverse("groups"), {"date": "2026-10-21"}
            )

        tabs = response.context["week_tabs"]

        self.assertEqual(tabs[0]["label"], "19 окт")
        self.assertEqual(tabs[2]["label"], "21 окт")
        self.assertTrue(tabs[2]["is_selected"])
        self.assertTrue(tabs[0]["is_today"])

    def test_group_schedule_cards_have_dates(self):
        with fake_today(MONDAY):
            response = self.client.get(
                reverse("group_schedule", args=[self.group.pk])
            )

        days = response.context["schedule_days"]

        self.assertEqual(days[0]["label"], "19 окт")
        self.assertEqual(days[5]["label"], "24 окт")
        self.assertContains(response, "19 окт")
        self.assertContains(response, "Математика")


class PaginationTests(BaseTestCase):
    def setUp(self):
        self.client.force_login(self.user)

        for number in range(2, 8):
            Group.objects.create(
                group_tag=self.faculty,
                group_name=f"Б-{number:02d}",
                group_course=self.course,
                shift=self.shift,
            )

    def test_first_and_second_page(self):
        with fake_today(MONDAY):
            first = self.client.get(reverse("groups"))
            second = self.client.get(reverse("groups"), {"page": 2})

        self.assertEqual(len(first.context["schedule_groups"]), 6)
        self.assertEqual(len(second.context["schedule_groups"]), 1)
        self.assertTrue(first.context["page_obj"].has_next())

    def test_bad_page_number_does_not_fail(self):
        with fake_today(MONDAY):
            response = self.client.get(reverse("groups"), {"page": "zzz"})
            far = self.client.get(reverse("groups"), {"page": 999})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(far.context["page_obj"].number, 2)


class TeachersWeekTests(BaseTestCase):
    """Страница преподавателей всегда показывает неделю."""

    def setUp(self):
        self.client.force_login(self.user)

    def test_default_is_current_week(self):
        with fake_today(MONDAY):
            response = self.client.get(reverse("teachers"))

        days = response.context["schedule_days"]
        self.assertEqual(len(days), 6)
        self.assertEqual(days[0]["label"], "19 окт")
        self.assertEqual(days[-1]["label"], "24 окт")

        lessons = days[0]["pairs"][0]["lessons"]
        self.assertEqual(lessons[0]["subject"], "Математика")

    def test_today_is_highlighted(self):
        with fake_today(MONDAY):
            response = self.client.get(reverse("teachers"))

        flags = [day["is_today"] for day in response.context["schedule_days"]]
        self.assertEqual(flags, [True, False, False, False, False, False])

    def test_no_day_week_switch(self):
        with fake_today(MONDAY):
            response = self.client.get(reverse("teachers"))

        self.assertNotContains(response, "view-switch")
        self.assertNotIn("view_mode", response.context)

    def test_view_parameter_is_ignored(self):
        with fake_today(MONDAY):
            response = self.client.get(
                reverse("teachers"), {"view": "day"}
            )

        self.assertEqual(len(response.context["schedule_days"]), 6)

    def test_sunday_shows_week_that_ended(self):
        with fake_today(SUNDAY):
            response = self.client.get(reverse("teachers"))

        days = response.context["schedule_days"]
        self.assertEqual(len(days), 6)
        self.assertEqual(days[-1]["label"], "17 окт")

    def test_holiday_is_marked_in_week(self):
        Calendar.objects.create(
            date=MONDAY,
            weekday=1,
            is_holiday=True,
            holiday_name="Тестовый праздник",
        )

        with fake_today(MONDAY):
            response = self.client.get(reverse("teachers"))

        monday = response.context["schedule_days"][0]
        self.assertIn("Тестовый праздник", monday["off_reason"])

    def test_other_date_shows_its_week(self):
        with fake_today(SUNDAY):
            response = self.client.get(
                reverse("teachers"), {"date": "2026-10-21"}
            )

        days = response.context["schedule_days"]
        self.assertEqual(days[0]["label"], "19 окт")
        self.assertEqual(
            days[0]["pairs"][0]["lessons"][0]["subject"], "Математика"
        )

    def test_navigation_moves_by_week(self):
        with fake_today(MONDAY):
            response = self.client.get(reverse("teachers"))

        self.assertIn("date=2026-10-12", response.context["prev_url"])
        self.assertIn("date=2026-10-26", response.context["next_url"])
        self.assertNotIn("date=", response.context["today_url"])


class RolesTests(BaseTestCase):
    def test_users_page_is_staff_only(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("users")).status_code, 403)

        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("users")).status_code, 200)

    def test_admin_sets_teacher_role(self):
        self.client.force_login(self.admin)

        self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": self.user.pk,
            "role": ROLE_TEACHER,
        })

        user = get_user_model().objects.get(pk=self.user.pk)

        self.assertEqual(user_role(user), ROLE_TEACHER)
        self.assertIsNotNone(own_teacher_id(user))
        self.assertNotEqual(own_teacher_id(user), self.teacher.pk)
        self.assertFalse(user.is_staff)

    def test_teacher_role_without_choice_creates_teacher_from_name(self):
        self.client.force_login(self.admin)
        self.user.last_name = "Сидоров"
        self.user.first_name = "Сидор"
        self.user.save()

        self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": self.user.pk,
            "role": ROLE_TEACHER,
        })

        user = get_user_model().objects.get(pk=self.user.pk)
        teacher = Teacher.objects.get(pk=own_teacher_id(user))

        self.assertEqual(teacher.teacher_name, "Сидоров Сидор")
        self.assertIn(teacher, real_teachers())

    def test_teacher_field_is_ignored(self):
        """Привязка к старому преподавателю убрана: поле игнорируется."""
        self.client.force_login(self.admin)

        self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": self.user.pk,
            "role": ROLE_TEACHER,
            "teacher": self.teacher.pk,
        })

        user = get_user_model().objects.get(pk=self.user.pk)

        self.assertNotEqual(own_teacher_id(user), self.teacher.pk)
        self.assertIsNotNone(own_teacher_id(user))

    def test_admin_role_sets_staff_and_can_be_removed(self):
        self.client.force_login(self.admin)

        self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": self.user.pk,
            "role": ROLE_ADMIN,
        })

        user = get_user_model().objects.get(pk=self.user.pk)
        self.assertTrue(user.is_staff)

        self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": self.user.pk,
            "role": "student",
        })

        user = get_user_model().objects.get(pk=self.user.pk)
        self.assertFalse(user.is_staff)
        self.assertEqual(user_role(user), "student")

    def test_cannot_change_own_role_or_superuser(self):
        superuser = get_user_model().objects.create_superuser(
            "root", password=PASSWORD
        )
        self.client.force_login(self.admin)

        self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": self.admin.pk,
            "role": "student",
        })
        self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": superuser.pk,
            "role": "student",
        })

        self.assertTrue(
            get_user_model().objects.get(pk=self.admin.pk).is_staff
        )
        self.assertTrue(
            get_user_model().objects.get(pk=superuser.pk).is_staff
        )

    def test_student_cannot_change_roles(self):
        self.client.force_login(self.user)

        response = self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": self.user.pk,
            "role": ROLE_ADMIN,
        })

        self.assertEqual(response.status_code, 403)
        self.assertFalse(
            get_user_model().objects.get(pk=self.user.pk).is_staff
        )

    def test_access_codes_are_gone(self):
        self.client.force_login(self.admin)

        self.assertEqual(self.client.get("/code/").status_code, 404)

        page = self.client.get(reverse("users"))
        self.assertNotContains(page, "код доступа")
        self.assertNotContains(page, "Новый код")

        self.client.force_login(self.user)
        page = self.client.get(reverse("groups"))
        self.assertNotContains(page, "Ввести код")

    def test_teacher_sees_own_schedule_by_default(self):
        second = Teacher.objects.create(teacher_name="Петров П. П.")
        set_role(self.user, ROLE_TEACHER, second)
        self.client.force_login(
            get_user_model().objects.get(pk=self.user.pk)
        )

        with fake_today(MONDAY):
            response = self.client.get(reverse("teachers"))

        self.assertEqual(response.context["selected_teacher_id"], second.pk)


class GroupEditTests(BaseTestCase):
    def url(self):
        return reverse("group_edit", args=[self.group.pk])

    def test_staff_only(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.assertEqual(self.client.post(self.url(), {}).status_code, 403)

    def test_form_shows_current_assignment(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 200)

        monday = response.context["edit_days"][0]
        self.assertEqual(monday["rows"][0]["selected"], self.pair.pk)
        self.assertIsNone(monday["rows"][1]["selected"])

    def test_save_assigns_and_clears(self):
        self.client.force_login(self.admin)

        response = self.client.post(self.url(), {
            "cell_1_1": self.pair.pk,
            "cell_2_3": self.pair.pk,
        })

        self.assertRedirects(response, self.url() + "?from=2000-01-01")
        self.assertEqual(Day.objects.filter(group=self.group).count(), 2)
        self.assertTrue(
            Day.objects.filter(
                group=self.group, weekday_id=2, pair_number=3
            ).exists()
        )

        # Пустая форма очищает расписание
        self.client.post(self.url(), {})
        self.assertEqual(Day.objects.filter(group=self.group).count(), 0)

    def test_teacher_in_two_places_is_saved_with_a_warning(self):
        other_group = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01",
            group_course=self.course,
            shift=self.shift,
        )
        other_pair = make_pair(other_group, self.teacher, "Физика")
        Day.objects.create(
            group=other_group,
            pair=other_pair,
            pair_number=2,
            weekday=Weekday.objects.get(pk=2),
        )

        self.client.force_login(self.admin)
        response = self.client.post(self.url(), {
            "cell_2_2": self.pair.pk,
        }, follow=True)

        self.assertContains(response, "Расписание группы сохранено.")
        self.assertContains(response, "Совпадение у преподавателя")
        self.assertContains(response, "в это же время ведёт занятие")
        self.assertContains(response, "Б-01")
        self.assertTrue(
            Day.objects.filter(
                group=self.group, weekday_id=2, pair_number=2
            ).exists()
        )

    def test_editor_offers_only_attached_pairs(self):
        other_group = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01", group_course=self.course, shift=self.shift,
        )
        make_pair(other_group, self.teacher, "Физика")
        self.client.force_login(self.admin)

        response = self.client.get(self.url())

        self.assertEqual(
            [pair.pair_name for pair in response.context["pair_options"]],
            ["Математика"],
        )
        self.assertEqual(response.context["attached_count"], 1)

    def test_shared_pair_can_stand_in_two_groups(self):
        other_group = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01", group_course=self.course, shift=self.shift,
        )
        PairGroup.objects.create(pair=self.pair, group=other_group)
        self.client.force_login(self.admin)

        self.client.post(self.url(), {"cell_3_1": self.pair.pk})
        self.client.post(
            reverse("group_edit", args=[other_group.pk]),
            {"cell_3_1": self.pair.pk},
        )

        self.assertEqual(Day.objects.filter(pair=self.pair, weekday_id=3).count(), 2)

    def test_group_without_pairs_explains_what_to_do(self):
        lonely = Group.objects.create(
            group_tag=self.faculty,
            group_name="В-01", group_course=self.course, shift=self.shift,
        )
        self.client.force_login(self.admin)

        response = self.client.get(reverse("group_edit", args=[lonely.pk]))

        self.assertContains(response, "не привязано ни одной пары")

    def test_unattached_pair_still_in_schedule_stays_in_list(self):
        PairGroup.objects.all().delete()
        self.client.force_login(self.admin)

        response = self.client.get(self.url())

        self.assertEqual(len(response.context["pair_options"]), 1)
        self.assertContains(response, "(не привязана)")

    def test_foreign_pair_is_rejected(self):
        other_group = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-01",
            group_course=self.course,
            shift=self.shift,
        )
        foreign = make_pair(other_group, Teacher.objects.create(teacher_name="Сидоров С. С."), "Химия")

        self.client.force_login(self.admin)
        response = self.client.post(self.url(), {
            "cell_3_1": foreign.pk,
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "недопустимая пара")
        self.assertEqual(
            Day.objects.filter(group=self.group, weekday_id=3).count(), 0
        )


STUDENT_PASSWORD = "Parol-Krepkiy-77"


class NewUserCreateTests(BaseTestCase):
    """Создание студента и преподавателя на странице «Пользователи»."""

    def setUp(self):
        self.client.force_login(self.admin)
        self.second = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02",
            group_course=self.course,
            shift=self.shift,
        )

    def post_user(self, page=None, **overrides):
        data = {
            "role": "student",
            "last_name": "Иванов",
            "first_name": "Иван",
            "patronymic": "Иванович",
            "username": "ivanov77@gmail.com",
            "password": STUDENT_PASSWORD,
            "group": self.group.pk,
        }
        data.update(overrides)
        data = {f"new_user-{name}": value for name, value in data.items()}
        data["action"] = "create_user"

        if page is not None:
            data["page"] = page

        return self.client.post(reverse("users"), data)

    def get_user(self, username="ivanov77@gmail.com"):
        return get_user_model().objects.get(username=username)

    def exists(self, username="ivanov77@gmail.com"):
        return get_user_model().objects.filter(username=username).exists()

    # --- студент ----------------------------------------------------------

    def test_admin_creates_student(self):
        response = self.post_user()
        student = self.get_user()

        # После создания список открывается с подсветкой нового пользователя
        self.assertRedirects(
            response, f"{reverse('users')}?new={student.pk}"
        )
        self.assertTrue(student.check_password(STUDENT_PASSWORD))
        self.assertFalse(student.is_staff)
        self.assertEqual(student.last_name, "Иванов")
        self.assertEqual(student.first_name, "Иван")
        self.assertEqual(student.email, "ivanov77@gmail.com")
        self.assertEqual(student.profile.patronymic, "Иванович")
        self.assertEqual(user_role(student), "student")
        self.assertEqual(own_group_id(student), self.group.pk)
        self.assertEqual(full_name(student), "Иванов Иван Иванович")

        # Новый студент может войти со своими данными
        self.assertIsNotNone(
            authenticate(
                username="ivanov77@gmail.com", password=STUDENT_PASSWORD
            )
        )

    def test_patronymic_is_optional(self):
        self.post_user(patronymic="")

        student = self.get_user()
        self.assertEqual(student.profile.patronymic, "")
        self.assertEqual(full_name(student), "Иванов Иван")

    def test_student_requires_group(self):
        response = self.post_user(group="")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["new_user_form"].errors["group"])
        self.assertFalse(self.exists())

    def test_unknown_group_is_rejected(self):
        response = self.post_user(group=9999)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.exists())

    def test_student_may_join_group_with_curator(self):
        self.group.group_curator = self.teacher
        self.group.save()

        self.post_user()

        self.assertEqual(own_group_id(self.get_user()), self.group.pk)

    # --- преподаватель ----------------------------------------------------

    def test_admin_creates_teacher_without_group(self):
        response = self.post_user(
            role="teacher",
            last_name="Петров",
            first_name="Пётр",
            patronymic="Петрович",
            username="petrov77@gmail.com",
            group="",
        )

        user = self.get_user("petrov77@gmail.com")

        self.assertRedirects(response, f"{reverse('users')}?new={user.pk}")
        self.assertEqual(user_role(user), ROLE_TEACHER)
        self.assertFalse(user.is_staff)
        self.assertIsNone(user.profile.group_id)

        teacher = Teacher.objects.get(pk=own_teacher_id(user))
        self.assertEqual(teacher.teacher_name, "Петров Пётр Петрович")
        self.assertIn(teacher, real_teachers())
        self.assertIsNone(home_group_id(user))

    def test_teacher_becomes_curator_of_chosen_group(self):
        self.post_user(
            role="teacher",
            last_name="Петров",
            first_name="Пётр",
            patronymic="",
            username="petrov77@gmail.com",
            group=self.second.pk,
        )

        user = self.get_user("petrov77@gmail.com")
        self.second.refresh_from_db()

        self.assertEqual(self.second.group_curator_id, own_teacher_id(user))
        self.assertEqual(
            self.second.group_curator.teacher_name, "Петров Пётр"
        )
        self.assertEqual(home_group_id(user), self.second.pk)

    def test_teacher_cannot_take_group_that_has_curator(self):
        self.group.group_curator = self.teacher
        self.group.save()

        response = self.post_user(
            role="teacher",
            username="petrov77@gmail.com",
            group=self.group.pk,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "уже есть куратор")
        self.assertFalse(self.exists("petrov77@gmail.com"))
        self.assertEqual(
            Teacher.objects.filter(teacher_name__startswith="Иванов Иван").count(),
            0,
        )
        self.group.refresh_from_db()
        self.assertEqual(self.group.group_curator_id, self.teacher.pk)

    def test_new_teacher_can_log_in(self):
        self.post_user(
            role="teacher", username="petrov77@gmail.com", group=""
        )

        self.assertTrue(
            self.client_class().login(
                username="petrov77@gmail.com", password=STUDENT_PASSWORD
            )
        )

    # --- имена -------------------------------------------------------------

    def test_names_are_required(self):
        for name in ("last_name", "first_name"):
            with self.subTest(name=name):
                response = self.post_user(**{name: "   "})

                self.assertEqual(response.status_code, 200)
                self.assertTrue(
                    response.context["new_user_form"].errors[name]
                )
                self.assertFalse(self.exists())

    def test_bad_names_are_rejected(self):
        for bad in ("Ив4н", "Иван!", "Иван_", "<b>", "-Иван", "Иван-"):
            with self.subTest(bad=bad):
                response = self.post_user(first_name=bad)

                self.assertEqual(response.status_code, 200)
                self.assertTrue(
                    response.context["new_user_form"].errors["first_name"]
                )

        self.assertFalse(self.exists())

    def test_double_names_and_extra_spaces(self):
        self.post_user(
            last_name="  Римский   Корсаков ",
            first_name="Анна-Мария",
            patronymic="",
        )

        student = self.get_user()
        self.assertEqual(student.last_name, "Римский Корсаков")
        self.assertEqual(student.first_name, "Анна-Мария")

    def test_too_long_full_name_is_rejected(self):
        part = "а" * 60
        response = self.post_user(
            last_name=part, first_name=part, patronymic=part
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ФИО слишком длинное")
        self.assertFalse(self.exists())

    # --- логин, пароль -------------------------------------------------------

    def test_login_is_normalized_gmail(self):
        self.post_user(username=" Ivan.Ivanov77@GMAIL.com ")

        student = self.get_user("ivanivanov77@gmail.com")
        self.assertEqual(student.email, "ivanivanov77@gmail.com")

    def test_non_gmail_login_is_rejected(self):
        before = get_user_model().objects.count()

        for bad in ("ivanov", "ivanov77@mail.ru", "ivanov+x@gmail.com"):
            response = self.post_user(username=bad)

            self.assertEqual(response.status_code, 200)
            self.assertTrue(
                response.context["new_user_form"].errors["username"]
            )

        self.assertEqual(get_user_model().objects.count(), before)

    def test_duplicate_login_keeps_form(self):
        # Регистр и точки в адресе Gmail не важны
        get_user_model().objects.create_user("duplicate77@gmail.com")
        before = get_user_model().objects.count()

        response = self.post_user(username="Dupli.Cate77@Gmail.com")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Такой логин уже занят.")
        self.assertEqual(get_user_model().objects.count(), before)

        form = response.context["new_user_form"]
        self.assertEqual(form["username"].value(), "Dupli.Cate77@Gmail.com")
        self.assertEqual(form["last_name"].value(), "Иванов")
        self.assertEqual(form["group"].value(), str(self.group.pk))

        # Пароль обратно в страницу не попадает
        self.assertNotContains(response, STUDENT_PASSWORD)

    def test_weak_password_is_rejected(self):
        response = self.post_user(password="12345678")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["new_user_form"].errors["password"])
        self.assertFalse(self.exists())

    # --- роль и группа не сбрасываются -------------------------------------

    def test_success_message_does_not_contain_password(self):
        response = self.post_user()
        page = self.client.get(response.url)

        self.assertContains(page, "Студент Иванов Иван Иванович")
        self.assertContains(page, "добавлен в группу А-01")
        self.assertNotContains(page, STUDENT_PASSWORD)

    def test_role_and_group_stay_selected_after_adding_student(self):
        self.post_user(group=self.second.pk)

        form = self.client.get(reverse("users")).context["new_user_form"]

        self.assertEqual(form["role"].value(), "student")
        self.assertEqual(form["group"].value(), self.second.pk)

        # Остальные поля очищаются
        for name in ("last_name", "first_name", "patronymic", "username"):
            self.assertIn(form[name].value(), (None, ""))

        # Повторное обновление страницы ничего не сбрасывает
        form = self.client.get(reverse("users")).context["new_user_form"]
        self.assertEqual(form["group"].value(), self.second.pk)

    def test_teacher_role_stays_selected_but_group_does_not(self):
        self.post_user(
            role="teacher", username="petrov77@gmail.com", group=self.second.pk
        )

        form = self.client.get(reverse("users")).context["new_user_form"]

        self.assertEqual(form["role"].value(), "teacher")
        # Группа уже получила куратора, поэтому заново не предлагается
        self.assertIsNone(form["group"].value())

    def test_role_and_group_are_kept_after_error(self):
        self.post_user(group=self.second.pk, password="12345678")

        form = self.client.get(reverse("users")).context["new_user_form"]

        self.assertEqual(form["role"].value(), "student")
        self.assertEqual(form["group"].value(), self.second.pk)

    def test_group_choices_show_curators(self):
        self.group.group_curator = self.teacher
        self.group.save()

        page = self.client.get(reverse("users"))

        self.assertContains(page, "А-01 · куратор: Иванов И. И.")
        self.assertContains(page, "Б-02 · без куратора")

    def test_redirect_shows_the_new_user(self):
        response = self.post_user(page="3")

        self.assertRedirects(
            response, reverse("users") + f"?new={self.get_user().pk}"
        )

    # --- список пользователей --------------------------------------------

    def test_users_table_shows_short_name_with_full_name_on_hover(self):
        self.post_user()

        page = self.client.get(reverse("users"))

        self.assertContains(
            page,
            '<span class="person-name" title="Иванов Иван Иванович">'
            'Иванович И. И.</span>',
        )
        self.assertContains(page, "ivanov77@gmail.com")

    # --- доступ --------------------------------------------------------------

    def test_old_create_student_action_does_nothing(self):
        before = get_user_model().objects.count()

        response = self.client.post(reverse("users"), {
            "action": "create_student",
            "student-username": "ivanov77@gmail.com",
            "student-group": self.group.pk,
            "student-password": STUDENT_PASSWORD,
        }, follow=True)

        self.assertContains(response, "Неизвестное действие.")
        self.assertEqual(get_user_model().objects.count(), before)

    def test_non_staff_cannot_create(self):
        self.client.force_login(self.user)

        response = self.post_user()

        self.assertEqual(response.status_code, 403)
        self.assertFalse(self.exists())


class StudentGroupTests(BaseTestCase):
    """Привязка пользователей к группам и смена группы."""

    def setUp(self):
        self.client.force_login(self.admin)
        self.second = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02",
            group_course=self.course,
            shift=self.shift,
        )

    def change_group(self, user, group_value, **extra):
        return self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": user.pk,
            "group": group_value,
            **extra,
        }, follow=True)

    def fresh(self, user):
        return get_user_model().objects.get(pk=user.pk)

    def test_bind_student_without_profile(self):
        # Самостоятельно зарегистрированный пользователь не имеет профиля
        self.assertFalse(Profile.objects.filter(user=self.user).exists())

        self.change_group(self.user, self.group.pk)

        self.assertEqual(own_group_id(self.fresh(self.user)), self.group.pk)

    def test_change_group_any_time_and_unbind(self):
        self.change_group(self.user, self.group.pk)
        self.change_group(self.user, self.second.pk)
        self.assertEqual(own_group_id(self.fresh(self.user)), self.second.pk)

        self.change_group(self.user, "")
        self.assertIsNone(own_group_id(self.fresh(self.user)))

    def test_invalid_group_is_rejected(self):
        self.change_group(self.user, self.group.pk)

        response = self.change_group(self.user, "9999")

        self.assertContains(response, "Выберите группу из списка.")
        self.assertEqual(own_group_id(self.fresh(self.user)), self.group.pk)

    def test_only_students_have_groups(self):
        set_role(self.user, ROLE_TEACHER, self.teacher)

        response = self.change_group(self.user, self.group.pk)

        self.assertContains(response, "только студентам")
        self.assertIsNone(self.fresh(self.user).profile.group_id)

    def test_changing_role_clears_group(self):
        self.change_group(self.user, self.group.pk)

        self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": self.user.pk,
            "role": ROLE_TEACHER,
        })
        self.assertIsNone(self.fresh(self.user).profile.group_id)

        # Возврат в студенты не восстанавливает прежнюю группу
        self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": self.user.pk,
            "role": "student",
        })
        self.assertIsNone(own_group_id(self.fresh(self.user)))

    def test_only_students_get_group_form(self):
        set_group(self.user, self.group)
        teacher_user = get_user_model().objects.create_user(
            "teacher1", password=PASSWORD
        )
        set_role(teacher_user, ROLE_TEACHER, self.teacher)

        page = self.client.get(reverse("users"))
        rows = {row["user"].username: row for row in page.context["rows"]}

        self.assertTrue(rows["student"]["is_student"])
        self.assertEqual(rows["student"]["group"], self.group)
        self.assertFalse(rows["teacher1"]["is_student"])

    def test_menu_link_leads_to_own_group(self):
        set_group(self.user, self.second)
        self.client.force_login(self.fresh(self.user))

        page = self.client.get(reverse("groups"))

        self.assertContains(page, "Моё расписание")
        self.assertContains(
            page, reverse("group_schedule", args=[self.second.pk])
        )

    def test_menu_without_group(self):
        self.client.force_login(self.user)

        page = self.client.get(reverse("groups"))

        # Кнопка есть всегда, но без группы ведёт на «Группы на сегодня»
        self.assertContains(page, "Моё расписание")
        self.assertEqual(page.context["my_home_url"], reverse("groups"))
        self.assertNotContains(
            page, reverse("group_schedule", args=[1])
        )


class MenuScheduleLinkTests(BaseTestCase):
    """Пункт меню «Расписание» ведёт в группу пользователя, а не в группу 1."""

    def setUp(self):
        self.second = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02",
            group_course=self.course,
            shift=self.shift,
        )
        self.third = Group.objects.create(
            group_tag=self.faculty,
            group_name="В-03",
            group_course=self.course,
            shift=self.shift,
        )
        User = get_user_model()
        self.teacher_user = User.objects.create_user(
            "teacher1", password=PASSWORD
        )
        set_role(self.teacher_user, ROLE_TEACHER, self.teacher)

    def menu_link(self, user, group):
        self.client.force_login(user)
        page = self.client.get(reverse("teachers"))
        return page, reverse("group_schedule", args=[group.pk])

    def test_student_gets_own_group(self):
        set_group(self.user, self.third)
        self.assertEqual(home_group_id(self.user), self.third.pk)

        page, link = self.menu_link(self.user, self.third)

        self.assertContains(page, "Моё расписание")
        self.assertContains(page, f'href="{link}"')

    def test_teacher_gets_curated_group(self):
        self.third.group_curator = self.teacher
        self.third.save()
        self.assertEqual(home_group_id(self.teacher_user), self.third.pk)

        page, link = self.menu_link(self.teacher_user, self.third)

        self.assertContains(page, "Моё расписание")
        self.assertContains(page, f'href="{link}"')

    def test_teacher_with_several_groups_gets_first_by_name(self):
        for group in (self.third, self.second):
            group.group_curator = self.teacher
            group.save()

        self.assertEqual(home_group_id(self.teacher_user), self.second.pk)

    def test_teacher_without_group_gets_own_teacher_schedule(self):
        self.assertIsNone(home_group_id(self.teacher_user))
        self.client.force_login(self.teacher_user)

        page = self.client.get(reverse("teachers"))

        self.assertContains(page, "Моё расписание")
        self.assertEqual(
            page.context["my_home_url"],
            f"{reverse('teachers')}?teacher={self.teacher.pk}",
        )

    def test_curator_of_other_teacher_is_not_used(self):
        other = Teacher.objects.create(teacher_name="Петров П. П.")
        self.second.group_curator = other
        self.second.save()

        self.assertIsNone(home_group_id(self.teacher_user))

    def test_admin_and_student_without_group_have_no_group(self):
        self.assertIsNone(home_group_id(self.admin))
        self.assertIsNone(home_group_id(self.user))

    def test_anonymous_has_no_group(self):
        from django.contrib.auth.models import AnonymousUser

        self.assertIsNone(home_group_id(AnonymousUser()))

    def test_calendar_target_is_not_changed(self):
        # Число в календаре у преподавателя по-прежнему ведёт на «Преподавателей»
        self.third.group_curator = self.teacher
        self.third.save()
        self.client.force_login(self.teacher_user)

        page = self.client.get(reverse("calendar"))

        self.assertContains(page, reverse("teachers"))

    def test_login_page_has_no_group_link(self):
        page = self.client.get(reverse("login"))

        self.assertNotContains(page, "group_schedule")
        self.assertNotContains(page, "/groups/1/schedule/")


class GroupCuratorTests(BaseTestCase):
    """На странице групп виден куратор."""

    def setUp(self):
        self.client.force_login(self.user)

    def test_curator_name_is_shown(self):
        self.group.group_curator = self.teacher
        self.group.save()

        with fake_today(MONDAY):
            page = self.client.get(reverse("groups"))

        self.assertContains(page, "Куратор:")
        self.assertContains(page, "Иванов И. И.")
        self.assertNotContains(page, "не назначен")

    def test_group_without_curator(self):
        with fake_today(MONDAY):
            page = self.client.get(reverse("groups"))

        self.assertContains(page, "Куратор:")
        self.assertContains(page, "не назначен")

    def test_curators_do_not_add_queries_per_group(self):
        def count_queries():
            with fake_today(MONDAY):
                with CaptureQueriesContext(connection) as ctx:
                    self.client.get(reverse("groups"))
            return len(ctx)

        for number in range(2):
            Group.objects.create(
                group_tag=self.faculty,
                group_name=f"К-{number}",
                group_course=self.course,
                shift=self.shift,
                group_curator=self.teacher,
            )
        many = count_queries()

        for number in range(2, 5):
            Group.objects.create(
                group_tag=self.faculty,
                group_name=f"К-{number}",
                group_course=self.course,
                shift=self.shift,
                group_curator=self.teacher,
            )
        # Страница из шести групп (1 + 5) не требует больше запросов,
        # чем страница из трёх: куратор берётся тем же запросом
        self.assertEqual(count_queries(), many)


class WorkshopNoStudentsTests(BaseTestCase):
    """В Кузне нет ни студентов, ни преподавателей: их добавляют в «Пользователях»."""

    def setUp(self):
        self.client.force_login(self.admin)

    def test_no_student_or_teacher_card(self):
        response = self.client.get(reverse("workshop"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "<h2>Студенты</h2>")
        self.assertNotContains(response, "<h2>Преподаватели</h2>")
        self.assertNotIn("student_form", response.context)
        self.assertNotIn("teacher_form", response.context)
        self.assertNotIn("teacher", response.context["cards"])

    def test_add_student_action_does_nothing(self):
        before = get_user_model().objects.count()

        self.client.post(reverse("workshop"), {
            "action": "add_student",
            "student-username": "sidorov77@gmail.com",
            "student-group": self.group.pk,
            "student-password": STUDENT_PASSWORD,
        }, follow=True)

        self.assertEqual(get_user_model().objects.count(), before)

    def test_add_teacher_action_does_nothing(self):
        before = Teacher.objects.count()

        self.client.post(reverse("workshop"), {
            "action": "add_teacher",
            "teacher-teacher_name": "Новый Н. Н.",
            "teacher-teacher_tag": "",
        }, follow=True)

        self.assertEqual(Teacher.objects.count(), before)

    def test_teacher_edit_mode_does_not_exist(self):
        response = self.client.get(
            reverse("workshop"), {"edit": "teacher", "item": self.teacher.pk}
        )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            any(card["editing"] for card in response.context["cards"].values())
        )

    def test_users_are_created_on_users_page(self):
        response = self.client.post(reverse("users"), {
            "action": "create_user",
            "new_user-role": "student",
            "new_user-last_name": "Сидоров",
            "new_user-first_name": "Сидор",
            "new_user-patronymic": "",
            "new_user-username": "sidorov77@gmail.com",
            "new_user-group": self.group.pk,
            "new_user-password": STUDENT_PASSWORD,
        })

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            get_user_model().objects.filter(
                username="sidorov77@gmail.com"
            ).exists()
        )


class WorkshopLayoutTests(BaseTestCase):
    """Порядок столбцов Кузни: звонки, группы и пары, теги."""

    def test_columns_are_swapped(self):
        self.client.force_login(self.admin)

        html = self.client.get(reverse("workshop")).content.decode()

        bells = html.index("Расписание звонков")
        data = html.index("Импорт и экспорт")
        groups = html.index("<h2>Группы</h2>")
        pairs = html.index("<h2>Пары</h2>")
        tags = html.index("<h2>Факультеты</h2>")
        teacher_tags = html.index("<h2>Теги преподавателей</h2>")

        self.assertLess(bells, data)
        self.assertLess(data, groups)
        self.assertLess(groups, pairs)
        self.assertLess(pairs, tags)
        self.assertLess(tags, teacher_tags)
        self.assertLess(teacher_tags, html.index("<h2>Семестры</h2>"))
        self.assertNotIn("Типы тегов", html)


class TagColorHelpersTests(TestCase):
    """Проверка цвета тега и подбор цвета текста."""

    def test_normalize_color(self):
        self.assertEqual(normalize_color(" #FFAA00 "), "#ffaa00")

        for bad in ("", "red", "#12345", "#1234567", "ffaa00", "#gggggg",
                    "#ffaa00;}", "javascript:alert(1)"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    normalize_color(bad)

    def test_text_color_is_readable(self):
        self.assertEqual(text_color("#ffffff"), "#111827")
        self.assertEqual(text_color("#ffee00"), "#111827")
        self.assertEqual(text_color("#000000"), "#ffffff")
        self.assertEqual(text_color("#3655d9"), "#ffffff")

    def test_broken_color_falls_back_to_default(self):
        self.assertEqual(color_class("не цвет"), color_class(TAG_COLOR_DEFAULT))
        self.assertEqual(color_class("#FF0000"), "tag-c-ff0000")

    def test_css_has_one_rule_per_color_and_the_default(self):
        css = build_tag_css(["#ff0000", "#FF0000", "#00ff00"])

        self.assertEqual(css.count("{"), 3)
        self.assertIn(
            ".tag-chip.tag-c-ff0000 { background: #ff0000; color: #ffffff; }",
            css,
        )
        self.assertIn("tag-c-6b7280", css)

    def test_css_skips_dangerous_values(self):
        css = build_tag_css(["red;}body{display:none", "#00ff00"])

        self.assertNotIn("body", css)
        self.assertNotIn("display", css)
        self.assertIn("tag-c-00ff00", css)


class TagColorTests(BaseTestCase):
    """Цвет тега в Кузне и таблица стилей tags.css."""

    def setUp(self):
        self.client.force_login(self.admin)

    def add_tag(self, **fields):
        data = {
            "action": "add_group_tag",
            "group_tag-code": "ОЧ",
            "group_tag-tag_name": "Очное",
        }
        data.update(fields)

        return self.client.post(reverse("workshop"), data, follow=True)

    def test_new_tag_has_default_color(self):
        tag = GroupTag.objects.create(code=tag_code("Очное"), tag_name="Очное")

        self.assertEqual(tag.tag_color, TAG_COLOR_DEFAULT)
        self.assertEqual(tag.full_name, f"{tag.code} — Очное")

    def test_form_has_color_picker_without_javascript(self):
        page = self.client.get(reverse("workshop"))

        self.assertContains(page, 'type="color"')
        self.assertContains(page, "Цвет тега")
        # Встроенный скрипт один — общий для всех страниц (класс «js» в шапке,
        # main.html); подключён только внешний filter.js (предпросмотр цвета),
        # выбор цвета работает и без него
        self.assertContains(page, "<script>", count=1)

    def test_tag_is_added_with_chosen_color(self):
        response = self.add_tag(**{"group_tag-tag_color": "#FF0000"})

        self.assertContains(response, "Запись добавлена.")
        self.assertEqual(
            GroupTag.objects.get(tag_name="Очное").tag_color, "#ff0000"
        )

    def test_tag_without_color_gets_default(self):
        self.add_tag()

        self.assertEqual(
            GroupTag.objects.get(tag_name="Очное").tag_color, TAG_COLOR_DEFAULT
        )

    def test_bad_colors_are_rejected(self):
        for bad in ("red", "#12345", "#gggggg", "#ff0000;}"):
            with self.subTest(bad=bad):
                response = self.add_tag(**{"group_tag-tag_color": bad})

                self.assertContains(response, "Проверьте заполненные поля.")

        self.assertFalse(GroupTag.objects.filter(tag_name="Очное").exists())

    def test_color_can_be_changed(self):
        tag = GroupTag.objects.create(code=tag_code("Очное"), tag_name="Очное")

        response = self.client.post(reverse("workshop"), {
            "action": "update_item",
            "edit": "group_tag",
            "item": tag.pk,
            "group_tag-code": tag.code,
            "group_tag-tag_name": "Очное",
            "group_tag-tag_color": "#00AA55",
        }, follow=True)

        self.assertContains(response, "Изменения сохранены")
        tag.refresh_from_db()
        self.assertEqual(tag.tag_color, "#00aa55")

    def test_tag_lists_show_only_the_name(self):
        GroupTag.objects.create(code=tag_code("Очное"), tag_name="Очное")

        page = self.client.get(reverse("workshop"))

        self.assertContains(page, "Очное")
        self.assertNotContains(page, "Отделение: Очное")

    def test_teacher_tag_is_added_with_its_own_color(self):
        response = self.client.post(reverse("workshop"), {
            "action": "add_teacher_tag",
            "teacher_tag-tag_name": "Высшая",
            "teacher_tag-tag_color": "#00AA55",
        }, follow=True)

        self.assertContains(response, "Запись добавлена.")
        self.assertEqual(
            TeacherTag.objects.get(tag_name="Высшая").tag_color, "#00aa55"
        )
        self.assertFalse(GroupTag.objects.filter(tag_name="Высшая").exists())

    # --- tags.css -------------------------------------------------------------

    def test_stylesheet_has_rule_for_each_used_color(self):
        GroupTag.objects.create(
            code=tag_code("Очное"),
            tag_name="Очное", tag_color="#ffee00"
        )
        GroupTag.objects.create(
            code=tag_code("Заочное"),
            tag_name="Заочное", tag_color="#3655d9"
        )

        response = self.client.get(reverse("tag_styles"))
        TeacherTag.objects.create(tag_name="Высшая", tag_color="#12ab34")
        css = self.client.get(reverse("tag_styles")).content.decode()

        # Цвета и тегов групп, и тегов преподавателей
        self.assertIn("tag-c-12ab34", css)

        response = self.client.get(reverse("tag_styles"))
        css = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertIn("text/css", response["Content-Type"])
        self.assertEqual(response["Cache-Control"], "no-cache")
        self.assertIn(
            ".tag-chip.tag-c-ffee00 { background: #ffee00; color: #111827; }",
            css,
        )
        self.assertIn(
            ".tag-chip.tag-c-3655d9 { background: #3655d9; color: #ffffff; }",
            css,
        )

    def test_stylesheet_ignores_broken_color_in_database(self):
        GroupTag.objects.create(
            code=tag_code("Плохой"),
            tag_name="Плохой",
            tag_color="x;}body",
        )

        css = self.client.get(reverse("tag_styles")).content.decode()

        self.assertNotIn("body", css)

    def test_stylesheet_is_available_without_login_and_linked_in_pages(self):
        page = self.client.get(reverse("groups"))
        self.assertContains(page, reverse("tag_styles"))

        self.client.logout()

        self.assertEqual(self.client.get(reverse("tag_styles")).status_code, 200)
        self.assertContains(self.client.get(reverse("login")), "/tags.css")


class TagChipTests(BaseTestCase):
    """Метка тега рядом с группой и преподавателем, полное имя при наведении."""

    def setUp(self):
        self.client.force_login(self.user)
        self.group_tag = GroupTag.objects.create(
            code=tag_code("Очное"),
            tag_name="Очное", tag_color="#ff0000"
        )
        self.teacher_tag = TeacherTag.objects.create(
            tag_name="Высшая", tag_color="#00aa55"
        )

    def test_group_tag_on_groups_page(self):
        self.group.group_tag = self.group_tag
        self.group.save()

        with fake_today(MONDAY):
            page = self.client.get(reverse("groups"))

        self.assertContains(page, 'class="tag-chip tag-c-ff0000"')
        self.assertContains(page, f'title="{self.group_tag.code} — Очное"')
        self.assertContains(page, ">Очное</span>")

    def test_group_tag_on_group_schedule_page(self):
        self.group.group_tag = self.group_tag
        self.group.save()

        page = self.client.get(
            reverse("group_schedule", args=[self.group.pk]),
            {"date": "2026-10-19"},
        )

        self.assertContains(page, 'class="tag-chip tag-c-ff0000"')
        self.assertContains(page, f'title="{self.group_tag.code} — Очное"')

    def test_teacher_tag_next_to_teacher(self):
        self.teacher.teacher_tag = self.teacher_tag
        self.teacher.save()

        with fake_today(MONDAY):
            page = self.client.get(
                reverse("teachers"), {"teacher": self.teacher.pk}
            )

        self.assertContains(page, 'class="tag-chip tag-c-00aa55"')
        self.assertContains(page, 'title="Высшая"')

    def test_no_chip_without_tag(self):
        # У преподавателя без тега метки нет; у группы факультет есть всегда
        with fake_today(MONDAY):
            groups = self.client.get(reverse("groups"))
            teachers = self.client.get(
                reverse("teachers"), {"teacher": self.teacher.pk}
            )

        self.assertContains(groups, 'class="tag-chip', count=1)
        self.assertNotContains(teachers, 'class="tag-chip')

    def test_tags_do_not_add_queries_per_group(self):
        def count_queries():
            with fake_today(MONDAY):
                with CaptureQueriesContext(connection) as ctx:
                    self.client.get(reverse("groups"))
            return len(ctx)

        for number in range(2):
            Group.objects.create(
                group_name=f"К-{number}",
                group_course=self.course,
                shift=self.shift,
                group_tag=self.group_tag,
            )
        few = count_queries()

        for number in range(2, 5):
            Group.objects.create(
                group_name=f"К-{number}",
                group_course=self.course,
                shift=self.shift,
                group_tag=self.group_tag,
            )

        self.assertEqual(count_queries(), few)


class TeacherTagAssignTests(BaseTestCase):
    """Тег преподавателя ставится на странице «Пользователи»."""

    def setUp(self):
        self.client.force_login(self.admin)
        self.tag = TeacherTag.objects.create(tag_name="Высшая")
        self.teacher_user = get_user_model().objects.get(
            username="teacherivanov@gmail.com"
        )

    def post_tag(self, user, tag):
        return self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": user.pk,
            "tag": tag,
        }, follow=True)

    def test_teacher_gets_and_loses_tag(self):
        response = self.post_tag(self.teacher_user, self.tag.pk)

        self.assertContains(response, "тег Высшая.")
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.teacher_tag_id, self.tag.pk)

        self.post_tag(self.teacher_user, "")
        self.teacher.refresh_from_db()
        self.assertIsNone(self.teacher.teacher_tag_id)

    def test_only_teachers_have_tags(self):
        response = self.post_tag(self.user, self.tag.pk)

        self.assertContains(response, "только преподавателям")

    def test_unknown_tag_is_rejected(self):
        response = self.post_tag(self.teacher_user, 9999)

        self.assertContains(response, "Выберите тег из списка.")
        self.teacher.refresh_from_db()
        self.assertIsNone(self.teacher.teacher_tag_id)

    def test_tag_select_is_shown_for_teachers_only(self):
        page = self.client.get(reverse("users"))

        html = page.content.decode()

        # Выбор тега только у строки преподавателя; ещё один select
        # с таким именем — в фильтрах над списком.
        self.assertEqual(
            len(re.findall(r'<select name="tag"\s+aria-label', html)), 1
        )
        self.assertEqual(html.count('<select id="user-tag" name="tag">'), 1)
        self.assertContains(page, "Высшая")
        self.assertNotContains(page, "Отделение: Высшая")

    def test_non_staff_cannot_set_tag(self):
        self.client.force_login(self.user)

        response = self.post_tag(self.teacher_user, self.tag.pk)

        self.assertEqual(response.status_code, 403)


class UserRowSaveTests(BaseTestCase):
    """Одна кнопка «Сохранить» в строке пользователя (action=save_user)."""

    def setUp(self):
        self.client.force_login(self.admin)
        self.tag = TeacherTag.objects.create(tag_name="Высшая")
        self.teacher_user = get_user_model().objects.get(
            username="teacherivanov@gmail.com"
        )

    def save(self, user, **fields):
        return self.client.post(reverse("users"), {
            "action": "save_user", "user_id": user.pk, **fields,
        }, follow=True)

    def fresh(self, user):
        return get_user_model().objects.get(pk=user.pk)

    def test_each_row_has_one_form_and_one_save_button(self):
        html = self.client.get(reverse("users")).content.decode()
        rows = get_user_model().objects.count()

        self.assertEqual(html.count('value="save_user"'), rows)
        self.assertNotIn('value="set_role"', html)
        self.assertNotIn('value="set_group"', html)
        self.assertNotIn('value="set_teacher_tag"', html)
        self.assertEqual(html.count(">Сохранить</button>"), rows)

    def test_old_teacher_select_is_gone(self):
        Teacher.objects.create(teacher_name="Старый С. С.")

        page = self.client.get(reverse("users"))

        self.assertNotContains(page, 'name="teacher"')
        self.assertNotContains(page, "Старый С. С.")
        self.assertNotContains(page, "по ФИО пользователя")

    def test_student_row_has_role_and_group_selects(self):
        html = self.client.get(reverse("users")).content.decode()
        row = html[html.index("student</td>"):]
        row = row[:row.index("</tr>")]

        self.assertIn('name="role"', row)
        self.assertIn('name="group"', row)
        self.assertNotIn('name="tag"', row)

    def test_group_is_saved_with_unchanged_role(self):
        response = self.save(self.user, role="student", group=self.group.pk)

        self.assertContains(response, "группа А-01")
        self.assertEqual(own_group_id(self.fresh(self.user)), self.group.pk)

    def test_tag_is_saved_with_unchanged_role(self):
        response = self.save(
            self.teacher_user, role=ROLE_TEACHER, tag=self.tag.pk
        )

        self.assertContains(response, "тег Высшая.")
        self.teacher.refresh_from_db()
        self.assertEqual(self.teacher.teacher_tag_id, self.tag.pk)

    def test_role_change_ignores_group_in_same_request(self):
        set_group(self.user, self.group)

        self.save(self.user, role=ROLE_TEACHER, group=self.group.pk)

        user = self.fresh(self.user)
        self.assertEqual(user_role(user), ROLE_TEACHER)
        self.assertIsNone(user.profile.group_id)

    def test_invalid_role_is_rejected(self):
        response = self.save(self.user, role="boss")

        self.assertContains(response, "Выберите роль из списка.")
        self.assertEqual(user_role(self.fresh(self.user)), "student")

    def test_unknown_user(self):
        response = self.client.post(reverse("users"), {
            "action": "save_user", "user_id": 99999, "role": "student",
        }, follow=True)

        self.assertContains(response, "Пользователь не найден.")

    def test_nothing_to_change(self):
        response = self.save(self.user, role="student")

        self.assertContains(response, "изменений нет")

    def test_own_role_is_locked(self):
        response = self.save(self.admin, role="student")

        self.assertContains(response, "Свою роль изменить нельзя.")
        self.assertTrue(self.fresh(self.admin).is_staff)

    def test_own_row_has_no_role_select(self):
        html = self.client.get(reverse("users")).content.decode()
        row = html[html.index("admin2</td>"):]
        row = row[:row.index("</tr>")]

        self.assertNotIn('name="role"', row)
        self.assertIn("это вы", row)

    def test_unknown_action_is_rejected(self):
        response = self.client.post(reverse("users"), {
            "action": "set_role", "user_id": self.user.pk, "role": "admin",
        }, follow=True)

        self.assertContains(response, "Неизвестное действие.")
        self.assertFalse(self.fresh(self.user).is_staff)

    def test_demoted_teacher_keeps_teacher_record(self):
        teacher_id = own_teacher_id(self.teacher_user)

        self.save(self.teacher_user, role="student")
        demoted = self.fresh(self.teacher_user)

        self.assertEqual(user_role(demoted), "student")
        self.assertEqual(demoted.profile.teacher_id, teacher_id)
        self.assertNotIn(self.teacher, real_teachers())

        self.save(self.teacher_user, role=ROLE_TEACHER)
        again = self.fresh(self.teacher_user)

        self.assertEqual(own_teacher_id(again), teacher_id)
        self.assertEqual(
            Teacher.objects.filter(teacher_name="Иванов И. И.").count(), 1
        )
        self.assertIn(self.teacher, real_teachers())
        self.assertTrue(Pair.objects.filter(teacher_id=teacher_id).exists())

    def test_student_name_links_to_card(self):
        page = self.client.get(reverse("users"))

        self.assertContains(
            page, reverse("student_card", args=[self.user.pk])
        )
        self.assertNotContains(
            page, reverse("student_card", args=[self.teacher_user.pk])
        )


class StudentCardTests(BaseTestCase):
    """Профиль студента: /students/<id>/profile/."""

    def setUp(self):
        set_group(self.user, self.group)
        self.group.group_curator = self.teacher
        self.group.save()
        self.teacher_user = get_user_model().objects.get(
            username="teacherivanov@gmail.com"
        )
        self.url = reverse("student_card", args=[self.user.pk])

    def open(self, who):
        self.client.force_login(who)

        return self.client.get(self.url)

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(self.url)

        self.assertRedirects(response, f"{reverse('login')}?next={self.url}")

    def test_admin_sees_card(self):
        response = self.open(self.admin)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "student_card.html")
        self.assertContains(response, "Профиль студента")
        self.assertContains(response, "А-01")
        self.assertContains(response, "Иванов И. И.")
        self.assertNotContains(response, "К пользователям")

    def test_student_sees_own_card(self):
        response = self.open(self.fresh_user())

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "К пользователям")

    def test_curator_sees_card_of_own_group(self):
        self.assertEqual(self.open(self.teacher_user).status_code, 200)

    def test_other_teacher_gets_403(self):
        other = make_teacher("Петров П. П.", "petrov@gmail.com")
        other_user = get_user_model().objects.get(username="petrov@gmail.com")

        self.assertEqual(self.open(other_user).status_code, 403)

    def test_curator_of_another_group_gets_403(self):
        self.group.group_curator = None
        self.group.save()

        self.assertEqual(self.open(self.teacher_user).status_code, 403)

    def test_other_student_gets_403(self):
        stranger = get_user_model().objects.create_user(
            "stranger", password=PASSWORD
        )

        self.assertEqual(self.open(stranger).status_code, 403)

    def test_card_of_non_student_is_404(self):
        self.client.force_login(self.admin)

        for target in (self.admin, self.teacher_user):
            url = reverse("student_card", args=[target.pk])
            self.assertEqual(self.client.get(url).status_code, 404)

        missing = reverse("student_card", args=[99999])
        self.assertEqual(self.client.get(missing).status_code, 404)

    def test_student_without_group(self):
        set_group(self.user, None)

        response = self.open(self.admin)

        self.assertContains(response, "не назначена")

    def test_menu_link_is_only_for_students(self):
        page = self.open(self.fresh_user())
        self.assertContains(page, "Мой профиль")
        self.assertContains(page, self.url)

        for who in (self.admin, self.teacher_user):
            self.client.force_login(who)
            self.assertNotContains(self.client.get(reverse("groups")),
                                   "Мой профиль")

    def fresh_user(self):
        return get_user_model().objects.get(pk=self.user.pk)


class TeacherCardTests(BaseTestCase):
    """Профиль преподавателя: /teachers/<id>/profile/."""

    def setUp(self):
        self.group.group_curator = self.teacher
        self.group.save()
        self.teacher_user = get_user_model().objects.get(
            username="teacherivanov@gmail.com"
        )
        self.url = reverse("teacher_card", args=[self.teacher.pk])

    def open(self, who, url=None):
        self.client.force_login(who)

        return self.client.get(url or self.url)

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(self.url)

        self.assertRedirects(response, f"{reverse('login')}?next={self.url}")

    def test_card_shows_groups_pairs_and_tag(self):
        tag = TeacherTag.objects.create(tag_name="Высшая")
        self.teacher.teacher_tag = tag
        self.teacher.save()

        response = self.open(self.user)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "teacher_card.html")
        self.assertContains(response, "Иванов И. И.")
        self.assertContains(response, "Высшая")
        self.assertContains(response, "Математика")
        self.assertContains(
            response, reverse("group_schedule", args=[self.group.pk])
        )
        self.assertContains(
            response, f"{reverse('teachers')}?teacher={self.teacher.pk}"
        )
        self.assertNotContains(response, "К пользователям")

    def test_login_is_visible_to_admin_and_to_the_teacher_only(self):
        login = "teacherivanov@gmail.com"

        self.assertContains(self.open(self.admin), login)
        self.assertContains(self.open(self.teacher_user), login)
        self.assertNotContains(self.open(self.user), login)
        self.assertContains(self.open(self.user), "есть")

    def test_profile_head_has_no_back_to_users_button(self):
        self.assertNotContains(self.open(self.admin), "К пользователям")

    def test_old_teacher_without_account_opens(self):
        legacy = Teacher.objects.create(teacher_name="Старый С. С.")

        response = self.open(
            self.admin, reverse("teacher_card", args=[legacy.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Старый С. С.")
        self.assertContains(response, "осталась от прежних версий")
        self.assertContains(response, "Пар нет.")

    def test_demoted_teacher_has_no_account_in_card(self):
        set_role(self.teacher_user, "student")

        response = self.open(self.admin)

        self.assertContains(response, "осталась от прежних версий")
        self.assertNotContains(response, "teacherivanov@gmail.com</dd>")

    def test_missing_teacher_is_404(self):
        response = self.open(
            self.admin, reverse("teacher_card", args=[99999])
        )

        self.assertEqual(response.status_code, 404)

    def test_entry_points(self):
        self.client.force_login(self.user)

        page = self.client.get(
            reverse("teachers"), {"teacher": self.teacher.pk}
        )
        self.assertContains(page, self.url)

        # На странице «Группы» имя куратора ведёт на его расписание,
        # а профиль открывается уже из шапки этого расписания.
        with fake_today(MONDAY):
            page = self.client.get(reverse("groups"))
        self.assertContains(
            page, f"{reverse('teachers')}?teacher={self.teacher.pk}"
        )

        self.client.force_login(self.admin)
        page = self.client.get(reverse("users"))
        self.assertContains(page, self.url)


class GroupCardTests(BaseTestCase):
    """Профиль группы: /groups/<id>/profile/."""

    def setUp(self):
        self.group.group_curator = self.teacher
        self.group.save()
        self.teacher_user = get_user_model().objects.get(
            username="teacherivanov@gmail.com"
        )
        User = get_user_model()
        self.zed = User.objects.create_user(
            "zed", password=PASSWORD, last_name="Яковлев", first_name="Яков"
        )
        self.abe = User.objects.create_user(
            "abe", password=PASSWORD, last_name="Абрамов", first_name="Аркадий"
        )
        set_group(self.zed, self.group)
        set_group(self.abe, self.group)
        set_group(self.user, self.group)
        self.url = reverse("group_card", args=[self.group.pk])

    def open(self, who, url=None):
        self.client.force_login(who)

        return self.client.get(url or self.url)

    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(self.url)

        self.assertRedirects(response, f"{reverse('login')}?next={self.url}")

    def test_card_shows_curator_pairs_and_teachers(self):
        response = self.open(self.admin)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "group_card.html")
        self.assertContains(response, "А-01")
        self.assertContains(response, "Математика")
        # Куратор и преподаватель пары: в режиме расписания ведут к расписанию
        self.assertContains(
            response, f"{reverse('teachers')}?teacher={self.teacher.pk}",
            count=2,
        )
        self.assertContains(
            response, reverse("group_schedule", args=[self.group.pk])
        )

    def test_group_without_curator(self):
        self.group.group_curator = None
        self.group.save()

        self.assertContains(self.open(self.admin), "не назначен")

    def test_admin_sees_students_sorted_by_name(self):
        html = self.open(self.admin).content.decode()

        self.assertIn(reverse("student_card", args=[self.zed.pk]), html)
        self.assertLess(html.index("Абрамов"), html.index("Яковлев"))
        self.assertContains(self.open(self.admin), "Студенты")

    def test_curator_sees_students(self):
        response = self.open(self.teacher_user)

        self.assertContains(response, "Абрамов Аркадий")
        self.assertContains(response, "Яковлев Яков")

    def test_other_users_see_only_the_number_of_students(self):
        stranger = get_user_model().objects.create_user(
            "stranger", password=PASSWORD
        )

        for who in (self.user, stranger):
            response = self.open(who)

            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, "Абрамов")
            self.assertNotContains(response, "Яковлев")
            self.assertEqual(response.context["student_count"], 3)
            self.assertContains(response, "Список студентов видят")

    def test_other_teacher_does_not_see_students(self):
        make_teacher("Петров П. П.", "petrov@gmail.com")
        other = get_user_model().objects.get(username="petrov@gmail.com")

        response = self.open(other)

        self.assertNotContains(response, "Абрамов")

    def test_empty_group(self):
        empty = Group.objects.create(
            group_tag=self.faculty,
            group_name="Пустая", group_course=self.course, shift=self.shift
        )

        response = self.open(
            self.admin, reverse("group_card", args=[empty.pk])
        )

        self.assertContains(response, "В группе пока нет студентов.")
        self.assertContains(response, "Пар нет.")

    def test_missing_group_is_404(self):
        response = self.open(
            self.admin, reverse("group_card", args=[99999])
        )

        self.assertEqual(response.status_code, 404)

    def test_students_do_not_add_queries(self):
        self.client.force_login(self.admin)

        def count_queries():
            with CaptureQueriesContext(connection) as ctx:
                self.client.get(self.url)
            return len(ctx)

        few = count_queries()

        for number in range(5):
            user = get_user_model().objects.create_user(
                f"extra{number}", password=PASSWORD
            )
            set_group(user, self.group)

        self.assertEqual(count_queries(), few)

    def test_entry_points(self):
        self.client.force_login(self.user)

        with fake_today(MONDAY):
            page = self.client.get(reverse("groups"))
        self.assertContains(page, self.url)

        page = self.client.get(
            reverse("group_schedule", args=[self.group.pk])
        )
        self.assertContains(page, self.url)


class GroupSearchTests(BaseTestCase):
    """Поиск групп на странице «Группы»: ?q= (на сервере)."""

    def setUp(self):
        self.client.force_login(self.user)
        self.group.group_curator = self.teacher
        self.group.save()

        for number in range(2, 10):
            Group.objects.create(
                group_tag=self.faculty,
                group_name=f"Б-{number:02d}",
                group_course=self.course,
                shift=self.shift,
            )

    def search(self, query, **params):
        with fake_today(MONDAY):
            return self.client.get(reverse("groups"), {"q": query, **params})

    def names(self, response):
        return [
            item["group"].group_name
            for item in response.context["schedule_groups"]
        ]

    def test_without_query_all_groups_are_listed(self):
        for query in ("", "   "):
            response = self.search(query)

            self.assertEqual(response.context["found_count"], 9)
            self.assertNotContains(response, "group-search-info")

    def test_search_by_name_is_case_insensitive(self):
        response = self.search("а-01")

        self.assertEqual(self.names(response), ["А-01"])
        self.assertContains(response, "найдено групп: 1")

    def test_search_by_curator(self):
        response = self.search("иванов")

        self.assertEqual(self.names(response), ["А-01"])

    def test_search_works_across_pages(self):
        first = self.search("Б-0")
        second = self.search("Б-0", page=2)

        self.assertEqual(first.context["found_count"], 8)
        self.assertEqual(len(self.names(first)), 6)
        self.assertEqual(len(self.names(second)), 2)

    def test_nothing_found(self):
        response = self.search("Яблоко")

        self.assertEqual(self.names(response), [])
        self.assertContains(response, "групп не найдено")

    def test_percent_and_underscore_are_plain_characters(self):
        self.assertEqual(self.names(self.search("%")), [])
        self.assertEqual(self.names(self.search("_")), [])

    def test_very_long_query_is_cut_not_failed(self):
        response = self.search("я" * 500)

        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(len(response.context["q"]), 100)

    def test_links_keep_the_query(self):
        response = self.search("Б-0", date="2026-10-20")
        encoded = quote("Б-0")

        self.assertContains(response, f"date=2026-10-19&amp;q={encoded}")
        self.assertContains(response, f"page=2&amp;q={encoded}")
        self.assertContains(response, f"?q={encoded}\">Сегодня")

    def test_form_keeps_value_and_date(self):
        response = self.search("Б-0", date="2026-10-20")

        self.assertContains(response, 'name="q" value="Б-0"')
        self.assertContains(response, 'name="date" value="2026-10-20"')
        self.assertContains(response, "Сбросить")

    def test_search_on_day_off_does_not_fail(self):
        with fake_today(SUNDAY):
            response = self.client.get(reverse("groups"), {"q": "Б"})

        self.assertEqual(response.status_code, 200)

    def test_html_in_query_is_escaped(self):
        response = self.search("<b>x</b>")

        self.assertNotContains(response, "<b>x</b>")


class SeparateTagTests(BaseTestCase):
    """Теги групп и теги преподавателей — две отдельные таблицы и карточки."""

    def setUp(self):
        self.client.force_login(self.admin)

    def add(self, kind, name, **fields):
        data = {"action": f"add_{kind}_tag", f"{kind}_tag-tag_name": name}

        if kind == "group" and name.strip():
            # У факультета есть обязательный код
            data["group_tag-code"] = tag_code(name.strip().lower())

        return self.client.post(
            reverse("workshop"), {**data, **fields}, follow=True
        )

    def edit(self, kind, tag, **fields):
        return self.client.post(reverse("workshop"), {
            "action": "update_item", "edit": f"{kind}_tag", "item": tag.pk,
            **fields,
        }, follow=True)

    def test_two_tag_cards_and_no_type_field(self):
        page = self.client.get(reverse("workshop"))

        self.assertContains(page, "Факультеты")
        self.assertContains(page, "Теги преподавателей")
        self.assertContains(page, 'name="group_tag-tag_name"')
        self.assertContains(page, 'name="teacher_tag-tag_name"')
        self.assertNotContains(page, "tag_type")
        self.assertNotContains(page, 'value="add_tag"')

    def test_each_card_adds_to_its_own_table(self):
        self.assertContains(self.add("group", "Очное"), "Запись добавлена.")
        self.add("teacher", "Высшая")

        self.assertEqual(
            list(GroupTag.objects.exclude(pk=self.faculty.pk).values_list(
                "tag_name", flat=True
            )),
            ["Очное"],
        )
        self.assertEqual(
            list(TeacherTag.objects.values_list("tag_name", flat=True)),
            ["Высшая"],
        )

    def test_same_name_is_allowed_in_both_tables(self):
        self.add("group", "Очное")
        response = self.add("teacher", "Очное")

        self.assertContains(response, "Запись добавлена.")
        self.assertEqual(GroupTag.objects.filter(tag_name="Очное").count(), 1)
        self.assertEqual(TeacherTag.objects.count(), 1)

    def test_name_is_unique_ignoring_case_and_spaces_within_a_table(self):
        self.add("group", "Очное")

        response = self.add("group", "  очное ")

        self.assertContains(response, "Проверьте заполненные поля.")
        self.assertContains(response, "уже есть")
        self.assertEqual(GroupTag.objects.filter(tag_name="Очное").count(), 1)

    def test_name_is_normalised(self):
        self.add("teacher", "  Высшая   категория ")

        self.assertTrue(
            TeacherTag.objects.filter(tag_name="Высшая категория").exists()
        )

    def test_empty_name_is_rejected(self):
        response = self.add("group", "   ")

        self.assertContains(response, "Заполните форму перед добавлением.")
        self.assertEqual(GroupTag.objects.count(), 1)

    def test_editing_changes_name_and_color(self):
        tag = GroupTag.objects.create(code=tag_code("Очное"), tag_name="Очное")

        response = self.edit(
            "group", tag,
            **{"group_tag-code": tag.code, "group_tag-tag_name": "Дневное",
               "group_tag-tag_color": "#112233"},
        )

        self.assertContains(response, "Изменения сохранены")
        tag.refresh_from_db()
        self.assertEqual(tag.tag_name, "Дневное")
        self.assertEqual(tag.tag_color, "#112233")

    def test_renaming_to_an_existing_name_is_rejected(self):
        GroupTag.objects.create(code=tag_code("Очное"), tag_name="Очное")
        other = GroupTag.objects.create(code=tag_code("Заочное"), tag_name="Заочное")

        response = self.edit(
            "group", other,
            **{"group_tag-code": other.code, "group_tag-tag_name": "очное"},
        )

        self.assertContains(response, "Проверьте заполненные поля.")
        other.refresh_from_db()
        self.assertEqual(other.tag_name, "Заочное")

    def test_group_form_offers_only_group_tags(self):
        GroupTag.objects.create(code=tag_code("Очное"), tag_name="Очное")
        TeacherTag.objects.create(tag_name="Высшая")

        form = self.client.get(reverse("workshop")).context["cards"]["group"]["form"]

        names = [str(tag) for tag in form.fields["group_tag"].queryset]
        self.assertEqual(len(names), 2)
        self.assertTrue("Очное" in names)
        self.assertFalse(any("Высшая" in name for name in names))

    def test_tag_lists_are_sorted_by_name(self):
        GroupTag.objects.create(code=tag_code("Я-тег"), tag_name="Я-тег")
        GroupTag.objects.create(code=tag_code("Б-тег"), tag_name="Б-тег")
        TeacherTag.objects.create(tag_name="Д-тег")

        html = self.client.get(reverse("users")).content.decode()

        self.assertLess(html.index("Б-тег"), html.index("Я-тег"))

    def test_users_page_offers_both_kinds_of_tags(self):
        group_tag = GroupTag.objects.create(code=tag_code("Очное"), tag_name="Очное")
        teacher_tag = TeacherTag.objects.create(tag_name="Высшая")

        html = self.client.get(reverse("users")).content.decode()

        self.assertIn(f'value="g{group_tag.pk}"', html)
        self.assertIn(f'value="t{teacher_tag.pk}"', html)
        self.assertIn('label="Факультеты"', html)
        self.assertIn('label="Теги преподавателей"', html)


class YearCalendarTests(BaseTestCase):
    """Годовой календарь: 12 маленьких месяцев, /calendar/year/."""

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("calendar_year")

    def get(self, **params):
        with fake_today(MONDAY):
            return self.client.get(self.url, params)

    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()

        self.assertRedirects(
            self.client.get(self.url), f"{reverse('login')}?next={self.url}"
        )

    def test_twelve_months_of_the_requested_year(self):
        response = self.get(year=2026)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "calendar_year.html")
        self.assertEqual(response.context["year"], 2026)
        self.assertEqual(len(response.context["months"]), 12)
        self.assertEqual(
            [month["number"] for month in response.context["months"]],
            list(range(1, 13)),
        )
        self.assertContains(response, 'class="mini-month', count=12)
        self.assertContains(response, "2026 год")

    def test_every_day_of_the_year_is_present_once(self):
        for year, days in ((2026, 365), (2028, 366)):
            with self.subTest(year=year):
                months = self.get(year=year).context["months"]
                cells = [
                    cell
                    for month in months
                    for week in month["weeks"]
                    for cell in week
                    if cell
                ]

                self.assertEqual(len(cells), days)

    def test_october_2026_starts_on_thursday(self):
        october = self.get(year=2026).context["months"][9]

        self.assertEqual(october["name"], "Октябрь")
        self.assertEqual(len(october["weeks"]), 5)
        self.assertEqual(
            [bool(cell) for cell in october["weeks"][0]],
            [False, False, False, True, True, True, True],
        )
        self.assertEqual(october["weeks"][0][3]["number"], 1)

    def test_today_and_current_month_are_marked(self):
        months = self.get(year=2026).context["months"]

        self.assertTrue(months[9]["is_current"])
        self.assertEqual(sum(month["is_current"] for month in months), 1)

        today = [
            cell for week in months[9]["weeks"] for cell in week
            if cell and cell["is_today"]
        ]
        self.assertEqual([cell["number"] for cell in today], [19])

        other = self.get(year=2025).context["months"]
        self.assertFalse(any(month["is_current"] for month in other))

    def test_sundays_are_marked(self):
        october = self.get(year=2026).context["months"][9]
        sundays = [
            cell["number"] for week in october["weeks"] for cell in week
            if cell and cell["is_sunday"]
        ]

        self.assertEqual(sundays, [4, 11, 18, 25])

    def test_holidays_come_from_the_calendar_table(self):
        Calendar.objects.create(
            date=date(2026, 1, 1), weekday=4,
            is_holiday=True, holiday_name="Новый год",
        )

        response = self.get(year=2026)
        january = response.context["months"][0]
        first = january["weeks"][0][3]

        self.assertTrue(first["is_holiday"])
        self.assertEqual(first["holiday_name"], "Новый год")
        self.assertContains(response, 'title="Новый год"')

    def test_page_only_reads_the_calendar_table(self):
        self.get(year=2026)

        self.assertFalse(Calendar.objects.exists())

    def test_day_links_follow_the_role(self):
        group = self.group
        self.client.force_login(self.user)
        set_group(self.user, group)

        with fake_today(MONDAY):
            student = self.client.get(self.url, {"year": 2026})

        self.assertContains(
            student,
            reverse("group_schedule", args=[group.pk]) + "?date=2026-10-20",
        )

        with fake_today(MONDAY):
            self.client.force_login(self.admin)
            admin = self.client.get(self.url, {"year": 2026})

        self.assertContains(admin, reverse("groups") + "?date=2026-10-20")

    def test_month_names_link_to_month_view(self):
        response = self.get(year=2026)

        self.assertContains(
            response, f"{reverse('calendar')}?year=2026&amp;month=10"
        )

    def test_bad_year_falls_back_to_current(self):
        for value in ("abc", "1999", "2101", ""):
            with self.subTest(year=value):
                response = self.get(year=value)

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["year"], 2026)

    def test_year_navigation_and_limits(self):
        middle = self.get(year=2030).context

        self.assertEqual(middle["prev_year"], 2029)
        self.assertEqual(middle["next_year"], 2031)
        self.assertFalse(middle["is_current_year"])
        self.assertEqual(self.get(year=2000).context["prev_year"], None)
        self.assertEqual(self.get(year=2100).context["next_year"], None)
        today_link = rf'href="{reverse("calendar_year")}">\s*Сегодня'

        self.assertNotRegex(self.get(year=2026).content.decode(), today_link)
        self.assertRegex(self.get(year=2030).content.decode(), today_link)

    def test_month_button_returns_to_a_sensible_month(self):
        current = self.get(year=2026)
        other = self.get(year=2030)

        button = (
            rf'href="{reverse("calendar")}\?year={{year}}&amp;month={{month}}">'
            r"\s*Месячный"
        )

        self.assertRegex(
            current.content.decode(), button.format(year=2026, month=10)
        )
        self.assertRegex(
            other.content.decode(), button.format(year=2030, month=1)
        )

    def test_query_count_is_constant(self):
        with CaptureQueriesContext(connection) as ctx:
            self.get(year=2026)

        self.assertLess(len(ctx), 12)

    def test_month_page_has_the_year_button(self):
        with fake_today(MONDAY):
            page = self.client.get(
                reverse("calendar"), {"year": 2027, "month": 3}
            )

        self.assertContains(page, f"{reverse('calendar_year')}?year=2027")
        self.assertContains(page, "Годовой")


class UsersFilterTests(BaseTestCase):
    """Страница «Пользователи»: поиск, фильтры, порядок, подсветка нового."""

    def setUp(self):
        self.client.force_login(self.admin)
        User = get_user_model()

        self.group_b = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        self.group.group_curator = self.teacher
        self.group.save()

        self.teacher_tag = TeacherTag.objects.create(tag_name="Высшая")
        self.group_tag = GroupTag.objects.create(code=tag_code("Очное"), tag_name="Очное")
        self.teacher.teacher_tag = self.teacher_tag
        self.teacher.save()
        self.group_b.group_tag = self.group_tag
        self.group_b.save()

        self.abe = User.objects.create_user(
            "abe", password=PASSWORD, last_name="Абрамов",
            first_name="Аркадий", email="abe@gmail.com",
        )
        self.yak = User.objects.create_user(
            "yak", password=PASSWORD, last_name="Яковлев", first_name="Яков",
        )
        self.bor = User.objects.create_user(
            "bor", password=PASSWORD, last_name="Борисов", first_name="Борис",
        )
        set_group(self.abe, self.group)
        set_group(self.yak, self.group_b)
        Profile.objects.create(user=self.bor, role="student", patronymic="Петрович")

        make_teacher("Петров П. П.", "petrov@gmail.com")
        self.teacher_user = User.objects.get(username="teacherivanov@gmail.com")
        self.petrov = User.objects.get(username="petrov@gmail.com")

    def names(self, response):
        return [row["user"].username for row in response.context["rows"]]

    def get(self, **params):
        return self.client.get(reverse("users"), params)

    # --- порядок -----------------------------------------------------------

    def test_newest_first_by_default(self):
        names = self.names(self.get())

        self.assertEqual(names[:3], ["petrov@gmail.com", "bor", "yak"])

    def test_sort_by_name(self):
        names = self.names(self.get(sort="name", q="ов"))

        self.assertEqual(names, ["abe", "bor", "yak"])

    # --- поиск -------------------------------------------------------------

    def test_search_by_surname_email_patronymic_and_login(self):
        self.assertEqual(self.names(self.get(q="абрамов")), ["abe"])
        self.assertEqual(self.names(self.get(q="ABE@gmail")), ["abe"])
        self.assertEqual(self.names(self.get(q="петрович")), ["bor"])
        self.assertEqual(self.names(self.get(q="yak")), ["yak"])

    def test_search_words_must_all_match(self):
        self.assertEqual(self.names(self.get(q="абрамов аркадий")), ["abe"])
        self.assertEqual(self.names(self.get(q="абрамов яков")), [])

    def test_percent_is_a_plain_character(self):
        self.assertEqual(self.names(self.get(q="%")), [])

    # --- роль, группа, теги, кураторы -------------------------------------

    def test_role_filters(self):
        admins = self.names(self.get(role="admin"))
        teachers = self.names(self.get(role="teacher"))
        students = self.names(self.get(role="student"))

        self.assertEqual(admins, ["admin2"])
        self.assertCountEqual(
            teachers, ["teacherivanov@gmail.com", "petrov@gmail.com"]
        )
        self.assertCountEqual(
            students, ["student", "abe", "yak", "bor"]
        )

    def test_group_filter(self):
        self.assertEqual(self.names(self.get(group=self.group.pk)), ["abe"])
        self.assertEqual(self.names(self.get(group=self.group_b.pk)), ["yak"])

    def test_students_without_group(self):
        names = self.names(self.get(nogroup=1))

        self.assertCountEqual(names, ["student", "bor"])

    def test_curators(self):
        self.assertEqual(
            self.names(self.get(curators=1)), ["teacherivanov@gmail.com"]
        )

    def test_tag_of_teacher_and_tag_of_student_group(self):
        self.assertEqual(
            self.names(self.get(tag=f"t{self.teacher_tag.pk}")),
            ["teacherivanov@gmail.com"],
        )
        self.assertEqual(
            self.names(self.get(tag=f"g{self.group_tag.pk}")), ["yak"]
        )

    def test_tag_filter_needs_a_kind_letter(self):
        # Номера в двух таблицах независимы: вид тега решает буква g / t
        self.assertEqual(self.get(tag="x1").context["filters"]["tag"], "")
        self.assertEqual(self.get(tag="1").context["filters"]["tag"], "")
        self.assertEqual(
            self.get(tag=f"g{self.group_tag.pk}").context["filters"]["tag"],
            f"g{self.group_tag.pk}",
        )

    def test_filters_combine(self):
        self.assertEqual(
            self.names(self.get(role="student", q="я")), ["yak"]
        )
        self.assertEqual(
            self.names(self.get(role="teacher", nogroup=1)), []
        )

    def test_unknown_values_are_ignored(self):
        everyone = get_user_model().objects.count()

        response = self.get(role="boss", group="abc", tag="g99999", sort="zzz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["found_count"], everyone)
        self.assertFalse(response.context["has_filters"])
        self.assertEqual(response.context["filters"]["sort"], "new")

    def test_nothing_found_message(self):
        response = self.get(q="Яблоко")

        self.assertContains(response, "Никого не найдено.")
        self.assertContains(response, "Найдено: 0.")

    def test_form_shows_filters_and_keeps_values(self):
        response = self.get(q="аб", role="student", group=self.group.pk,
                            nogroup=1, curators=1)

        self.assertContains(response, 'name="q" value="аб"')
        self.assertContains(response, "Все роли")
        self.assertContains(response, "Все группы")
        self.assertContains(response, "Все теги")
        self.assertContains(response, "Студенты без группы")
        self.assertContains(response, "Кураторы")
        self.assertContains(response, "Сбросить")
        self.assertContains(response, 'name="nogroup" value="1" checked')

    # --- страницы ----------------------------------------------------------

    def make_many(self, count=20, start=0):
        for number in range(start, start + count):
            get_user_model().objects.create_user(
                f"extra{number:02d}", password=PASSWORD,
                last_name=f"Лишний{number:02d}",
            )

    def test_pages_keep_filters(self):
        self.make_many()

        response = self.get(q="Лишний")
        encoded = quote("Лишний")

        self.assertEqual(response.context["found_count"], 20)
        self.assertTrue(response.context["page_obj"].has_next())
        self.assertContains(response, f"?q={encoded}&amp;page=2")

        second = self.get(q="Лишний", page=2)

        self.assertEqual(len(second.context["rows"]), 5)

    # --- сохранение сохраняет фильтры ---------------------------------------

    def test_saving_a_row_keeps_page_and_filters(self):
        response = self.client.post(reverse("users"), {
            "action": "save_user",
            "user_id": self.yak.pk,
            "role": "student",
            "group": self.group.pk,
            "page": "1",
            "qs": "role=student&sort=name&junk=1",
        })

        self.assertRedirects(
            response, reverse("users") + "?role=student&sort=name&page=1"
        )
        fresh = get_user_model().objects.get(pk=self.yak.pk)
        self.assertEqual(own_group_id(fresh), self.group.pk)

    def test_rows_carry_the_current_filters(self):
        html = self.get(role="student", sort="name").content.decode()

        self.assertIn('name="qs" value="role=student&amp;sort=name"', html)

    # --- новый пользователь -------------------------------------------------

    def create(self, username="newbie@gmail.com"):
        return self.client.post(reverse("users"), {
            "action": "create_user",
            "new_user-role": "student",
            "new_user-last_name": "Новиков",
            "new_user-first_name": "Никита",
            "new_user-patronymic": "",
            "new_user-username": username,
            "new_user-group": self.group.pk,
            "new_user-password": STUDENT_PASSWORD,
            "page": "2",
        })

    def test_new_user_is_first_and_highlighted(self):
        response = self.create()
        new = get_user_model().objects.get(username="newbie@gmail.com")

        self.assertRedirects(response, reverse("users") + f"?new={new.pk}")

        page = self.client.get(response["Location"])
        rows = page.context["rows"]

        self.assertEqual(rows[0]["user"].pk, new.pk)
        self.assertTrue(rows[0]["is_new"])
        self.assertFalse(any(row["is_new"] for row in rows[1:]))
        self.assertContains(page, 'class="is-new ', count=1)

    def test_highlight_needs_a_real_user_id(self):
        page = self.get(new="abc")

        self.assertNotContains(page, 'class="is-new')

    def test_new_user_is_visible_even_after_filters(self):
        self.get(q="Яблоко")

        response = self.create()
        page = self.client.get(response["Location"])

        self.assertIn(
            "newbie@gmail.com", self.names(page)
        )

    # --- раунд 17: вид страницы ------------------------------------------------

    def test_search_has_magnifier_button_and_no_text_button(self):
        html = self.get().content.decode()

        self.assertIn('class="search-go" type="submit"', html)
        self.assertIn('aria-label="Найти"', html)
        self.assertNotIn(">Показать<", html)
        self.assertNotIn("user-filter-button", html)

    def test_checkboxes_are_pills_in_the_common_filter_grid(self):
        html = self.get().content.decode()
        start = html.index('class="user-filter-grid')
        grid = html[start:html.index("</form>", start)]

        self.assertEqual(grid.count('class="user-filter-pill"'), 2)
        self.assertIn('name="nogroup"', grid)
        self.assertIn('name="curators"', grid)
        self.assertEqual(grid.count("<select"), 4)

    def test_student_row_shows_group_pills_and_curator(self):
        response = self.get(q="abe")
        html = response.content.decode()
        row = html[html.index("<tr"):]

        self.assertIn(reverse("group_card", args=[self.group.pk]), row)
        self.assertIn('class="group-pills"', row)
        self.assertIn("Куратор:", row)
        self.assertIn(reverse("teacher_card", args=[self.teacher.pk]), row)

    def test_student_without_group_and_group_without_curator(self):
        self.assertContains(
            self.get(q="bor"), '<span class="users-hint">без группы</span>'
        )
        self.assertContains(
            self.get(q="yak"), '<span class="users-hint">не назначен</span>'
        )

    def test_teacher_row_lists_curated_groups(self):
        self.group_b.group_curator = self.teacher
        self.group_b.save()

        response = self.get(q="teacherivanov")

        self.assertContains(response, "Курирует:")
        self.assertContains(
            response, reverse("group_card", args=[self.group.pk])
        )
        self.assertContains(
            response, reverse("group_card", args=[self.group_b.pk])
        )
        self.assertContains(self.get(q="petrov"), "никого не курирует")

    def test_last_login_is_shown_or_never(self):
        self.assertContains(self.get(q="abe"), "не входил")

        self.abe.last_login = timezone.now()
        self.abe.save()

        response = self.get(q="abe")
        expected = timezone.localtime(self.abe.last_login).strftime(
            "%d.%m.%Y %H:%M"
        )

        self.assertContains(response, expected)
        self.assertNotContains(response, "не входил")

    def test_empty_result_spans_all_five_columns(self):
        self.assertContains(self.get(q="нет-такого"), 'colspan="5"')

    def test_css_has_equal_grid_and_search_button(self):
        css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
        block = css[css.index("Раунд 17"):]

        self.assertRegex(block, r"\.user-filter-grid \{\s*display: grid;")
        self.assertIn("repeat(auto-fill, minmax(170px, 1fr))", block)
        self.assertRegex(block, r"\.search-go \{\s*position: absolute;")
        self.assertIn(".user-filter-pill input:checked + span", block)
        self.assertNotIn("user-filter-row", css)

    # --- скорость ------------------------------------------------------------

    def test_queries_do_not_grow_with_users_on_the_page(self):
        def count_queries(**params):
            with CaptureQueriesContext(connection) as ctx:
                self.client.get(reverse("users"), params)
            return len(ctx)

        self.make_many(3)
        few = count_queries(q="Лишний")
        self.make_many(11, start=3)

        self.assertEqual(count_queries(q="Лишний"), few)


class SharedPairTests(BaseTestCase):
    """Пара — самостоятельный объект: одна пара у нескольких групп."""

    def setUp(self):
        self.client.force_login(self.admin)
        self.other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        PairGroup.objects.create(pair=self.pair, group=self.other)
        Day.objects.create(
            group=self.other, pair=self.pair, pair_number=1,
            weekday=Weekday.objects.get(pk=1),
        )

    def add_pair(self, **fields):
        data = {
            "action": "add_pair",
            "pair-pair_name": "Физика",
            "pair-teacher": self.teacher.pk,
            "pair-faculty": self.faculty.pk,
            "pair-course": self.course.pk,
            "pair-groups": [self.group.pk, self.other.pk],
        }
        data.update(fields)

        return self.client.post(reverse("workshop"), data, follow=True)

    # --- модель и форма -------------------------------------------------------

    def test_pair_has_no_group_and_two_attachments(self):
        self.assertFalse(hasattr(self.pair, "group"))
        self.assertEqual(self.pair.groups.count(), 2)
        self.assertEqual(self.group.pairs.get(), self.pair)

    def test_attachment_is_unique(self):
        from django.db import IntegrityError, transaction

        with self.assertRaises(IntegrityError), transaction.atomic():
            PairGroup.objects.create(pair=self.pair, group=self.group)

    def test_form_creates_pair_with_several_groups(self):
        response = self.add_pair()

        self.assertContains(response, "Запись добавлена.")
        pair = Pair.objects.get(pair_name="Физика")
        self.assertEqual(
            set(pair.groups.values_list("pk", flat=True)),
            {self.group.pk, self.other.pk},
        )

    def test_pair_can_be_created_without_groups(self):
        self.add_pair(**{"pair-groups": []})

        self.assertEqual(Pair.objects.get(pair_name="Физика").groups.count(), 0)

    def test_same_teacher_and_name_is_rejected(self):
        response = self.add_pair(**{"pair-pair_name": " математика "})

        self.assertContains(response, "уже есть такая пара")
        self.assertEqual(Pair.objects.count(), 1)

    def test_other_teacher_may_have_pair_with_same_name(self):
        petrov = make_teacher("Петров П. П.", "teacherpetrov@gmail.com")

        response = self.add_pair(**{
            "pair-pair_name": "Математика", "pair-teacher": petrov.pk,
        })

        self.assertContains(response, "Запись добавлена.")
        self.assertEqual(Pair.objects.filter(pair_name="Математика").count(), 2)

    def test_pair_form_shows_groups_as_checkboxes(self):
        html = self.client.get(reverse("workshop")).content.decode()

        self.assertIn('name="pair-groups"', html)
        self.assertIn('type="checkbox"', html)
        self.assertNotIn('name="pair-group"', html)

    def test_edit_form_has_current_groups_checked(self):
        response = self.client.get(
            reverse("workshop"), {"edit": "pair", "item": self.pair.pk}
        )
        form = response.context["cards"]["pair"]["form"]

        self.assertEqual(
            set(form.initial["groups"]), {self.group.pk, self.other.pk}
        )

    def test_picker_label_has_name_and_teacher(self):
        response = self.client.get(reverse("workshop"), {"edit": "pair"})
        items = response.context["cards"]["pair"]["items"]

        self.assertEqual(
            items[0]["label"], "Математика · Иванов И. И. · ТТ, 1 курс"
        )

    def test_deleting_a_pair_asks_what_goes_with_it(self):
        response = self.client.post(reverse("workshop"), {
            "action": "delete_item", "edit": "pair", "item": self.pair.pk,
        })
        text = response.context["cards"]["pair"]["confirm_text"]

        self.assertIn("занятия в расписании — 2", text)

    # --- правки расписания по группам -----------------------------------------

    def cancel(self, group):
        with fake_today(MONDAY):
            return self.client.post(
                reverse("group_change", args=[group.pk]),
                {"kind": "cancel", "date": "2026-10-19", "number": 1},
            )

    def lesson(self, group):
        with fake_today(MONDAY):
            response = self.client.get(
                reverse("group_schedule", args=[group.pk]),
                {"date": "2026-10-19"},
            )

        return response.context["schedule_days"][0]["pairs"][0]["lesson"]

    def test_change_remembers_its_group(self):
        self.cancel(self.group)

        self.assertEqual(ScheduleChange.objects.get().group_id, self.group.pk)

    def test_cancel_in_one_group_does_not_touch_the_other(self):
        self.cancel(self.group)

        self.assertEqual(self.lesson(self.group)["status"], "cancel")
        self.assertEqual(self.lesson(self.other)["status"], "")

    def test_changes_of_two_groups_are_independent(self):
        self.cancel(self.group)
        self.cancel(self.other)

        self.assertEqual(ScheduleChange.objects.count(), 2)

        with fake_today(MONDAY):
            self.client.post(
                reverse("group_change", args=[self.group.pk]),
                {"kind": "restore", "date": "2026-10-19", "number": 1},
            )

        self.assertEqual(ScheduleChange.objects.get().group_id, self.other.pk)
        self.assertEqual(self.lesson(self.group)["status"], "")
        self.assertEqual(self.lesson(self.other)["status"], "cancel")

    def test_teacher_sees_both_groups_in_the_same_slot(self):
        with fake_today(MONDAY):
            response = self.client.get(
                reverse("teachers"),
                {"teacher": self.teacher.pk, "date": "2026-10-19"},
            )

        lessons = response.context["schedule_days"][0]["pairs"][0]["lessons"]

        self.assertEqual(
            sorted(item["group"].group_name for item in lessons),
            ["А-01", "Б-02"],
        )

    # --- страницы -------------------------------------------------------------

    def test_group_card_lists_attached_pairs_with_count(self):
        PairGroup.objects.filter(pair=self.pair, group=self.other).delete()
        make_pair(self.group, self.teacher, "Физика")

        response = self.client.get(reverse("group_card", args=[self.group.pk]))

        self.assertContains(response, 'Пары <span class="profile-count">2</span>')

    def test_teacher_card_shows_groups_of_each_pair(self):
        response = self.client.get(reverse("teacher_card", args=[self.teacher.pk]))

        self.assertContains(response, "Математика")
        self.assertContains(response, reverse("group_schedule", args=[self.group.pk]))
        self.assertContains(response, reverse("group_schedule", args=[self.other.pk]))

    def test_admin_sees_group_stats_student_does_not(self):
        with fake_today(MONDAY):
            page = self.client.get(reverse("group_schedule", args=[self.group.pk]))

        stats = page.context["group_stats"]
        self.assertEqual(stats["attached"], 1)
        self.assertEqual(stats["lessons"], 1)
        self.assertEqual(stats["teachers"], 1)
        self.assertEqual(stats["unused"], 0)
        self.assertContains(page, "Сводка")

        make_pair(self.group, self.teacher, "Лишняя")
        with fake_today(MONDAY):
            page = self.client.get(reverse("group_schedule", args=[self.group.pk]))
        self.assertEqual(page.context["group_stats"]["unused"], 1)

        self.client.force_login(self.user)
        with fake_today(MONDAY):
            page = self.client.get(reverse("group_schedule", args=[self.group.pk]))

        self.assertIsNone(page.context["group_stats"])
        self.assertNotContains(page, "Сводка")

    def test_group_pages_do_not_query_per_pair(self):
        def count():
            with fake_today(MONDAY):
                with CaptureQueriesContext(connection) as ctx:
                    self.client.get(
                        reverse("teacher_card", args=[self.teacher.pk])
                    )
            return len(ctx)

        count()
        few = count()

        for index in range(5):
            pair = make_pair(self.group, self.teacher, f"Предмет {index}")
            PairGroup.objects.create(pair=pair, group=self.other)

        self.assertEqual(count(), few)

    def test_deleting_a_group_keeps_its_pairs(self):
        self.other.delete()

        self.assertTrue(Pair.objects.filter(pk=self.pair.pk).exists())
        self.assertEqual(self.pair.groups.count(), 1)

    def test_css_has_stats_and_warning_styles(self):
        css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
        block = css[css.index("Раунд 19"):]

        self.assertIn(".group-stats", block)
        self.assertIn("#id_pair-groups", block)
        self.assertIn(".message.warning", css)


class ZipExportTests(BaseTestCase):
    """«Скачать всё одним ZIP»: те же CSV, что и по одному."""

    def setUp(self):
        self.client.force_login(self.admin)

    def archive(self):
        import io
        import zipfile

        response = self.client.get(reverse("workshop_export_all"))

        return response, zipfile.ZipFile(io.BytesIO(response.content))

    def test_zip_has_every_set_once(self):
        response, archive = self.archive()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertRegex(
            response["Content-Disposition"],
            r'^attachment; filename="raspisite_\d{4}-\d{2}-\d{2}\.zip"$',
        )
        self.assertEqual(
            archive.namelist(),
            [f"raspisite_{kind}.csv" for kind in
             ("bells", "teachers", "groups", "pairs", "schedule", "diary")],
        )

    def test_files_are_the_same_as_single_exports(self):
        _, archive = self.archive()

        for kind in ("teachers", "pairs", "schedule"):
            single = self.client.get(
                reverse("workshop_export"), {"kind": kind}
            ).content

            self.assertEqual(archive.read(f"raspisite_{kind}.csv"), single)

    def test_each_file_starts_with_bom_and_headers(self):
        _, archive = self.archive()

        self.assertTrue(
            archive.read("raspisite_groups.csv").startswith(
                "\ufeffНазвание;Курс;Смена;Куратор;Факультет".encode("utf-8")
            )
        )

    def test_staff_only(self):
        self.client.force_login(self.user)

        self.assertEqual(
            self.client.get(reverse("workshop_export_all")).status_code, 403
        )
        self.client.logout()
        self.assertEqual(
            self.client.get(reverse("workshop_export_all")).status_code, 302
        )

    def test_workshop_has_zip_link_and_diary_card(self):
        page = self.client.get(reverse("workshop"))

        self.assertContains(page, reverse("workshop_export_all"))
        self.assertContains(page, "Дневник: экспорт и импорт")
        self.assertNotIn("diary", [key for key, _ in page.context["data_kinds"]])
        self.assertNotContains(page, '<option value="diary"')


class DiaryCsvTests(BaseTestCase):
    """Оценки дневника в CSV: выгрузка, загрузка «наложить» и «заменить»."""

    HEAD = (
        "Студент (логин);ФИО;Дата;Номер пары;Предмет;Преподаватель;"
        "Оценка;Поставил\r\n"
    )
    DAY = date(2026, 10, 19)

    def setUp(self):
        self.client.force_login(self.admin)
        self.second = get_user_model().objects.create_user(
            "second", password=PASSWORD, last_name="Второв", first_name="Иван"
        )

    def mark(self, student=None, number=1, kind="score", score=85, **extra):
        return Mark.objects.create(
            student=student or self.user, pair=self.pair,
            lesson_date=self.DAY, pair_number=number, kind=kind,
            score=score, **extra,
        )

    def row(self, login="student", day="19.10.2026", number=1, mark="85",
            giver=""):
        return (
            f"{login};;{day};{number};Математика;Иванов И. И.;{mark};{giver}\r\n"
        )

    def upload(self, content, dry_run=False, mode="overlay", confirm=False):
        post = {
            "action": "import_csv", "kind": "diary", "mode": mode,
            "file": SimpleUploadedFile(
                "marks.csv", content.encode("utf-8-sig"),
                content_type="text/csv",
            ),
        }

        if dry_run:
            post["dry_run"] = "1"

        if confirm:
            post["confirm_replace"] = "1"

        return self.client.post(reverse("workshop"), post)

    def report(self, response):
        return response.context["import_report"]

    def export(self):
        return self.client.get(
            reverse("workshop_export"), {"kind": "diary"}
        ).content.decode("utf-8-sig").splitlines()

    # --- выгрузка -----------------------------------------------------------

    def test_export_rows(self):
        self.mark(teacher=self.teacher)
        self.mark(self.second, kind="absent", score=None)
        self.mark(number=2, kind="ill", score=None)

        lines = self.export()

        self.assertEqual(lines[0], self.HEAD.strip())
        self.assertEqual(
            lines[1],
            "student;;19.10.2026;1;Математика;Иванов И. И.;85;Иванов И. И.",
        )
        self.assertEqual(
            lines[2], "second;Второв Иван;19.10.2026;1;Математика;Иванов И. И.;Н;"
        )
        self.assertEqual(
            lines[3], "student;;19.10.2026;2;Математика;Иванов И. И.;Б;"
        )

    def test_headers_match_the_module(self):
        from diary.csv_marks import HEADERS
        from schedule.csv_io import KINDS

        self.assertEqual(KINDS["diary"]["headers"], HEADERS)

    def test_template_has_only_headers(self):
        response = self.client.get(
            reverse("workshop_export"), {"kind": "diary", "template": "1"}
        )

        self.assertEqual(
            response.content.decode("utf-8-sig").strip(), self.HEAD.strip()
        )

    def test_export_round_trip(self):
        self.mark(teacher=self.teacher)
        self.mark(self.second, kind="absent", score=None)
        before = self.export()

        Mark.objects.all().delete()
        report = self.report(self.upload("\n".join(before)))

        self.assertEqual(report["errors"], [])
        self.assertEqual(report["created"], 2)
        self.assertEqual(self.export(), before)

    # --- «наложить» ---------------------------------------------------------

    def test_overlay_creates_updates_and_keeps_others(self):
        keep = self.mark(self.second, number=3)
        old = self.mark()

        report = self.report(self.upload(
            self.HEAD
            + self.row(mark="Н")
            + self.row(number=2, mark="70", giver="Иванов И. И.")
        ))

        self.assertEqual(
            (report["created"], report["updated"], report["unchanged"]),
            (1, 1, 0),
        )
        self.assertEqual(report["deleted"], 0)
        old.refresh_from_db()
        self.assertEqual(old.kind, "absent")
        self.assertIsNone(old.score)
        self.assertTrue(Mark.objects.filter(pk=keep.pk).exists())
        self.assertEqual(
            Mark.objects.get(pair_number=2).teacher_id, self.teacher.pk
        )

    def test_same_row_is_unchanged(self):
        self.mark()

        report = self.report(self.upload(self.HEAD + self.row()))

        self.assertEqual(report["unchanged"], 1)
        self.assertEqual(Mark.objects.count(), 1)

    def test_iso_date_and_letters_are_understood(self):
        report = self.report(self.upload(
            self.HEAD + self.row(day="2026-10-19", mark="б")
        ))

        self.assertEqual(report["errors"], [])
        self.assertEqual(Mark.objects.get().kind, "ill")

    # --- «заменить полностью» -----------------------------------------------

    def test_replace_needs_confirmation(self):
        self.mark()

        report = self.report(self.upload(
            self.HEAD + self.row(login="second"), mode="replace"
        ))

        self.assertIn("подтверждения", report["fatal"])
        self.assertEqual(Mark.objects.count(), 1)
        self.assertEqual(Mark.objects.get().student_id, self.user.pk)

    def test_replace_removes_old_marks_and_keeps_only_the_file(self):
        self.mark()
        self.mark(number=4)

        report = self.report(self.upload(
            self.HEAD + self.row(login="second"), mode="replace",
            confirm=True,
        ))

        self.assertEqual(report["errors"], [])
        self.assertEqual(report["deleted"], 2)
        self.assertEqual(report["created"], 1)
        self.assertTrue(report["saved"])
        self.assertEqual(
            list(Mark.objects.values_list("student__username", flat=True)),
            ["second"],
        )

    def test_replace_with_errors_deletes_nothing(self):
        self.mark()

        report = self.report(self.upload(
            self.HEAD + self.row(login="second") + self.row(login="нет"),
            mode="replace", confirm=True,
        ))

        self.assertEqual(len(report["errors"]), 1)
        self.assertEqual(Mark.objects.count(), 1)
        self.assertEqual(Mark.objects.get().student_id, self.user.pk)

    def test_dry_run_changes_nothing_in_both_modes(self):
        self.mark()

        for mode in ("overlay", "replace"):
            with self.subTest(mode=mode):
                report = self.report(self.upload(
                    self.HEAD + self.row(login="second"),
                    dry_run=True, mode=mode, confirm=True,
                ))

                self.assertEqual(report["errors"], [])
                self.assertFalse(report["saved"])
                self.assertEqual(Mark.objects.count(), 1)

    def test_overlay_mode_ignores_replace_confirmation_without_mode(self):
        self.mark()

        self.upload(self.HEAD + self.row(login="second"), confirm=True)

        self.assertEqual(Mark.objects.count(), 2)

    # --- ошибки --------------------------------------------------------------

    def test_row_errors_are_listed_and_nothing_is_saved(self):
        report = self.report(self.upload(
            self.HEAD
            + self.row(login="нет")
            + self.row(login="admin2")
            + self.row(day="31.02.2026")
            + self.row(number=9)
            + self.row(mark="101")
            + self.row(mark="")
            + "student;;19.10.2026;1;Химия;Иванов И. И.;5;\r\n"
            + self.row(giver="Нет Н. Н.")
            + self.row()
        ))

        errors = report["errors"]

        self.assertEqual(len(errors), 8)
        self.assertIn("студент «нет» не найден", errors[0])
        self.assertIn("студент «admin2» не найден", errors[1])
        self.assertIn("ДД.ММ.ГГГГ", errors[2])
        self.assertIn("от 1 до 4", errors[3])
        self.assertIn("«Оценка»", errors[4])
        self.assertIn("пуст", errors[5])
        self.assertIn("не найдена", errors[6])
        self.assertIn("преподаватель «Нет Н. Н.» не найден", errors[7])
        self.assertFalse(Mark.objects.exists())

    def test_duplicate_row_is_an_error(self):
        report = self.report(self.upload(
            self.HEAD + self.row() + self.row(mark="90")
        ))

        self.assertIn("повторяет строку", report["errors"][0])
        self.assertFalse(Mark.objects.exists())

    def test_wrong_headers_are_rejected(self):
        report = self.report(self.upload("Логин;Оценка\r\nstudent;5\r\n"))

        self.assertIn("заголовок файла не подходит", report["fatal"])

    # --- страница ------------------------------------------------------------

    def test_report_is_shown_in_the_diary_card(self):
        self.mark()

        response = self.upload(
            self.HEAD + self.row(login="second"), mode="replace", confirm=True
        )
        html = response.content.decode()
        card = html[html.index("Дневник: экспорт и импорт"):]

        self.assertIn("Дневник (оценки)", card)
        self.assertIn("прежних оценок: 1", card)
        # Отчёт один и показан только в карточке дневника
        self.assertEqual(html.count("workshop-report-title"), 1)

    def test_diary_import_has_bigger_limits(self):
        from schedule.csv_io import max_bytes

        self.assertGreater(max_bytes("diary"), max_bytes("bells"))
        self.assertEqual(max_bytes("bells"), 2 * 1024 * 1024)

    def test_staff_only(self):
        self.client.force_login(self.user)

        response = self.client.get(
            reverse("workshop_export"), {"kind": "diary"}
        )

        self.assertEqual(response.status_code, 403)

    def test_import_does_not_query_per_row_for_lookups(self):
        rows = "".join(self.row(number=n) for n in range(1, 5))
        self.upload(self.HEAD + rows)
        Mark.objects.all().delete()

        with CaptureQueriesContext(connection) as ctx:
            self.upload(self.HEAD + rows)

        pair_lookups = [
            q for q in ctx.captured_queries if '"Pairs"' in q["sql"]
            and "WHERE" in q["sql"] and "pair_name" in q["sql"]
        ]

        self.assertEqual(len(pair_lookups), 1)


class MainPageTests(BaseTestCase):
    """Главная страница: слово RASPISITE, надпись ЕКЕБ и 12 звёзд по кругу."""

    def setUp(self):
        self.client.force_login(self.user)

    def test_title_subtitle_and_twelve_stars(self):
        response = self.client.get(reverse("home"))
        html = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "mainpage.html")
        self.assertIn('class="hero-title" aria-label="RASPISITE"', html)
        self.assertIn('<p class="hero-sub">ЕКЕБ</p>', html)
        self.assertEqual(html.count('class="star"'), 12)

    def test_stars_are_arranged_in_a_circle(self):
        html = self.client.get(reverse("home")).content.decode()

        points = re.findall(r'class="star" href="#star" transform="translate\(([-\d.]+) ([-\d.]+)\)"', html)
        radii = {round((float(x) ** 2 + float(y) ** 2) ** 0.5) for x, y in points}

        self.assertEqual(len(points), 12)
        self.assertEqual(len(radii), 1)

    def test_no_script_and_no_advantages_list(self):
        html = self.client.get(reverse("home")).content.decode()

        # Скрипты шапки (класс «js», меню) есть на всех страницах; в самой
        # главной части страницы (внутри <main>) скриптов нет
        self.assertNotIn("<script", html[html.index("<main"):])
        self.assertNotIn("<ul", html)
        self.assertNotIn("преимущ", html.lower())

    def test_page_requires_login(self):
        self.client.logout()

        self.assertEqual(self.client.get(reverse("home")).status_code, 302)


class CuratorChoiceTests(BaseTestCase):
    """В Кузне куратором группы нельзя выбрать действующего куратора."""

    def setUp(self):
        self.client.force_login(self.admin)
        self.second = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02",
            group_course=self.course,
            shift=self.shift,
        )
        self.petrov = make_teacher("Петров П. П.", "teacherpetrov@gmail.com")

    def offered(self, **params):
        response = self.client.get(reverse("workshop"), params)
        form = response.context["cards"]["group"]["form"]

        return set(
            form.fields["group_curator"].queryset.values_list(
                "pk", flat=True
            )
        )

    def test_everyone_is_offered_when_nobody_curates(self):
        self.assertEqual(
            self.offered(), {self.teacher.pk, self.petrov.pk}
        )

    def test_active_curator_is_not_offered(self):
        self.group.group_curator = self.teacher
        self.group.save()

        self.assertEqual(self.offered(), {self.petrov.pk})

    def test_teacher_without_account_is_not_offered(self):
        legacy = Teacher.objects.create(teacher_name="Старый С. С.")

        self.assertNotIn(legacy.pk, self.offered())

    def test_former_teacher_is_not_offered(self):
        former = Teacher.objects.create(teacher_name="Бывший Б. Б.")
        set_role(self.user, ROLE_TEACHER, former)
        self.assertIn(former.pk, self.offered())

        set_role(self.user, "student")

        self.assertNotIn(former.pk, self.offered())

    def test_own_curator_stays_in_edit_form(self):
        self.group.group_curator = self.teacher
        self.group.save()
        self.second.group_curator = self.petrov
        self.second.save()

        ids = self.offered(edit="group", item=self.group.pk)

        self.assertEqual(ids, {self.teacher.pk})

    def test_group_keeps_its_old_curator_without_account(self):
        legacy = Teacher.objects.create(teacher_name="Старый С. С.")
        self.group.group_curator = legacy
        self.group.save()

        ids = self.offered(edit="group", item=self.group.pk)

        self.assertIn(legacy.pk, ids)

        # Другим группам он не предлагается
        self.assertNotIn(legacy.pk, self.offered(edit="group", item=self.second.pk))

    def test_new_group_cannot_take_active_curator(self):
        self.group.group_curator = self.teacher
        self.group.save()

        response = self.client.post(reverse("workshop"), {
            "action": "add_group",
            "group-group_name": "ПО-103",
            "group-group_course": 1,
            "group-shift": 1,
            "group-group_tag": "",
            "group-group_curator": self.teacher.pk,
        }, follow=True)

        self.assertContains(response, "Проверьте заполненные поля.")
        self.assertFalse(Group.objects.filter(group_name="ПО-103").exists())

    def test_new_group_takes_free_curator(self):
        self.client.post(reverse("workshop"), {
            "action": "add_group",
            "group-number": "03",
            "group-group_course": 1,
            "group-shift": 1,
            "group-group_tag": GroupTag.objects.create(
                code="ПО", tag_name="Программное"
            ).pk,
            "group-group_curator": self.petrov.pk,
        }, follow=True)

        self.assertEqual(
            Group.objects.get(group_name="ПО-103").group_curator_id,
            self.petrov.pk,
        )

    def test_other_groups_curator_cannot_be_set_on_update(self):
        self.second.group_curator = self.petrov
        self.second.save()

        response = self.client.post(reverse("workshop"), {
            "action": "update_item",
            "edit": "group",
            "item": self.group.pk,
            "group-group_name": "А-01",
            "group-group_course": 1,
            "group-shift": 1,
            "group-group_tag": "",
            "group-group_curator": self.petrov.pk,
        }, follow=True)

        self.assertContains(response, "Проверьте заполненные поля.")
        self.group.refresh_from_db()
        self.assertIsNone(self.group.group_curator_id)


class PairTeacherChoiceTests(BaseTestCase):
    """Преподавателя пары выбирают среди настоящих пользователей."""

    def setUp(self):
        self.client.force_login(self.admin)
        self.petrov = make_teacher("Петров П. П.", "teacherpetrov@gmail.com")
        self.legacy = Teacher.objects.create(teacher_name="Старый С. С.")

    def add_pair(self, teacher):
        return self.client.post(reverse("workshop"), {
            "action": "add_pair",
            "pair-pair_name": "Физика",
            "pair-groups": self.group.pk,
            "pair-teacher": teacher.pk,
            "pair-faculty": self.faculty.pk,
            "pair-course": self.course.pk,
        }, follow=True)

    def test_only_real_teachers_are_offered(self):
        response = self.client.get(reverse("workshop"))
        form = response.context["cards"]["pair"]["form"]
        ids = set(
            form.fields["teacher"].queryset.values_list("pk", flat=True)
        )

        self.assertEqual(ids, {self.teacher.pk, self.petrov.pk})

    def test_real_teacher_can_be_chosen(self):
        response = self.add_pair(self.petrov)

        self.assertContains(response, "Запись добавлена.")
        self.assertTrue(
            Pair.objects.filter(
                pair_name="Физика", teacher=self.petrov
            ).exists()
        )

    def test_teacher_without_account_is_rejected(self):
        response = self.add_pair(self.legacy)

        self.assertContains(response, "Проверьте заполненные поля.")
        self.assertFalse(Pair.objects.filter(pair_name="Физика").exists())

    def test_existing_pair_keeps_its_old_teacher(self):
        pair = make_pair(self.group, self.legacy, "История")

        response = self.client.post(reverse("workshop"), {
            "action": "update_item",
            "edit": "pair",
            "item": pair.pk,
            "pair-pair_name": "Всеобщая история",
            "pair-groups": self.group.pk,
            "pair-teacher": self.legacy.pk,
            "pair-faculty": self.faculty.pk,
            "pair-course": self.course.pk,
        }, follow=True)

        self.assertContains(response, "Изменения сохранены")
        pair.refresh_from_db()
        self.assertEqual(pair.pair_name, "Всеобщая история")
        self.assertEqual(pair.teacher_id, self.legacy.pk)


class CalendarLinkTests(BaseTestCase):
    """Число в календаре ведёт на расписание, подходящее роли."""

    def first_url(self, user):
        self.client.force_login(user)

        with fake_today(MONDAY):
            response = self.client.get(
                reverse("calendar"), {"year": 2026, "month": 10}
            )

        # 19 октября 2026 — понедельник третьей недели
        cell = response.context["calendar_weeks"][3][0]
        self.assertEqual(cell["iso"], "2026-10-19")

        return cell["url"], response

    def test_admin_goes_to_all_groups(self):
        url, response = self.first_url(self.admin)

        self.assertEqual(url, "/groups/?date=2026-10-19")
        self.assertContains(response, 'href="/groups/?date=2026-10-19"')

    def test_student_goes_to_own_group(self):
        set_group(self.user, self.group)
        url, _ = self.first_url(get_user_model().objects.get(pk=self.user.pk))

        self.assertEqual(
            url, f"/groups/{self.group.pk}/schedule/?date=2026-10-19"
        )

    def test_student_without_group_goes_to_all_groups(self):
        url, _ = self.first_url(self.user)

        self.assertEqual(url, "/groups/?date=2026-10-19")

    def test_teacher_goes_to_own_schedule(self):
        set_role(self.user, ROLE_TEACHER, self.teacher)
        url, _ = self.first_url(get_user_model().objects.get(pk=self.user.pk))

        self.assertEqual(
            url, f"/teachers/?teacher={self.teacher.pk}&date=2026-10-19"
        )

    def test_unlinked_teacher_goes_to_teachers_page(self):
        # Старая запись: роль «Преподаватель» без привязки к Teacher
        Profile.objects.update_or_create(
            user=self.user, defaults={"role": ROLE_TEACHER, "teacher": None}
        )
        url, _ = self.first_url(get_user_model().objects.get(pk=self.user.pk))

        self.assertEqual(url, "/teachers/?date=2026-10-19")

    def test_teacher_link_opens_that_week(self):
        set_role(self.user, ROLE_TEACHER, self.teacher)
        user = get_user_model().objects.get(pk=self.user.pk)
        url, _ = self.first_url(user)

        with fake_today(SUNDAY):
            response = self.client.get(url)

        self.assertEqual(
            response.context["selected_teacher_id"], self.teacher.pk
        )
        self.assertEqual(
            response.context["schedule_days"][0]["label"], "19 окт"
        )


TUESDAY = date(2026, 10, 20)


class ChangeTestCase(BaseTestCase):
    """Общие помощники для тестов разовых правок."""

    def setUp(self):
        self.client.force_login(self.admin)
        self.teacher2 = make_teacher("Петров П. П.", "teacherpetrov@gmail.com")

        # Правки на прошедшие даты запрещены, поэтому «сегодня» в этих тестах
        # всё время понедельник 19.10.2026
        today = fake_today(MONDAY)
        today.start()
        self.addCleanup(today.stop)

    def schedule_url(self, day="2026-10-19", **extra):
        query = "".join(f"&{name}={value}" for name, value in extra.items())

        return (
            reverse("group_schedule", args=[self.group.pk])
            + f"?date={day}&edit=1{query}"
        )

    def open_form(self, act, number=1, day="2026-10-19", **extra):
        """Страница расписания с раскрытой формой переноса или замены."""
        with fake_today(MONDAY):
            return self.client.get(
                self.schedule_url(
                    day, act=act, slot=day, number=number, **extra
                )
            )

    def errors(self, response):
        """Тексты ошибок, оставленные ответом (сообщения)."""
        return [
            str(message)
            for message in get_messages(response.wsgi_request)
            if message.level == message_levels.ERROR
        ]

    def post(self, kind, number=1, day="2026-10-19", **extra):
        return self.client.post(
            reverse("group_change", args=[self.group.pk]),
            {"kind": kind, "date": day, "number": number, **extra},
        )

    def group_lesson(self, weekday_index, number):
        with fake_today(MONDAY):
            response = self.client.get(
                reverse("group_schedule", args=[self.group.pk]),
                {"date": "2026-10-19"},
            )

        day = response.context["schedule_days"][weekday_index]
        return day["pairs"][number - 1]["lesson"]

    def teacher_lessons(self, teacher, weekday_index, number):
        with fake_today(MONDAY):
            response = self.client.get(
                reverse("teachers"),
                {"teacher": teacher.pk, "date": "2026-10-19"},
            )

        day = response.context["schedule_days"][weekday_index]
        return day["pairs"][number - 1]["lessons"]

    def busy_teacher2_on_monday(self):
        """Второй преподаватель занят в другой группе в понедельник, пара 1."""
        other_group = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02",
            group_course=self.course,
            shift=self.shift,
        )
        other_pair = make_pair(other_group, self.teacher2, "Физика")
        Day.objects.create(
            group=other_group,
            pair=other_pair,
            pair_number=1,
            weekday=Weekday.objects.get(pk=1),
        )


class ChangeAccessTests(ChangeTestCase):
    def test_four_buttons_are_visible_to_admin_in_edit_mode(self):
        response = self.client.get(self.schedule_url())
        html = response.content.decode()

        # Одна пара в неделе: перенос, отмена, замена и сброс
        self.assertEqual(html.count('class="square-button'), 4)
        self.assertContains(response, "act=move")
        self.assertContains(response, "act=replace")
        self.assertContains(response, "act=cancel")
        self.assertContains(response, 'value="restore"')

    def test_teacher_column_is_replaced_by_buttons(self):
        edit = self.client.get(self.schedule_url())
        plain = self.client.get(
            reverse("group_schedule", args=[self.group.pk]),
            {"date": "2026-10-19"},
        )

        self.assertNotContains(edit, 'class="pair-teacher"')
        self.assertContains(edit, 'class="pair-actions"')
        self.assertContains(plain, 'class="pair-teacher"')

        # Преподаватель при этом виден под названием пары
        self.assertContains(edit, "Иванов И. И.")

    def test_reset_is_disabled_until_there_is_a_change(self):
        before = self.client.get(self.schedule_url()).content.decode()
        self.assertIn("disabled", before)

        self.post("cancel")

        after = self.client.get(self.schedule_url()).content.decode()
        self.assertNotIn("disabled", after)

    def test_buttons_are_not_shown_for_empty_slots(self):
        response = self.client.get(self.schedule_url())

        # Занятие только одно, остальные слоты кнопок не получают
        self.assertEqual(
            response.content.decode().count('aria-label="Перенос пары'), 1
        )

    def test_no_buttons_without_edit_mode(self):
        response = self.client.get(
            reverse("group_schedule", args=[self.group.pk]),
            {"date": "2026-10-19"},
        )

        self.assertNotContains(response, "square-button")

    def test_student_has_no_buttons_and_cannot_change(self):
        self.client.force_login(self.user)

        response = self.client.get(
            self.schedule_url(act="move", slot="2026-10-19", number=1)
        )
        self.assertNotContains(response, "square-button")
        self.assertNotContains(response, 'name="new_date"')
        self.assertIsNone(response.context["edit_form"])

        response = self.post("cancel")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(ScheduleChange.objects.exists())

    def test_anonymous_is_redirected(self):
        self.client.logout()
        response = self.post("cancel")

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ScheduleChange.objects.exists())

    def test_unknown_kind_and_bad_params(self):
        self.assertEqual(self.post("explode").status_code, 404)
        self.assertEqual(self.post("cancel", number=9).status_code, 404)
        self.assertEqual(self.post("cancel", day="oops").status_code, 404)


class CancelTests(ChangeTestCase):
    def test_cancel_marks_lesson_and_keeps_base_schedule(self):
        response = self.post("cancel")

        self.assertRedirects(
            response, self.schedule_url(), fetch_redirect_response=False
        )

        change = ScheduleChange.objects.get()
        self.assertEqual(change.change_type, "CANCEL")
        self.assertEqual(change.old_pair_number, 1)
        self.assertEqual(change.calendar.date, MONDAY)

        lesson = self.group_lesson(0, 1)
        self.assertEqual(lesson["status"], "cancel")

        # Постоянное расписание не тронуто
        self.assertEqual(Day.objects.filter(group=self.group).count(), 1)

    def test_cancel_applies_only_to_its_date(self):
        self.post("cancel")

        with fake_today(MONDAY):
            response = self.client.get(
                reverse("group_schedule", args=[self.group.pk]),
                {"date": "2026-10-26"},
            )

        lesson = response.context["schedule_days"][0]["pairs"][0]["lesson"]
        self.assertEqual(lesson["status"], "")

    def test_cancel_twice_keeps_one_record(self):
        self.post("cancel")
        self.post("cancel")

        self.assertEqual(ScheduleChange.objects.count(), 1)

    def test_restore_removes_change(self):
        self.post("cancel")
        self.post("restore")

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertEqual(self.group_lesson(0, 1)["status"], "")

    def test_empty_slot_cannot_be_cancelled(self):
        response = self.post("cancel", number=2)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ScheduleChange.objects.exists())

    def test_holiday_cannot_be_changed(self):
        Calendar.objects.create(
            date=MONDAY, weekday=1, is_holiday=True, holiday_name="Праздник"
        )
        self.post("cancel")

        self.assertFalse(ScheduleChange.objects.exists())

    def test_cancel_is_visible_on_all_groups_and_teacher_pages(self):
        self.post("cancel")

        with fake_today(MONDAY):
            response = self.client.get(
                reverse("groups"), {"date": "2026-10-19"}
            )

        lesson = response.context["schedule_groups"][0]["pairs"][0]["lesson"]
        self.assertEqual(lesson["status"], "cancel")

        lessons = self.teacher_lessons(self.teacher, 0, 1)
        self.assertEqual(lessons[0]["status"], "cancel")


class ReplaceTests(ChangeTestCase):
    def test_form_opens_under_the_pair(self):
        response = self.open_form("replace")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="new_teacher"')
        self.assertContains(response, 'name="new_pair_name"')
        self.assertContains(response, "Математика")
        self.assertNotContains(response, 'name="new_date"')
        self.assertTemplateUsed(response, "days.html")

        # Кнопка «Замена» подсвечена как открытая
        self.assertContains(response, "is-active")

    def test_only_real_teachers_are_offered(self):
        legacy = Teacher.objects.create(teacher_name="Старый С. С.")

        response = self.open_form("replace")
        ids = set(
            response.context["edit_form"]["teachers"].values_list(
                "pk", flat=True
            )
        )

        # Заменяемого преподавателя в списке нет, остальные — с аккаунтом
        self.assertEqual(ids, {self.teacher2.pk})
        self.assertNotIn(legacy.pk, ids)

    def test_teacher_without_account_is_rejected(self):
        legacy = Teacher.objects.create(teacher_name="Старый С. С.")

        response = self.post("replace", new_teacher=legacy.pk)

        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.errors(response))
        self.assertFalse(ScheduleChange.objects.exists())

    def test_replace_teacher(self):
        response = self.post("replace", new_teacher=self.teacher2.pk)

        self.assertRedirects(
            response, self.schedule_url(), fetch_redirect_response=False
        )

        change = ScheduleChange.objects.get()
        self.assertEqual(change.change_type, "REPLACE")
        self.assertEqual(change.new_teacher_id, self.teacher2.pk)

        lesson = self.group_lesson(0, 1)
        self.assertEqual(lesson["status"], "replace")
        self.assertEqual(lesson["teacher"], "Петров П. П.")
        self.assertEqual(lesson["subject"], "Математика")

    def test_replace_name_only(self):
        self.post("replace", new_pair_name="  Алгебра   и начала ")

        lesson = self.group_lesson(0, 1)
        self.assertEqual(lesson["subject"], "Алгебра и начала")
        self.assertEqual(lesson["teacher"], "Иванов И. И.")

    def test_replacement_shows_on_teacher_pages(self):
        self.post("replace", new_teacher=self.teacher2.pk)

        new = self.teacher_lessons(self.teacher2, 0, 1)
        self.assertEqual(new[0]["status"], "replace-in")
        self.assertEqual(new[0]["group"].pk, self.group.pk)

        old = self.teacher_lessons(self.teacher, 0, 1)
        self.assertEqual(old[0]["status"], "replace-out")

    def test_nothing_to_replace_is_an_error(self):
        response = self.post("replace")

        # Ошибка — сообщением, форма остаётся раскрытой
        self.assertRedirects(
            response,
            self.schedule_url(act="replace", slot="2026-10-19", number=1),
            fetch_redirect_response=False,
        )
        self.assertTrue(self.errors(response))
        self.assertFalse(ScheduleChange.objects.exists())

    def test_error_is_shown_on_page_with_open_form(self):
        response = self.client.post(
            reverse("group_change", args=[self.group.pk]),
            {
                "kind": "replace", "date": "2026-10-19", "number": 1,
                "new_pair_name": "  ",
            },
            follow=True,
        )

        self.assertContains(response, "Выберите другого преподавателя")
        self.assertContains(response, 'name="new_teacher"')
        self.assertIsNotNone(response.context["edit_form"])

    def test_same_values_are_not_a_replacement(self):
        response = self.post(
            "replace",
            new_teacher=self.teacher.pk,
            new_pair_name="Математика",
        )

        self.assertTrue(self.errors(response))
        self.assertFalse(ScheduleChange.objects.exists())

    def test_busy_teacher_is_rejected(self):
        self.busy_teacher2_on_monday()
        response = self.post("replace", new_teacher=self.teacher2.pk)

        self.assertEqual(response.status_code, 302)
        self.assertIn("Б-02", self.errors(response)[0])
        self.assertFalse(ScheduleChange.objects.exists())

    def test_teacher_busy_group_can_be_freed_by_cancel(self):
        self.busy_teacher2_on_monday()

        other_group = Group.objects.get(group_name="Б-02")
        self.client.post(
            reverse("group_change", args=[other_group.pk]),
            {"kind": "cancel", "date": "2026-10-19", "number": 1},
        )

        self.post("replace", new_teacher=self.teacher2.pk)
        self.assertEqual(
            ScheduleChange.objects.filter(change_type="REPLACE").count(), 1
        )

    def test_unknown_teacher_is_rejected(self):
        response = self.post("replace", new_teacher=99999)

        self.assertTrue(self.errors(response))
        self.assertFalse(ScheduleChange.objects.exists())

    def test_replacing_cancel_with_replace_keeps_one_change(self):
        self.post("cancel")
        self.post("replace", new_teacher=self.teacher2.pk)

        change = ScheduleChange.objects.get()
        self.assertEqual(change.change_type, "REPLACE")

    def test_form_remembers_current_replacement(self):
        self.post("replace", new_teacher=self.teacher2.pk)

        response = self.open_form("replace")

        self.assertEqual(
            response.context["edit_form"]["values"]["new_teacher"],
            self.teacher2.pk,
        )

    def test_form_keeps_typed_values_after_error(self):
        response = self.post(
            "replace",
            new_teacher=self.teacher2.pk,
            new_pair_name="x" * 151,
        )

        page = self.client.get(response.url)
        values = page.context["edit_form"]["values"]

        self.assertEqual(values["new_teacher"], str(self.teacher2.pk))
        self.assertEqual(values["new_pair_name"], "x" * 151)


class MoveTests(ChangeTestCase):
    def test_form_opens_under_the_pair(self):
        response = self.open_form("move")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="new_date"')
        self.assertContains(response, 'name="new_number"')
        self.assertNotContains(response, 'name="new_teacher"')
        self.assertTemplateUsed(response, "days.html")

    def test_only_one_form_is_open(self):
        response = self.open_form("move")
        html = response.content.decode()

        self.assertEqual(html.count('class="change-inline"'), 1)

    def test_form_is_not_opened_for_empty_slot_or_bad_link(self):
        for params in (
            {"act": "move", "slot": "2026-10-19", "number": 2},
            {"act": "move", "slot": "2026-10-19", "number": 9},
            {"act": "move", "slot": "oops", "number": 1},
            {"act": "explode", "slot": "2026-10-19", "number": 1},
            {"act": "move", "slot": "2026-11-30", "number": 1},
        ):
            with self.subTest(params=params):
                response = self.client.get(
                    self.schedule_url(**params)
                )

                self.assertEqual(response.status_code, 200)
                self.assertIsNone(response.context["edit_form"])
                self.assertNotContains(response, 'class="change-inline"')

    def test_form_is_not_opened_for_moved_in_pair(self):
        self.post("move", new_date="2026-10-20", new_number=2)

        response = self.open_form("move", number=2, day="2026-10-20")

        self.assertIsNone(response.context["edit_form"])

    def test_old_change_page_address_redirects_to_edit_mode(self):
        response = self.client.get(
            reverse("group_change", args=[self.group.pk]),
            {"kind": "move", "date": "2026-10-19", "number": 1},
        )

        self.assertRedirects(
            response,
            self.schedule_url(act="move", slot="2026-10-19", number=1),
            fetch_redirect_response=False,
        )

        response = self.client.get(
            reverse("group_change", args=[self.group.pk]),
            {"kind": "cancel", "date": "2026-10-19", "number": 1},
        )

        self.assertRedirects(
            response, self.schedule_url(), fetch_redirect_response=False
        )
        self.assertFalse(ScheduleChange.objects.exists())

    def test_form_remembers_current_move(self):
        self.post("move", new_date="2026-10-20", new_number=3)

        values = self.open_form("move").context["edit_form"]["values"]

        self.assertEqual(values["new_date"], "2026-10-20")
        self.assertEqual(values["new_number"], 3)

    def test_form_keeps_typed_values_after_error(self):
        response = self.post("move", new_date="2026-10-20", new_number=9)

        page = self.client.get(response.url)
        values = page.context["edit_form"]["values"]

        self.assertEqual(values["new_date"], "2026-10-20")
        self.assertEqual(values["new_number"], "9")

    def test_move_to_another_day(self):
        response = self.post("move", new_date="2026-10-20", new_number=2)

        self.assertRedirects(
            response, self.schedule_url(), fetch_redirect_response=False
        )

        change = ScheduleChange.objects.get()
        self.assertEqual(change.change_type, "MOVE")
        self.assertEqual(change.calendar.date, MONDAY)
        self.assertEqual(change.new_calendar.date, TUESDAY)
        self.assertEqual(change.new_pair_number, 2)

        self.assertEqual(self.group_lesson(0, 1)["status"], "moved-from")

        moved = self.group_lesson(1, 2)
        self.assertEqual(moved["status"], "moved-to")
        self.assertEqual(moved["subject"], "Математика")
        self.assertFalse(moved["editable"])

        # Постоянное расписание не тронуто
        self.assertEqual(Day.objects.filter(group=self.group).count(), 1)

    def test_moved_pair_shows_on_teacher_page(self):
        self.post("move", new_date="2026-10-20", new_number=2)

        lessons = self.teacher_lessons(self.teacher, 1, 2)
        self.assertEqual(lessons[0]["status"], "moved-to")

        old = self.teacher_lessons(self.teacher, 0, 1)
        self.assertEqual(old[0]["status"], "moved-from")

    def test_move_within_same_day(self):
        self.post("move", new_date="2026-10-19", new_number=3)

        self.assertEqual(self.group_lesson(0, 1)["status"], "moved-from")
        self.assertEqual(self.group_lesson(0, 3)["status"], "moved-to")

    def test_move_to_same_slot_is_rejected(self):
        response = self.post("move", new_date="2026-10-19", new_number=1)

        self.assertTrue(self.errors(response))
        self.assertFalse(ScheduleChange.objects.exists())

    def test_move_to_busy_slot_of_group_is_rejected(self):
        Day.objects.create(
            group=self.group,
            pair=self.pair,
            pair_number=2,
            weekday=Weekday.objects.get(pk=2),
        )

        response = self.post("move", new_date="2026-10-20", new_number=2)

        self.assertTrue(self.errors(response))
        self.assertFalse(ScheduleChange.objects.exists())

    def test_move_to_slot_freed_by_cancel_is_allowed(self):
        Day.objects.create(
            group=self.group,
            pair=self.pair,
            pair_number=2,
            weekday=Weekday.objects.get(pk=2),
        )
        self.post("cancel", number=2, day="2026-10-20")

        self.post("move", new_date="2026-10-20", new_number=2)

        self.assertEqual(
            ScheduleChange.objects.filter(change_type="MOVE").count(), 1
        )

    def test_move_to_sunday_is_rejected(self):
        response = self.post("move", new_date="2026-10-25", new_number=1)

        self.assertTrue(self.errors(response))
        self.assertFalse(ScheduleChange.objects.exists())

    def test_move_to_holiday_is_rejected(self):
        Calendar.objects.create(
            date=TUESDAY, weekday=2, is_holiday=True, holiday_name="Праздник"
        )
        response = self.post("move", new_date="2026-10-20", new_number=2)

        self.assertTrue(self.errors(response))
        self.assertFalse(ScheduleChange.objects.exists())

    def test_move_when_teacher_is_busy_is_rejected(self):
        # Иванов ведёт у другой группы во вторник, пара 2
        other_group = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02",
            group_course=self.course,
            shift=self.shift,
        )
        other_pair = make_pair(other_group, self.teacher, "Алгебра")
        Day.objects.create(
            group=other_group,
            pair=other_pair,
            pair_number=2,
            weekday=Weekday.objects.get(pk=2),
        )

        response = self.post("move", new_date="2026-10-20", new_number=2)

        self.assertIn("Б-02", self.errors(response)[0])
        self.assertFalse(ScheduleChange.objects.exists())

    def test_bad_number_and_date_are_rejected(self):
        response = self.post("move", new_date="2026-10-20", new_number=9)
        self.assertTrue(self.errors(response))

        response = self.post("move", new_date="", new_number=2)
        self.assertTrue(self.errors(response))

        self.assertFalse(ScheduleChange.objects.exists())

    def test_moved_in_pair_cannot_be_edited_on_new_day(self):
        self.post("move", new_date="2026-10-20", new_number=2)

        response = self.post("cancel", number=2, day="2026-10-20")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(ScheduleChange.objects.count(), 1)

    def test_restore_returns_moved_pair(self):
        self.post("move", new_date="2026-10-20", new_number=2)
        self.post("restore")

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertEqual(self.group_lesson(0, 1)["status"], "")
        self.assertIsNone(self.group_lesson(1, 2))


class WorkshopEditTests(BaseTestCase):
    """Изменение и удаление записей в Кузне (режим редактирования)."""

    def setUp(self):
        self.client.force_login(self.admin)

    def edit_url(self, key, item=None, **extra):
        query = {"edit": key, **extra}

        if item is not None:
            query["item"] = item

        return reverse("workshop") + "?" + "&".join(
            f"{name}={value}" for name, value in query.items()
        )

    def post(self, action, key, item, **fields):
        data = {"action": action, "edit": key, "item": item}
        data.update(fields)

        return self.client.post(reverse("workshop"), data, follow=True)

    def group_fields(self, **overrides):
        data = {
            "group-number": "05",
            "group-group_course": 1,
            "group-shift": 1,
            "group-group_tag": self.faculty.pk,
            "group-group_curator": self.teacher.pk,
        }
        data.update(overrides)

        return data

    def second_group_with_pair(self):
        other_teacher = make_teacher("Петров П. П.", "teacherpetrov@gmail.com")
        other_group = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02",
            group_course=self.course,
            shift=self.shift,
        )
        other_pair = make_pair(other_group, other_teacher, "Физика")
        Day.objects.create(
            group=other_group,
            pair=other_pair,
            pair_number=1,
            weekday=Weekday.objects.get(pk=1),
        )

        return other_teacher, other_group, other_pair

    # --- вход в режим и выбор записи --------------------------------------

    def test_edit_button_is_under_add_in_every_card(self):
        response = self.client.get(reverse("workshop"))

        for key in ("group_tag", "teacher_tag", "group", "pair", "semester"):
            self.assertContains(response, f"edit={key}")
            self.assertFalse(response.context["cards"][key]["editing"])

        self.assertNotContains(response, 'value="update_item"')
        self.assertNotContains(response, 'value="delete_item"')

    def test_edit_mode_lists_existing_items_instead_of_form(self):
        response = self.client.get(self.edit_url("group"))
        card = response.context["cards"]["group"]

        self.assertTrue(card["editing"])
        self.assertIsNone(card["item"])
        self.assertEqual(
            [entry["label"] for entry in card["items"]], ["А-01"]
        )

        # Пока запись не выбрана, есть только «Отменить»
        self.assertContains(response, "Отменить")
        self.assertNotContains(response, 'value="update_item"')
        self.assertNotContains(response, 'value="delete_item"')

    def test_choosing_group_shows_its_settings(self):
        self.group.group_curator = self.teacher
        self.group.save()

        response = self.client.get(self.edit_url("group", self.group.pk))
        card = response.context["cards"]["group"]

        self.assertEqual(card["item"].pk, self.group.pk)
        # Название собирается из факультета, курса и номера, вручную его
        # не пишут; у старого имени «А-01» нужного вида нет — номер пуст
        self.assertNotIn("group_name", card["form"].fields)
        self.assertEqual(card["form"]["group_tag"].value(), self.faculty.pk)
        self.assertEqual(
            card["form"]["group_curator"].value(), self.teacher.pk
        )
        self.assertEqual(card["form"]["shift"].value(), self.shift.pk)

        self.assertContains(response, 'value="update_item"')
        self.assertContains(response, 'value="delete_item"')
        self.assertContains(response, "Отменить")

    def test_only_one_form_is_in_edit_mode(self):
        response = self.client.get(self.edit_url("group", self.group.pk))
        cards = response.context["cards"]

        self.assertTrue(cards["group"]["editing"])

        for key in ("group_tag", "teacher_tag", "pair"):
            self.assertFalse(cards[key]["editing"])

        self.assertEqual(response.content.count(b'value="update_item"'), 1)

    def test_unknown_edit_key_is_ignored(self):
        response = self.client.get(self.edit_url("user"))

        self.assertEqual(response.status_code, 200)

        for card in response.context["cards"].values():
            self.assertFalse(card["editing"])

    def test_missing_item_is_reported(self):
        response = self.client.get(self.edit_url("group", 9999))

        self.assertContains(response, "Запись не найдена")
        self.assertIsNone(response.context["cards"]["group"]["item"])

    def test_cancel_link_leaves_edit_mode(self):
        response = self.client.get(self.edit_url("group", self.group.pk))
        cancel = response.context["cards"]["group"]["cancel_url"]

        self.assertNotIn("edit=", cancel)

        page = self.client.get(cancel)
        self.assertFalse(page.context["cards"]["group"]["editing"])

    def test_bell_settings_are_kept_in_edit_links(self):
        response = self.client.get(
            self.edit_url("group", time_shift=2, time_mode="break")
        )

        self.assertEqual(response.context["selected_shift_id"], 2)
        self.assertEqual(response.context["selected_time_mode"], "break")
        self.assertIn(
            "time_shift=2", response.context["cards"]["group"]["cancel_url"]
        )

    # --- изменение ---------------------------------------------------------

    def test_update_group_curator_course_and_shift(self):
        second_shift = Shift.objects.get_or_create(shift_id=2)[0]

        response = self.post(
            "update_item", "group", self.group.pk,
            **self.group_fields(**{"group-shift": second_shift.pk}),
        )

        self.assertContains(response, "Изменения сохранены")

        group = Group.objects.get(pk=self.group.pk)
        self.assertEqual(group.group_name, "ТТ-105")
        self.assertEqual(group.group_course_id, 1)
        self.assertEqual(group.shift_id, second_shift.pk)
        self.assertEqual(group.group_curator_id, self.teacher.pk)

        # После сохранения запись остаётся выбранной, форма показывает новое
        card = response.context["cards"]["group"]
        self.assertEqual(card["item"].pk, self.group.pk)
        self.assertEqual(card["form"]["group_course"].value(), 1)

    def test_update_with_empty_number_is_rejected(self):
        response = self.post(
            "update_item", "group", self.group.pk,
            **self.group_fields(**{"group-number": ""}),
        )

        self.assertContains(response, "Проверьте заполненные поля.")
        self.assertEqual(Group.objects.get(pk=self.group.pk).group_name, "А-01")

        card = response.context["cards"]["group"]
        self.assertTrue(card["editing"])
        self.assertTrue(card["form"].errors)

    def test_pair_groups_can_be_attached_and_detached(self):
        _, other_group, _ = self.second_group_with_pair()

        self.post(
            "update_item", "pair", self.pair.pk,
            **{
                "pair-pair_name": "Алгебра",
                "pair-groups": [self.group.pk, other_group.pk],
                "pair-teacher": self.teacher.pk,
                "pair-faculty": self.faculty.pk,
                "pair-course": self.course.pk,
            },
        )

        pair = Pair.objects.get(pk=self.pair.pk)
        self.assertEqual(pair.pair_name, "Алгебра")
        self.assertEqual(
            set(pair.groups.values_list("pk", flat=True)),
            {self.group.pk, other_group.pk},
        )

    def test_pair_cannot_be_detached_from_group_where_it_is_scheduled(self):
        _, other_group, _ = self.second_group_with_pair()

        response = self.post(
            "update_item", "pair", self.pair.pk,
            **{
                "pair-pair_name": "Математика",
                "pair-groups": [other_group.pk],
                "pair-teacher": self.teacher.pk,
                "pair-faculty": self.faculty.pk,
                "pair-course": self.course.pk,
            },
        )

        self.assertContains(response, "Проверьте заполненные поля.")
        self.assertContains(response, "стоит в расписании группы А-01")
        self.assertTrue(
            PairGroup.objects.filter(pair=self.pair, group=self.group).exists()
        )

    def test_pair_teacher_change_warns_about_schedule_conflict(self):
        other_teacher, _, _ = self.second_group_with_pair()

        # Понедельник, пара 1: у Петрова уже стоит Физика у группы Б-02
        response = self.post(
            "update_item", "pair", self.pair.pk,
            **{
                "pair-pair_name": "Математика",
                "pair-groups": self.group.pk,
                "pair-teacher": other_teacher.pk,
                "pair-faculty": self.faculty.pk,
                "pair-course": self.course.pk,
            },
        )

        self.assertContains(response, "Изменения сохранены")
        self.assertContains(response, "Совпадение у преподавателя")
        self.assertContains(response, "в это же время ведёт занятие у группы Б-02")
        self.assertEqual(
            Pair.objects.get(pk=self.pair.pk).teacher_id, other_teacher.pk
        )

    def test_pair_teacher_change_without_conflict(self):
        other_teacher = make_teacher("Сидоров С. С.", "teachersidorov@gmail.com")

        self.post(
            "update_item", "pair", self.pair.pk,
            **{
                "pair-pair_name": "Математика",
                "pair-groups": self.group.pk,
                "pair-teacher": other_teacher.pk,
                "pair-faculty": self.faculty.pk,
                "pair-course": self.course.pk,
            },
        )

        self.assertEqual(
            Pair.objects.get(pk=self.pair.pk).teacher_id, other_teacher.pk
        )

    # --- удаление ----------------------------------------------------------

    def test_delete_asks_for_confirmation_first(self):
        set_group(self.user, self.group)

        response = self.post("delete_item", "group", self.group.pk)

        self.assertTrue(Group.objects.filter(pk=self.group.pk).exists())

        card = response.context["cards"]["group"]
        self.assertTrue(card["confirm"])
        self.assertIn("привязки пар — 1", card["confirm_text"])
        self.assertIn("занятия в расписании — 1", card["confirm_text"])
        self.assertIn("Сами пары останутся", card["confirm_text"])
        self.assertIn("Студенты (1)", card["confirm_text"])
        self.assertContains(response, 'value="delete_confirmed"')
        self.assertNotContains(response, 'value="update_item"')

    def test_confirmed_delete_removes_group_with_its_schedule(self):
        set_group(self.user, self.group)

        response = self.post("delete_confirmed", "group", self.group.pk)

        self.assertContains(response, "Удалено: А-01.")
        self.assertFalse(Group.objects.filter(pk=self.group.pk).exists())
        # Пара самостоятельная: остаётся, исчезает только привязка
        self.assertTrue(Pair.objects.filter(pk=self.pair.pk).exists())
        self.assertFalse(PairGroup.objects.filter(pair=self.pair).exists())
        self.assertFalse(Day.objects.filter(group_id=self.group.pk).exists())

        # Студент остаётся, но без группы
        user = get_user_model().objects.get(pk=self.user.pk)
        self.assertIsNone(own_group_id(user))

        # Режим редактирования остаётся: можно удалять дальше
        card = response.context["cards"]["group"]
        self.assertTrue(card["editing"])
        self.assertIsNone(card["item"])

    def test_cancel_in_confirmation_returns_to_item(self):
        response = self.post("delete_item", "group", self.group.pk)
        back = response.context["cards"]["group"]["back_url"]

        page = self.client.get(back)

        self.assertFalse(page.context["cards"]["group"]["confirm"])
        self.assertEqual(
            page.context["cards"]["group"]["item"].pk, self.group.pk
        )

    def test_tag_is_deleted_and_removed_from_teacher(self):
        tag = TeacherTag.objects.create(tag_name="Очное")
        self.teacher.teacher_tag = tag
        self.teacher.save()

        response = self.post("delete_item", "teacher_tag", tag.pk)
        self.assertIn(
            "преподавателей: 1",
            response.context["cards"]["teacher_tag"]["confirm_text"],
        )

        self.post("delete_confirmed", "teacher_tag", tag.pk)

        self.assertFalse(TeacherTag.objects.filter(pk=tag.pk).exists())
        self.assertIsNone(Teacher.objects.get(pk=self.teacher.pk).teacher_tag_id)

    def test_faculty_with_groups_cannot_be_deleted(self):
        response = self.post(
            "delete_confirmed", "group_tag", self.faculty.pk
        )

        self.assertContains(response, "Факультет нельзя удалить")
        self.assertTrue(GroupTag.objects.filter(pk=self.faculty.pk).exists())
        self.assertTrue(Group.objects.filter(pk=self.group.pk).exists())

    def test_empty_faculty_is_deleted(self):
        tag = GroupTag.objects.create(code=tag_code("Очное"), tag_name="Очное")

        self.post("delete_confirmed", "group_tag", tag.pk)

        self.assertFalse(GroupTag.objects.filter(pk=tag.pk).exists())

    def test_pair_delete_removes_its_lessons(self):
        self.post("delete_confirmed", "pair", self.pair.pk)

        self.assertFalse(Pair.objects.filter(pk=self.pair.pk).exists())
        self.assertFalse(Day.objects.filter(group=self.group).exists())
        self.assertTrue(Group.objects.filter(pk=self.group.pk).exists())

    def test_delete_of_missing_item_does_nothing(self):
        response = self.post("delete_confirmed", "group", 9999)

        self.assertContains(response, "Запись не найдена")
        self.assertEqual(Group.objects.count(), 1)

    # --- права -------------------------------------------------------------

    def test_student_cannot_edit_or_delete(self):
        self.client.force_login(self.user)

        self.assertEqual(
            self.client.get(self.edit_url("group")).status_code, 403
        )

        response = self.post("delete_confirmed", "group", self.group.pk)

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Group.objects.filter(pk=self.group.pk).exists())

    def test_adding_still_works(self):
        response = self.client.post(reverse("workshop"), {
            "action": "add_group_tag",
            "group_tag-code": "ОЧ",
            "group_tag-tag_name": "Очное",
        }, follow=True)

        self.assertContains(response, "Запись добавлена.")
        self.assertTrue(GroupTag.objects.filter(tag_name="Очное").exists())


class WorkshopRedirectTests(BaseTestCase):
    """После успешного действия Кузня переходит на обычную страницу (GET)."""

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse("workshop")

    def post(self, data, **extra):
        return self.client.post(self.url, data, **extra)

    def add_tag_data(self, name="Очное"):
        return {
            "action": "add_group_tag", "group_tag-tag_name": name,
            "group_tag-code": "ОЧ",
            "time_shift": 2, "time_mode": "break",
        }

    def test_successful_add_redirects_and_keeps_shift_and_mode(self):
        response = self.post(self.add_tag_data())

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response["Location"], f"{self.url}?time_shift=2&time_mode=break"
        )
        self.assertTrue(GroupTag.objects.filter(tag_name="Очное").exists())

    def test_reload_after_add_does_not_add_again_and_form_is_empty(self):
        self.post(self.add_tag_data())

        first = self.client.get(self.url)
        second = self.client.get(self.url)

        self.assertContains(first, "Запись добавлена.")
        self.assertNotContains(second, "Запись добавлена.")
        self.assertEqual(GroupTag.objects.filter(tag_name="Очное").count(), 1)
        self.assertNotContains(second, 'value="Очное"')

    def test_message_is_shown_once_after_redirect(self):
        response = self.post(self.add_tag_data(), follow=True)

        self.assertContains(response, "Запись добавлена.", count=1)

    def test_add_forms_switch_browser_autofill_off(self):
        html = self.client.get(self.url).content.decode()

        self.assertGreaterEqual(html.count('method="post" autocomplete="off"'), 4)

    def test_error_keeps_the_page_and_the_typed_values(self):
        GroupTag.objects.create(code=tag_code("Очное"), tag_name="Очное")

        response = self.post(self.add_tag_data("очное"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Проверьте заполненные поля.")
        self.assertContains(response, 'value="очное"')

    def test_update_redirects_back_to_the_same_item(self):
        tag = TeacherTag.objects.create(tag_name="Высшая")

        response = self.post({
            "action": "update_item", "edit": "teacher_tag", "item": tag.pk,
            "teacher_tag-tag_name": "Первая", "teacher_tag-tag_color": "#112233",
        })

        self.assertEqual(response.status_code, 302)
        self.assertIn("edit=teacher_tag", response["Location"])
        self.assertIn(f"item={tag.pk}", response["Location"])

    def test_delete_redirects_to_the_picker_without_item(self):
        tag = TeacherTag.objects.create(tag_name="Высшая")

        response = self.post({
            "action": "delete_confirmed", "edit": "teacher_tag",
            "item": tag.pk,
        })

        self.assertEqual(response.status_code, 302)
        self.assertIn("edit=teacher_tag", response["Location"])
        self.assertNotIn("item=", response["Location"])

    def test_saving_bells_redirects(self):
        response = self.post({
            "action": "save_times", "time_shift": 1, "time_mode": "study",
            "time_1_start": "08:00", "time_1_end": "08:45",
        })

        self.assertEqual(response.status_code, 302)
        self.assertIn("time_shift=1", response["Location"])

    def test_show_time_and_import_do_not_redirect(self):
        response = self.post({
            "action": "show_time", "time_shift": 1, "time_mode": "study",
        })

        self.assertEqual(response.status_code, 200)


class CsvTests(BaseTestCase):
    """Импорт и экспорт CSV в Кузне: файл экспорта читается импортом."""

    ORDER = ("bells", "teachers", "groups", "pairs", "schedule")

    def setUp(self):
        self.client.force_login(self.admin)
        # Название группы строится по правилу: факультет, курс, номер
        self.group.group_name = "ТТ-101"
        self.group.save()

    def export(self, kind, **extra):
        return self.client.get(
            reverse("workshop_export"), {"kind": kind, **extra}
        )

    def text(self, kind):
        return self.export(kind).content.decode("utf-8-sig")

    def lines(self, kind):
        return self.text(kind).splitlines()

    def upload(self, kind, content, dry_run=False, encoding="utf-8-sig"):
        data = content.encode(encoding) if isinstance(content, str) else content
        post = {
            "action": "import_csv",
            "kind": kind,
            "file": SimpleUploadedFile(
                "data.csv", data, content_type="text/csv"
            ),
        }

        if dry_run:
            post["dry_run"] = "1"

        return self.client.post(reverse("workshop"), post, follow=True)

    def report(self, response):
        return response.context["import_report"]

    def fill_extra_data(self):
        teacher_tag = TeacherTag.objects.create(tag_name="Очное")

        self.teacher.teacher_tag = teacher_tag
        self.teacher.save()
        self.group.group_curator = self.teacher
        self.group.save()

        BreakHours.objects.create(
            shift=self.shift,
            break_number=1,
            break_start_time=time(10, 0),
            break_end_time=time(10, 10),
        )

    def second_pair(self, name="Физика"):
        return make_pair(self.group, self.teacher, name)

    # --- экспорт -----------------------------------------------------------

    def test_export_is_excel_friendly(self):
        response = self.export("teachers")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/csv"))
        self.assertEqual(
            response["Content-Disposition"],
            'attachment; filename="raspisite_teachers.csv"',
        )
        self.assertTrue(response.content.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(self.lines("teachers")[0], "ФИО;Тег")

    def test_export_rows_of_every_kind(self):
        self.assertEqual(self.lines("teachers")[1], "Иванов И. И.;")
        self.assertEqual(
            self.lines("groups")[1], "ТТ-101;1;1;;Тестовый факультет"
        )
        self.assertEqual(
            self.lines("pairs")[1], "ТТ-101;Математика;Иванов И. И.;ТТ;1"
        )
        self.assertEqual(
            self.lines("schedule")[1],
            "ТТ-101;Понедельник;1;Математика;Иванов И. И.;каждая;",
        )
        self.assertEqual(self.lines("bells")[1], "Пара;1;1;08:30;10:00")

    def test_template_has_only_headers(self):
        response = self.export("groups", template=1)

        self.assertEqual(
            response.content.decode("utf-8-sig").splitlines(),
            ["Название;Курс;Смена;Куратор;Факультет"],
        )
        self.assertIn("_template", response["Content-Disposition"])

    def test_unknown_kind_is_404(self):
        self.assertEqual(self.export("users").status_code, 404)
        self.assertEqual(
            self.client.get(reverse("workshop_export")).status_code, 404
        )

    def test_student_cannot_export_or_import(self):
        self.client.force_login(self.user)

        self.assertEqual(self.export("teachers").status_code, 403)
        self.assertEqual(
            self.upload("teachers", "ФИО;Тег\r\nХ;\r\n").status_code, 403
        )

    def test_card_is_in_workshop(self):
        response = self.client.get(reverse("workshop"))

        self.assertContains(response, "Импорт и экспорт")
        self.assertContains(response, 'enctype="multipart/form-data"')
        self.assertContains(response, 'name="file"')
        self.assertContains(response, reverse("workshop_export"))

    # --- круг: экспорт -> импорт ------------------------------------------

    def test_export_can_be_imported_into_empty_database(self):
        self.fill_extra_data()
        files = {kind: self.text(kind) for kind in self.ORDER}

        Day.objects.all().delete()
        PairGroup.objects.all().delete()
        Pair.objects.all().delete()
        Group.objects.all().delete()
        Teacher.objects.all().delete()
        TeacherTag.objects.all().delete()
        StudyHours.objects.all().delete()
        BreakHours.objects.all().delete()

        for kind in self.ORDER:
            report = self.report(self.upload(kind, files[kind]))

            self.assertEqual(report["fatal"], "", kind)
            self.assertEqual(report["errors"], [], kind)
            self.assertTrue(report["saved"], kind)

        teacher = Teacher.objects.get(teacher_name="Иванов И. И.")
        self.assertEqual(teacher.teacher_tag.tag_name, "Очное")

        group = Group.objects.get(group_name="ТТ-101")
        self.assertEqual(group.group_course_id, 1)
        self.assertEqual(group.shift_id, 1)
        self.assertEqual(group.group_curator_id, teacher.pk)
        # Факультет берётся из кода в названии; сам факультет файлом не
        # создаётся, он заводится только в Кузне
        self.assertEqual(group.group_tag_id, self.faculty.pk)
        self.assertEqual(TeacherTag.objects.count(), 1)
        self.assertEqual(GroupTag.objects.count(), 1)

        day = Day.objects.get()
        self.assertEqual(day.pair.pair_name, "Математика")
        self.assertEqual(
            list(day.pair.groups.values_list("group_name", flat=True)),
            ["ТТ-101"],
        )
        self.assertEqual((day.weekday_id, day.pair_number), (1, 1))

        self.assertEqual(
            StudyHours.objects.get().pair_start_time, time(8, 30)
        )
        self.assertEqual(
            BreakHours.objects.get().break_end_time, time(10, 10)
        )

    def test_importing_own_export_changes_nothing(self):
        self.fill_extra_data()

        for kind in self.ORDER:
            report = self.report(self.upload(kind, self.text(kind)))

            self.assertEqual(report["errors"], [], kind)
            self.assertEqual(report["created"], 0, kind)
            self.assertEqual(report["updated"], 0, kind)
            self.assertGreaterEqual(report["unchanged"], 1, kind)

    # --- режим «только проверить» и ошибки --------------------------------

    def test_dry_run_saves_nothing(self):
        response = self.upload(
            "teachers", "ФИО;Тег\r\nНовый Н. Н.;\r\n", dry_run=True
        )
        report = self.report(response)

        self.assertTrue(report["dry_run"])
        self.assertEqual(report["created"], 1)
        self.assertFalse(report["saved"])
        self.assertContains(response, "Добавилось бы")
        self.assertFalse(
            Teacher.objects.filter(teacher_name="Новый Н. Н.").exists()
        )

    def test_one_bad_row_saves_nothing(self):
        response = self.upload(
            "teachers",
            "ФИО;Тег\r\nХороший Х. Х.;\r\nПлохой П. П.;" + "Т" * 101 + "\r\n",
        )
        report = self.report(response)

        self.assertEqual(len(report["errors"]), 1)
        self.assertTrue(report["errors"][0].startswith("Строка 3:"))
        self.assertFalse(report["saved"])
        self.assertContains(response, "Ничего не сохранено")
        self.assertFalse(
            Teacher.objects.filter(teacher_name="Хороший Х. Х.").exists()
        )

    def test_wrong_header_is_rejected(self):
        response = self.upload("teachers", "Имя;Тег\r\nХ;\r\n")
        self.assertIn("заголовок файла не подходит", self.report(response)["fatal"])

        # Файл другого набора и файл с лишним столбцом
        response = self.upload("teachers", self.text("groups"))
        self.assertIn("заголовок файла не подходит", self.report(response)["fatal"])

        response = self.upload("teachers", "ФИО;Тег;Лишний\r\nХ;;\r\n")
        self.assertIn("лишние столбцы", self.report(response)["fatal"])

    def test_garbage_file_is_rejected(self):
        response = self.upload("teachers", b"\x00\x01\x02 not a csv")

        self.assertTrue(self.report(response)["fatal"])
        self.assertEqual(Teacher.objects.count(), 1)

    def test_missing_and_empty_file(self):
        response = self.client.post(reverse("workshop"), {
            "action": "import_csv", "kind": "teachers",
        })
        self.assertEqual(self.report(response)["fatal"], "выберите файл CSV")
        self.assertContains(response, "Выберите файл CSV.")

        response = self.upload("teachers", b"")
        self.assertTrue(self.report(response)["fatal"])

        response = self.upload("teachers", "ФИО;Тег\r\n")
        self.assertEqual(
            self.report(response)["fatal"], "в файле нет строк с данными"
        )

    def test_unknown_kind_is_reported(self):
        response = self.upload("users", "ФИО;Тег\r\nХ;\r\n")

        self.assertEqual(
            self.report(response)["fatal"], "неизвестный набор данных"
        )

    def test_duplicate_rows_are_reported(self):
        response = self.upload(
            "teachers", "ФИО;Тег\r\nПовтор П. П.;\r\nПовтор П. П.;\r\n"
        )

        self.assertIn("повторяет строку 2", self.report(response)["errors"][0])
        self.assertFalse(
            Teacher.objects.filter(teacher_name="Повтор П. П.").exists()
        )

    # --- форматы файла -----------------------------------------------------

    def test_windows_1251_and_comma_are_understood(self):
        response = self.upload(
            "teachers", "ФИО,Тег\r\nСидоров С. С.,\r\n", encoding="cp1251"
        )

        self.assertEqual(self.report(response)["errors"], [])
        self.assertTrue(
            Teacher.objects.filter(teacher_name="Сидоров С. С.").exists()
        )

    def test_empty_columns_added_by_excel_are_ignored(self):
        response = self.upload(
            "teachers", "ФИО;Тег;;\r\nСидоров С. С.;;;\r\n;;;\r\n"
        )

        self.assertEqual(self.report(response)["errors"], [])
        self.assertEqual(self.report(response)["created"], 1)

    def test_columns_may_be_in_any_order(self):
        response = self.upload(
            "teachers", "Тег;ФИО\r\nОчное;Сидоров С. С.\r\n"
        )

        self.assertEqual(self.report(response)["errors"], [])
        teacher = Teacher.objects.get(teacher_name="Сидоров С. С.")
        self.assertEqual(teacher.teacher_tag.tag_name, "Очное")

    # --- содержимое наборов ------------------------------------------------

    def test_tag_is_created_from_name(self):
        self.upload("teachers", "ФИО;Тег\r\nНовый Н. Н.;Заочное\r\n")

        teacher = Teacher.objects.get(teacher_name="Новый Н. Н.")
        self.assertEqual(teacher.teacher_tag.tag_name, "Заочное")
        self.assertTrue(TeacherTag.objects.filter(tag_name="Заочное").exists())
        self.assertFalse(GroupTag.objects.filter(tag_name="Заочное").exists())

    def test_existing_tag_is_reused_by_name(self):
        tag = TeacherTag.objects.create(tag_name="Очное")

        self.upload(
            "teachers", "ФИО;Тег\r\nПервый П. П.;очное\r\n"
        )

        teacher = Teacher.objects.get(teacher_name="Первый П. П.")
        self.assertEqual(teacher.teacher_tag_id, tag.pk)
        self.assertEqual(TeacherTag.objects.count(), 1)

    def test_group_tag_of_same_name_is_a_different_tag(self):
        # Тег группы «Очное» не подходит преподавателю: таблицы раздельны
        group_tag = GroupTag.objects.create(code=tag_code("Очное"), tag_name="Очное")

        self.upload("teachers", "ФИО;Тег\r\nВторой В. В.;Очное\r\n")

        teacher = Teacher.objects.get(teacher_name="Второй В. В.")
        self.assertEqual(teacher.teacher_tag.tag_name, "Очное")
        self.assertEqual(TeacherTag.objects.count(), 1)
        self.assertEqual(GroupTag.objects.get(tag_name="Очное").pk, group_tag.pk)

    def test_export_has_only_the_tag_name(self):
        self.fill_extra_data()

        self.assertEqual(
            self.lines("teachers")[1], "Иванов И. И.;Очное"
        )

    def test_group_is_updated_by_name(self):
        response = self.upload(
            "groups", "Название;Курс;Смена;Куратор;Факультет\r\n"
            "ТТ-101;1;1;Иванов И. И.;\r\n"
        )
        report = self.report(response)

        self.assertEqual((report["created"], report["updated"]), (0, 1))

        group = Group.objects.get(group_name="ТТ-101")
        self.assertEqual(group.group_course_id, 1)
        self.assertEqual(group.group_curator_id, self.teacher.pk)

    def test_group_references_are_checked(self):
        response = self.upload(
            "groups", "Название;Курс;Смена;Куратор;Факультет\r\n"
            "ТТ-109;9;1;;\r\n"
            "ТТ-103;1;1;Неизвестный;\r\n"
            "ТТ-104;1;7;;\r\n"
        )
        errors = self.report(response)["errors"]

        self.assertEqual(len(errors), 3)
        self.assertIn("курса 9 нет", errors[0])
        self.assertIn("преподаватель «Неизвестный» не найден", errors[1])
        self.assertIn("смены 7 нет", errors[2])
        self.assertEqual(Group.objects.count(), 1)

    def test_pairs_add_missing_and_keep_existing(self):
        response = self.upload(
            "pairs", "Группа;Предмет;Преподаватель\r\n"
            "ТТ-101;Математика;Иванов И. И.\r\n"
            "ТТ-101;Физика;Иванов И. И.\r\n"
        )
        report = self.report(response)

        self.assertEqual((report["created"], report["unchanged"]), (1, 1))
        self.assertEqual(Pair.objects.filter(groups=self.group).count(), 2)

    def test_shared_pair_is_one_pair_with_two_groups(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="ТТ-102", group_course=self.course, shift=self.shift
        )

        self.upload(
            "pairs", "Группа;Предмет;Преподаватель\r\n"
            "ТТ-101;Математика;Иванов И. И.\r\n"
            "ТТ-102;Математика;Иванов И. И.\r\n"
        )

        self.assertEqual(Pair.objects.filter(pair_name="Математика").count(), 1)
        self.assertEqual(self.pair.groups.count(), 2)
        self.assertTrue(PairGroup.objects.filter(pair=self.pair, group=other).exists())

    def test_pair_without_group_is_exported_and_imported(self):
        Pair.objects.create(faculty=self.faculty, course=self.course, teacher=self.teacher, pair_name="Свободная")

        self.assertIn(";Свободная;Иванов И. И.;ТТ;1", self.text("pairs"))

        Pair.objects.filter(pair_name="Свободная").delete()
        report = self.report(self.upload(
            "pairs", "Группа;Предмет;Преподаватель;Факультет;Курс\r\n"
            ";Свободная;Иванов И. И.;ТТ;1\r\n"
        ))

        self.assertEqual(report["errors"], [])
        self.assertEqual(report["created"], 1)
        self.assertEqual(Pair.objects.get(pair_name="Свободная").groups.count(), 0)

    def test_export_has_row_per_group_of_shared_pair(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="ТТ-102", group_course=self.course, shift=self.shift
        )
        PairGroup.objects.create(pair=self.pair, group=other)

        lines = self.lines("pairs")

        self.assertIn("ТТ-101;Математика;Иванов И. И.;ТТ;1", lines)
        self.assertIn("ТТ-102;Математика;Иванов И. И.;ТТ;1", lines)

    def test_pairs_need_existing_group_and_teacher(self):
        response = self.upload(
            "pairs", "Группа;Предмет;Преподаватель\r\n"
            "Нет;Физика;Иванов И. И.\r\n"
            "ТТ-101;Физика;Нет Н. Н.\r\n"
        )

        self.assertEqual(len(self.report(response)["errors"]), 2)

    def test_schedule_fills_empty_cells(self):
        self.second_pair()

        response = self.upload(
            "schedule", "Группа;День недели;Номер пары;Предмет;Преподаватель\r\n"
            "ТТ-101;Вторник;2;Физика;Иванов И. И.\r\n"
            "ТТ-101;3;1;Физика;Иванов И. И.\r\n"
        )

        self.assertEqual(self.report(response)["errors"], [])
        self.assertEqual(self.report(response)["created"], 2)
        self.assertEqual(
            Day.objects.get(weekday_id=2, pair_number=2).pair.pair_name,
            "Физика",
        )
        self.assertTrue(Day.objects.filter(weekday_id=3, pair_number=1).exists())

    def test_schedule_replaces_pair_in_a_cell(self):
        physics = self.second_pair()

        response = self.upload(
            "schedule", "Группа;День недели;Номер пары;Предмет;Преподаватель\r\n"
            "ТТ-101;Понедельник;1;Физика;Иванов И. И.\r\n"
        )

        self.assertEqual(self.report(response)["updated"], 1)
        self.assertEqual(Day.objects.get(group=self.group).pair_id, physics.pk)

    def test_schedule_unknown_pair_and_sunday(self):
        response = self.upload(
            "schedule", "Группа;День недели;Номер пары;Предмет;Преподаватель\r\n"
            "ТТ-101;Вторник;1;Химия;Иванов И. И.\r\n"
            "ТТ-101;Воскресенье;1;Математика;Иванов И. И.\r\n"
            "ТТ-101;Вторник;9;Математика;Иванов И. И.\r\n"
        )
        errors = self.report(response)["errors"]

        self.assertEqual(len(errors), 3)
        self.assertIn("не привязана пара «Химия»", errors[0])
        self.assertIn("не учебный день", errors[1])
        self.assertIn("от 1 до 4", errors[2])

    def test_schedule_teacher_in_two_groups_is_only_a_warning(self):
        other_group = Group.objects.create(
            group_tag=self.faculty,
            group_name="ТТ-102", group_course=self.course, shift=self.shift
        )
        make_pair(other_group, self.teacher, "Физика")

        # Понедельник, пара 1: у Иванова уже стоит Математика у ТТ-101
        response = self.upload(
            "schedule", "Группа;День недели;Номер пары;Предмет;Преподаватель\r\n"
            "ТТ-102;Понедельник;1;Физика;Иванов И. И.\r\n"
        )
        report = self.report(response)

        self.assertEqual(report["errors"], [])
        self.assertTrue(report["saved"])
        self.assertIn("стоит сразу у нескольких групп", report["warnings"][0])
        self.assertContains(response, "Предупреждения")
        self.assertTrue(Day.objects.filter(group=other_group).exists())

    def test_schedule_takes_only_pairs_attached_to_the_group(self):
        other_group = Group.objects.create(
            group_tag=self.faculty,
            group_name="ТТ-102", group_course=self.course, shift=self.shift
        )
        make_pair(other_group, self.teacher, "Физика")

        response = self.upload(
            "schedule", "Группа;День недели;Номер пары;Предмет;Преподаватель\r\n"
            "ТТ-101;Вторник;1;Физика;Иванов И. И.\r\n"
        )

        self.assertIn("не привязана пара «Физика»", self.report(response)["errors"][0])

    def test_bells_update_and_create(self):
        response = self.upload(
            "bells", "Вид;Смена;Номер;Начало;Конец\r\n"
            "Пара;1;1;08:00;09:30\r\n"
            "Пара;1;2;9:40;11:10\r\n"
            "Перемена;1;1;09:30;09:40\r\n"
        )
        report = self.report(response)

        self.assertEqual((report["created"], report["updated"]), (2, 1))
        self.assertEqual(
            StudyHours.objects.get(shift_id=1, pair_number=1).pair_start_time,
            time(8, 0),
        )
        self.assertEqual(
            StudyHours.objects.get(shift_id=1, pair_number=2).pair_start_time,
            time(9, 40),
        )

    def test_bells_bad_values(self):
        response = self.upload(
            "bells", "Вид;Смена;Номер;Начало;Конец\r\n"
            "Пара;1;1;10:00;09:00\r\n"
            "Обед;1;1;12:00;13:00\r\n"
            "Перемена;1;4;10:00;10:10\r\n"
            "Пара;1;2;25:00;26:00\r\n"
        )
        errors = self.report(response)["errors"]

        self.assertEqual(len(errors), 4)
        self.assertIn("начало должно быть раньше конца", errors[0])
        self.assertEqual(
            StudyHours.objects.get().pair_start_time, time(8, 30)
        )

    def test_import_remembers_chosen_kind(self):
        response = self.upload(
            "groups", "Название;Курс;Смена;Куратор;Тег\r\n"
            "ТТ-101;1;1;;\r\n"
        )

        self.assertEqual(response.context["import_kind"], "groups")


class CsrfFailureTests(TestCase):
    """Устаревшая форма: понятная страница и свои имена cookie."""

    EMAIL = "csrfcheck77@gmail.com"

    def setUp(self):
        cache.clear()
        get_user_model().objects.create_user(self.EMAIL, password=PASSWORD)
        # Клиент, который проверяет CSRF-токен так же, как браузер.
        self.client = Client(enforce_csrf_checks=True)

    def tearDown(self):
        cache.clear()

    def post_without_token(self, **extra):
        return self.client.post(
            reverse("login"),
            {"username": self.EMAIL, "password": PASSWORD},
            **extra,
        )

    def test_cookie_names_are_own(self):
        self.assertEqual(settings.CSRF_COOKIE_NAME, "raspisite_csrftoken")
        self.assertEqual(settings.SESSION_COOKIE_NAME, "raspisite_sessionid")

        self.client.get(reverse("login"))

        self.assertIn("raspisite_csrftoken", self.client.cookies)
        self.assertNotIn("csrftoken", self.client.cookies)

    def test_failure_shows_friendly_page(self):
        response = self.post_without_token()

        self.assertEqual(response.status_code, 403)
        self.assertTemplateUsed(response, "csrf_failed.html")
        self.assertContains(response, "Форма устарела", status_code=403)
        self.assertNotContains(
            response, "CSRF token", status_code=403
        )

    def test_failure_does_not_log_in(self):
        self.post_without_token()

        self.assertNotIn("_auth_user_id", self.client.session)

    def test_back_link_goes_to_same_site_page(self):
        response = self.post_without_token(
            HTTP_REFERER="http://testserver/login/"
        )

        self.assertEqual(
            response.context["back_url"], "http://testserver/login/"
        )

    def test_back_link_ignores_foreign_site(self):
        response = self.post_without_token(
            HTTP_REFERER="http://evil.example/steal/"
        )

        self.assertEqual(response.context["back_url"], reverse("home"))

    def test_back_link_without_referer_goes_home(self):
        response = self.post_without_token()

        self.assertEqual(response.context["back_url"], reverse("home"))

    def test_valid_token_still_works(self):
        self.client.get(reverse("login"))
        token = self.client.cookies[settings.CSRF_COOKIE_NAME].value

        response = self.client.post(
            reverse("login"),
            {
                "username": self.EMAIL,
                "password": PASSWORD,
                "csrfmiddlewaretoken": token,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn("_auth_user_id", self.client.session)


class ScheduleOverviewTests(BaseTestCase):
    """Общее расписание: группы по строкам, дни по столбцам."""

    def add_group(self, name, shift=None, subject=None, weekday=1, number=1):
        group = Group.objects.create(
            group_tag=self.faculty,
            group_name=name,
            group_course=self.course,
            shift=shift or self.shift,
        )

        if subject:
            pair = make_pair(group, self.teacher, subject
            )
            Day.objects.create(
                group=group,
                pair=pair,
                pair_number=number,
                weekday=Weekday.objects.get(pk=weekday),
            )

        return group

    def open(self, **params):
        self.client.force_login(self.admin)

        return self.client.get(reverse("overview"), params)

    def test_staff_only(self):
        url = reverse("overview")

        self.assertRedirects(
            self.client.get(url), f"{reverse('login')}?next={url}"
        )

        self.client.force_login(self.user)
        self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_login(self.admin)
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "overview.html")

    def test_card_is_in_workshop_under_tags(self):
        self.client.force_login(self.admin)

        html = self.client.get(reverse("workshop")).content.decode()

        self.assertLess(
            html.index("<h2>Теги преподавателей</h2>"),
            html.index("<h2>Общее расписание</h2>"),
        )
        self.assertIn(f'href="{reverse("overview")}"', html)

    def test_columns_are_six_days(self):
        response = self.open()

        self.assertEqual(
            [column["name"] for column in response.context["columns"]],
            ["Понедельник", "Вторник", "Среда",
             "Четверг", "Пятница", "Суббота"],
        )

        for row in response.context["rows"]:
            self.assertEqual(len(row["cells"]), 6)

    def test_pairs_are_in_the_right_cell(self):
        self.add_group("Б-02", subject="Физика", weekday=3, number=2)

        rows = {
            row["group"].group_name: row
            for row in self.open().context["rows"]
        }

        monday = rows["А-01"]["cells"][0]["lessons"]
        self.assertEqual(
            [(item["number"], item["name"]) for item in monday],
            [(1, "Математика")],
        )

        wednesday = rows["Б-02"]["cells"][2]["lessons"]
        self.assertEqual(
            [(item["number"], item["name"]) for item in wednesday],
            [(2, "Физика")],
        )
        self.assertEqual(rows["Б-02"]["cells"][0]["lessons"], [])

    def test_pairs_are_sorted_by_number(self):
        group = self.add_group("Б-02", subject="Физика", number=3)
        pair = make_pair(group, self.teacher, "Химия"
        )
        Day.objects.create(
            group=group, pair=pair, pair_number=1,
            weekday=Weekday.objects.get(pk=1),
        )

        rows = {
            row["group"].group_name: row
            for row in self.open().context["rows"]
        }

        self.assertEqual(
            [item["number"] for item in rows["Б-02"]["cells"][0]["lessons"]],
            [1, 3],
        )

    def test_checkerboard(self):
        self.add_group("Б-02")
        self.add_group("В-03")

        rows = self.open().context["rows"]
        tones = [[cell["tone"] for cell in row["cells"]] for row in rows]

        self.assertEqual(len(tones), 3)

        for row_index, row in enumerate(tones):
            for column_index, tone in enumerate(row):
                self.assertEqual(tone, (row_index + column_index) % 2)

                # Соседи по строке и по столбцу всегда другого тона
                if column_index:
                    self.assertNotEqual(tone, row[column_index - 1])

                if row_index:
                    self.assertNotEqual(tone, tones[row_index - 1][column_index])

    def test_cells_lead_to_group_editor(self):
        html = self.open().content.decode()

        edit_url = reverse("group_edit", args=[self.group.group_id])

        self.assertEqual(html.count(f'href="{edit_url}"'), 6)
        self.assertContains(
            self.open(),
            reverse("group_schedule", args=[self.group.group_id]),
        )

    def test_empty_cell_is_marked(self):
        self.add_group("Б-02")

        self.assertContains(self.open(), 'class="overview-empty"')

    def test_shift_filter(self):
        shift2 = Shift.objects.create(shift_id=2)
        self.add_group("Б-02", shift=shift2)

        def names(**params):
            return [
                row["group"].group_name
                for row in self.open(**params).context["rows"]
            ]

        self.assertEqual(names(), ["А-01", "Б-02"])
        self.assertEqual(names(shift="2"), ["Б-02"])
        self.assertEqual(names(shift="1"), ["А-01"])

        # Неверное значение смены не ломает страницу
        self.assertEqual(names(shift="abc"), ["А-01", "Б-02"])
        self.assertEqual(names(shift="99"), ["А-01", "Б-02"])

    def test_no_groups_message(self):
        Group.objects.all().delete()

        response = self.open()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Групп пока нет")

    def test_query_count_does_not_grow_with_groups(self):
        self.client.force_login(self.admin)

        with CaptureQueriesContext(connection) as few:
            self.client.get(reverse("overview"))

        for index in range(5):
            self.add_group(f"Г-{index}", subject=f"Предмет {index}")

        with CaptureQueriesContext(connection) as many:
            self.client.get(reverse("overview"))

        self.assertEqual(len(many), len(few))

    def test_one_off_changes_are_not_shown(self):
        ScheduleChange.objects.create(
            calendar=Calendar.objects.create(date=MONDAY, weekday=1),
            group=self.group,
            pair=self.pair,
            old_pair_number=1,
            change_type="CANCEL",
        )

        monday = self.open().context["rows"][0]["cells"][0]["lessons"]

        self.assertEqual([item["name"] for item in monday], ["Математика"])


STATIC_DIR = Path(__file__).resolve().parent / "static"


def header_of(response):
    """Блок заголовка страницы (между <header ...page-head> и </header>)."""
    html = response.content.decode()
    match = re.search(
        r'<header class="daily-header page-head">.*?</header>', html, re.S
    )

    assert match, "на странице нет блока заголовка"

    return match.group(0)


class PageHeaderTests(BaseTestCase):
    """Единый блок заголовка: слева название, справа действия."""

    def open(self, name, args=None, params=None, admin=True):
        self.client.force_login(self.admin if admin else self.user)

        with fake_today(MONDAY):
            return self.client.get(reverse(name, args=args), params or {})

    def test_every_page_has_header_block_with_title(self):
        group = [self.group.pk]
        pages = [
            ("calendar", None, "КАЛЕНДАРЬ"),
            ("groups", None, "ГРУППЫ НА СЕГОДНЯ"),
            ("teachers", None, "ПРЕПОДАВАТЕЛИ"),
            ("users", None, "ПОЛЬЗОВАТЕЛИ"),
            ("workshop", None, "КУЗНЯ"),
            ("overview", None, "ОБЩЕЕ РАСПИСАНИЕ"),
            ("group_edit", group, "РЕДАКТОР РАСПИСАНИЯ"),
        ]

        for name, args, title in pages:
            with self.subTest(page=name):
                response = self.open(name, args)

                if name == "teachers":
                    # преподаватель выбран сам (первый или свой): в заголовке
                    # его имя ссылкой, но заголовок ровно один
                    self.assertContains(response, "<h1>", count=1)
                else:
                    self.assertContains(response, f"<h1>{title}</h1>", count=1)
                    self.assertIn(f"<h1>{title}</h1>", header_of(response))

                self.assertNotContains(response, "schedule-header")

    def test_title_is_in_the_left_part_and_actions_on_the_right(self):
        group = [self.group.pk]

        for name, args in (
            ("calendar", None),
            ("groups", None),
            ("teachers", None),
            ("overview", None),
            ("group_schedule", group),
            ("group_edit", group),
        ):
            with self.subTest(page=name):
                head = header_of(self.open(name, args))

                self.assertLess(
                    head.index('class="page-head-title"'),
                    head.index('class="page-head-actions"'),
                )
                self.assertLess(
                    head.index("<h1>"), head.index('class="page-head-actions"')
                )

    def test_group_schedule_has_name_as_big_heading_with_caption_above(self):
        response = self.open("group_schedule", [self.group.pk])
        head = header_of(response)
        card = reverse("group_card", args=[self.group.pk])

        self.assertContains(response, "<h1>", count=1)
        self.assertLess(
            head.index("Расписание группы"), head.index("<h1>")
        )
        self.assertRegex(
            head,
            r'<h1><a class="page-head-link"\s+href="%s"[^>]*>%s</a></h1>'
            % (re.escape(card), re.escape(self.group.group_name)),
        )
        self.assertNotIn("РАСПИСАНИЕ", head)

    def test_teacher_schedule_has_name_as_big_heading_with_caption_above(self):
        response = self.open("teachers", params={"teacher": self.teacher.pk})
        head = header_of(response)
        card = reverse("teacher_card", args=[self.teacher.pk])

        self.assertLess(
            head.index("Расписание преподавателя"), head.index("<h1>")
        )
        self.assertRegex(
            head,
            r'<h1><a class="page-head-link"\s+href="%s"[^>]*>%s</a></h1>'
            % (re.escape(card), re.escape(self.teacher.teacher_name)),
        )
        self.assertNotIn("ПРЕПОДАВАТЕЛИ", head)

    def test_teachers_page_without_choice_keeps_static_title(self):
        # без единого преподавателя выбирать некого — остаётся общий заголовок
        Pair.objects.all().delete()
        Teacher.objects.all().delete()
        head = header_of(self.open("teachers"))

        self.assertIn("<h1>ПРЕПОДАВАТЕЛИ</h1>", head)
        self.assertNotIn("page-head-link", head)

    def test_no_profile_buttons_in_actions(self):
        for name, args, params in (
            ("group_schedule", [self.group.pk], None),
            ("teachers", None, {"teacher": self.teacher.pk}),
        ):
            head = header_of(self.open(name, args, params))
            actions = head[head.index("page-head-actions"):]

            self.assertNotIn("Профиль", actions)
            self.assertNotIn("/profile/", actions)

    def test_group_page_buttons_are_in_actions_for_admin_only(self):
        args = [self.group.pk]

        admin_head = header_of(self.open("group_schedule", args))
        student_head = header_of(
            self.open("group_schedule", args, admin=False)
        )

        actions = admin_head[admin_head.index("page-head-actions"):]

        self.assertIn("Правки на даты", actions)
        self.assertIn("Редактировать", actions)
        self.assertNotIn("Правки на даты", student_head)
        self.assertNotIn("Редактировать", student_head)

    def test_workshop_header_keeps_daily_header_class(self):
        """Правило «Не трогать» в CSS привязано к .daily-header в Кузне."""
        response = self.open("workshop")

        self.assertContains(response, 'id="workshop-page"')
        self.assertContains(response, 'class="daily-header page-head"')

        css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

        # правила «Не трогать» в CSS больше нет: заголовок Кузни оформляется
        # общим классом .daily-header, отдельных правил на #workshop-page нет
        self.assertIn(".daily-header", css)


class TeacherSearchTests(BaseTestCase):
    """Поиск преподавателя на странице «Преподаватели»."""

    def open(self, **params):
        self.client.force_login(self.user)

        with fake_today(MONDAY):
            return self.client.get(reverse("teachers"), params)

    def open_logged_in(self, **params):
        with fake_today(MONDAY):
            return self.client.get(reverse("teachers"), params)

    def test_script_is_connected(self):
        self.assertContains(self.open(), "filter.js")

    def test_search_field_replaces_the_teacher_selector(self):
        response = self.open()

        self.assertContains(response, "data-filter-input")
        self.assertNotContains(response, '<select id="teacher"')

    def test_every_teacher_is_a_link_including_old_records(self):
        old = Teacher.objects.create(teacher_name="Старый Преподаватель")
        html = self.open().content.decode()

        for teacher in (self.teacher, old):
            self.assertIn(f'href="?teacher={teacher.pk}"', html)

        self.assertIn('data-filter-text="Старый Преподаватель"', html)

    def test_links_keep_date_and_shift(self):
        html = self.open(
            date="2026-10-19", shift=self.shift.pk
        ).content.decode()

        self.assertIn(
            f'href="?teacher={self.teacher.pk}&amp;date=2026-10-19'
            f'&amp;shift={self.shift.pk}"',
            html,
        )

    def test_only_selected_teacher_is_marked(self):
        Teacher.objects.create(teacher_name="Другой Преподаватель")
        response = self.open(teacher=self.teacher.pk)

        self.assertContains(
            response, 'class="teacher-result is-selected"', count=1
        )

    def test_empty_message_is_hidden_while_there_are_teachers(self):
        html = self.open().content.decode()
        match = re.search(r'<li class="teacher-empty"[^>]*>', html)

        self.assertIsNotNone(match)
        self.assertIn("hidden", match.group(0))

    def test_query_count_does_not_grow_with_teachers(self):
        # Вход и первый запрос в подсчёт не входят: считаются два одинаковых
        # запроса страницы подряд
        self.open()

        with CaptureQueriesContext(connection) as few:
            self.open_logged_in()

        tag = TeacherTag.objects.create(tag_name="Высшая")

        for index in range(5):
            Teacher.objects.create(
                teacher_name=f"Преподаватель {index}", teacher_tag=tag
            )

        with CaptureQueriesContext(connection) as many:
            self.open_logged_in()

        self.assertEqual(len(many), len(few))


class FilterScriptTests(TestCase):
    """Файл static/filter.js и его согласованность с серверным кодом."""

    def script(self):
        return (STATIC_DIR / "filter.js").read_text(encoding="utf-8")

    def test_script_has_the_hooks_used_by_templates(self):
        script = self.script()

        for hook in (
            "data-filter",
            "data-filter-input",
            "data-filter-item",
            "data-filter-text",
            "data-filter-empty",
            "data-tag-preview",
            "data-tag-preview-chip",
        ):
            with self.subTest(hook=hook):
                self.assertIn(hook, script)

    def test_text_color_rule_matches_python(self):
        """Предпросмотр считает цвет текста так же, как tags.text_color."""
        script = self.script()

        self.assertIn("299 * red + 587 * green + 114 * blue", script)
        self.assertIn("> 140", script)
        self.assertIn('"#111827"', script)
        self.assertIn('"#ffffff"', script)
        self.assertEqual(text_color("#ffffff"), "#111827")
        self.assertEqual(text_color("#000000"), "#ffffff")


class TagPreviewTests(BaseTestCase):
    """Предпросмотр метки тега в форме Кузни."""

    MARK = 'data-tag-preview hidden'

    def open(self, **params):
        self.client.force_login(self.admin)

        return self.client.get(reverse("workshop"), params)

    def test_add_form_has_preview_after_the_color_field(self):
        html = self.open().content.decode()

        # Две формы добавления тегов — два предпросмотра
        self.assertEqual(html.count(self.MARK), 2)
        self.assertLess(
            html.index('name="group_tag-tag_color"'), html.index(self.MARK)
        )

    def test_edit_form_has_preview(self):
        tag = TeacherTag.objects.create(tag_name="Высшая")

        html = self.open(edit="teacher_tag", item=tag.pk).content.decode()

        # Своя форма изменения и форма добавления тега групп
        self.assertEqual(html.count(self.MARK), 2)
        self.assertIn('name="teacher_tag-tag_color"', html)

    def test_no_preview_before_a_tag_is_chosen_for_editing(self):
        html = self.open(edit="teacher_tag").content.decode()

        # Остаётся только форма добавления тега групп
        self.assertEqual(html.count(self.MARK), 1)

    def test_other_cards_have_no_preview(self):
        html = self.open(edit="group").content.decode()

        # Только формы добавления тегов
        self.assertEqual(html.count(self.MARK), 2)


class TeacherShiftButtonsTests(BaseTestCase):
    """Кнопки «Все смены / 1 смена / 2 смена» на странице преподавателей."""

    def setUp(self):
        Shift.objects.create(shift_id=2)

    def open(self, **params):
        self.client.force_login(self.user)

        with fake_today(MONDAY):
            return self.client.get(reverse("teachers"), params)

    def selected(self, response):
        return [link["selected"] for link in response.context["shift_links"]]

    def test_all_shifts_and_each_shift_get_a_button(self):
        response = self.open()
        links = response.context["shift_links"]

        self.assertEqual(
            [link["label"] for link in links],
            ["Все смены", "1 смена", "2 смена"],
        )
        self.assertEqual(self.selected(response), [True, False, False])
        self.assertNotContains(response, '<select id="shift"')

    def test_selected_shift_is_marked(self):
        response = self.open(shift=2)

        self.assertEqual(self.selected(response), [False, False, True])
        self.assertContains(
            response, 'class="shift-button is-selected"', count=1
        )

    def test_unknown_shift_means_all_shifts(self):
        self.assertEqual(self.selected(self.open(shift=99)), [True, False, False])
        self.assertEqual(self.selected(self.open(shift="abc")), [True, False, False])

    def test_links_keep_teacher_and_date(self):
        response = self.open(
            teacher=self.teacher.pk, date="2026-10-19", shift=2
        )
        base = f"{reverse('teachers')}?teacher={self.teacher.pk}&date=2026-10-19"
        urls = [link["url"] for link in response.context["shift_links"]]

        self.assertEqual(urls, [base, f"{base}&shift=1", f"{base}&shift=2"])

    def test_date_is_not_added_when_it_was_not_requested(self):
        urls = [
            link["url"] for link in self.open().context["shift_links"]
        ]
        base = f"{reverse('teachers')}?teacher={self.teacher.pk}"

        self.assertEqual(urls, [base, f"{base}&shift=1", f"{base}&shift=2"])

    def test_shift_does_not_change_the_teacher_list(self):
        Teacher.objects.create(teacher_name="Другой Преподаватель")

        every = self.open().context["teachers"]
        second = self.open(shift=2).context["teachers"]

        self.assertEqual(len(every), 2)
        self.assertEqual(
            [teacher.pk for teacher in second],
            [teacher.pk for teacher in every],
        )

    def test_shift_limits_only_the_shown_pairs(self):
        def monday_lessons(response):
            day = response.context["schedule_days"][0]

            return day["pairs"][0]["lessons"]

        self.assertEqual(len(monday_lessons(self.open())), 1)
        self.assertEqual(len(monday_lessons(self.open(shift=1))), 1)
        self.assertEqual(len(monday_lessons(self.open(shift=2))), 0)

    def test_teacher_links_keep_the_chosen_shift(self):
        html = self.open(shift=2).content.decode()

        self.assertIn(
            f'href="?teacher={self.teacher.pk}&amp;shift=2"', html
        )


class EmptyCellTests(BaseTestCase):
    """Пустые клетки таблиц — пустые, а не с тире; подписи в списках остались."""

    LONELY_DASH = re.compile(r">\s*—\s*<")

    def page(self, name, args=None, params=None):
        self.client.force_login(self.admin)

        with fake_today(MONDAY):
            return self.client.get(reverse(name, args=args), params or {})

    def test_no_lonely_dashes_in_tables(self):
        group = [self.group.pk]

        for name, args in (
            ("groups", None),
            ("group_schedule", group),
            ("teachers", None),
            ("group_edit", group),
            ("overview", None),
            ("users", None),
        ):
            with self.subTest(page=name):
                html = self.page(name, args).content.decode()

                self.assertIsNone(self.LONELY_DASH.search(html))

    def test_empty_slots_are_non_breaking_spaces(self):
        for name, args in (
            ("groups", None),
            ("group_schedule", [self.group.pk]),
            ("teachers", None),
        ):
            with self.subTest(page=name):
                self.assertContains(self.page(name, args), "&nbsp;")

    def test_user_without_name_has_blank_name_cell(self):
        html = self.page("users").content.decode()

        self.assertIn('<span class="users-hint">&nbsp;</span>', html)

    def test_dropdown_placeholders_keep_their_dashes(self):
        self.assertContains(
            self.page("group_edit", [self.group.pk]), "— нет пары —"
        )
        self.assertContains(self.page("users"), "— не назначена —")
        self.assertContains(self.page("workshop"), "— Выберите —")


class MenuPanelTests(BaseTestCase):
    """Меню «⋮»: разделы, «Моё расписание», подпись раздела, «Назад»."""

    def setUp(self):
        User = get_user_model()
        self.teacher_user = User.objects.create_user(
            "teacher1", password=PASSWORD
        )
        set_role(self.teacher_user, ROLE_TEACHER, self.teacher)

    def page(self, name, *args, who=None, **params):
        self.client.force_login(who or self.user)

        with fake_today(MONDAY):
            return self.client.get(reverse(name, args=args), params)

    def panel(self, response):
        html = response.content.decode()
        start = html.index('<nav class="main-nav"')

        return html[start:html.index("</nav>", start)]

    def test_home_button_is_first_and_before_all_sections(self):
        panel = self.panel(self.page("groups"))

        self.assertIn("Моё расписание", panel)
        self.assertLess(panel.index("nav-home"), panel.index("nav-section"))

    def test_sections_in_order_for_admin(self):
        panel = self.panel(self.page("groups", who=self.admin))
        positions = [
            panel.index(f">{name}</p>")
            for name in ("Расписание", "Дневник", "Общее", "Управление")
        ]

        self.assertEqual(positions, sorted(positions))

    def test_student_menu_has_no_admin_part_and_no_journals(self):
        panel = self.panel(self.page("groups"))

        self.assertNotIn("Управление", panel)
        self.assertNotIn("Пользователи", panel)
        self.assertNotIn("Кузня", panel)
        # преподавательского журнала у студента нет (свой журнал — есть)
        self.assertNotIn(reverse("diary_journal"), panel)
        self.assertIn("Мой дневник", panel)

    def test_teacher_sees_journals_and_diary_groups(self):
        panel = self.panel(self.page("groups", who=self.teacher_user))

        self.assertIn("Журнал", panel)
        self.assertNotIn("Общий журнал", panel)
        self.assertNotIn("Мой дневник", panel)
        self.assertNotIn("Управление", panel)

    def test_diary_items_lead_to_the_diary_app(self):
        panel = self.panel(self.page("groups", who=self.admin))

        for name in ("diary_home", "diary_journal"):
            with self.subTest(item=name):
                self.assertIn(f'href="{reverse(name)}"', panel)
                self.assertTrue(reverse(name).startswith("/diary/"))

    def test_schedule_item_is_renamed(self):
        panel = self.panel(self.page("groups"))

        self.assertIn("Группы на сегодня", panel)
        self.assertNotRegex(panel, r">\s*Расписание\s*</a>")
        self.assertNotRegex(panel, r">\s*Группы\s*</a>")

    def test_teachers_and_calendar_are_in_the_common_section(self):
        panel = self.panel(self.page("groups", who=self.admin))
        common = panel.index(">Общее</p>")
        admin = panel.index(">Управление</p>")

        for link in (reverse("teachers"), reverse("calendar")):
            with self.subTest(link=link):
                position = panel.index(f'href="{link}"')

                self.assertLess(common, position)
                self.assertLess(position, admin)

    def test_student_profile_is_in_the_common_section(self):
        panel = self.panel(self.page("groups"))
        link = reverse("student_card", args=[self.user.pk])

        self.assertLess(
            panel.index(">Общее</p>"), panel.index(f'href="{link}"')
        )

    def test_zone_label_in_the_header(self):
        group = self.group.pk
        cases = (
            (("groups",), "schedule", "Расписание"),
            (("group_schedule", group), "schedule", "Расписание"),
            (("diary_home",), "diary", "Дневник"),
            (("diary_group", group), "diary", "Дневник"),
            (("calendar",), "common", "Общее"),
            (("teachers",), "common", "Общее"),
            (("teacher_card", self.teacher.pk), "common", "Общее"),
            (("group_card", group), "common", "Общее"),
            (("users",), "admin", "Управление"),
            (("workshop",), "admin", "Управление"),
        )

        for (name, *args), zone, label in cases:
            with self.subTest(page=name):
                response = self.page(name, *args, who=self.admin)
                html = response.content.decode()
                header = html[html.index("<header"):html.index("</header>")]

                self.assertEqual(response.context["nav_zone"], zone)
                self.assertIn(f'class="zone-chip zone-{zone}"', header)
                self.assertIn(f">{label}</span>", header)

    def test_no_zone_label_on_the_main_page_and_for_guests(self):
        self.client.force_login(self.admin)

        with fake_today(MONDAY):
            home = self.client.get("/")

        self.assertIsNone(home.context["nav_zone"])
        self.assertNotContains(home, "zone-chip zone-")

        self.client.logout()
        login = self.client.get(reverse("login"))

        self.assertNotContains(login, "zone-chip zone-")
        self.assertNotContains(login, 'class="main-nav"')
        self.assertContains(login, "guest-nav")
        self.assertNotContains(login, "data-nav-toggle")

    def test_current_item_is_marked(self):
        panel = self.panel(self.page("groups"))

        self.assertRegex(
            panel, r'class="nav-link is-current">\s*Группы на сегодня'
        )
        self.assertNotRegex(
            panel, r'class="nav-link is-current">\s*Календарь'
        )

    def test_home_url_by_role(self):
        set_group(self.user, self.group)
        self.third = Group.objects.create(
            group_tag=self.faculty,
            group_name="В-03", group_course=self.course, shift=self.shift
        )
        self.third.group_curator = self.teacher
        self.third.save()

        cases = (
            (self.user, reverse("group_schedule", args=[self.group.pk])),
            (self.teacher_user, reverse("group_schedule", args=[self.third.pk])),
            (self.admin, reverse("groups")),
        )

        for who, expected in cases:
            with self.subTest(user=who.username):
                response = self.page("calendar", who=who)

                self.assertEqual(response.context["my_home_url"], expected)
                self.assertContains(response, f'href="{expected}" class="nav-home"')

    def test_panel_has_close_button_and_scrim(self):
        html = self.page("groups").content.decode()

        for marker in ("data-nav-close", "data-nav-scrim", 'id="main-nav"'):
            with self.subTest(marker=marker):
                self.assertIn(marker, html)

        self.assertLess(
            html.index("data-nav-toggle"), html.index('id="main-nav"')
        )

    def test_script_closes_the_panel(self):
        script = (STATIC_DIR / "nav.js").read_text(encoding="utf-8")

        for marker in (
            "data-nav-close", "data-nav-scrim", "nav-open", "Escape",
            "aria-expanded",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, script)

    def test_groups_title_follows_the_selected_day(self):
        today = self.page("groups", who=self.admin)
        other = self.page("groups", who=self.admin, date="2026-10-20")

        self.assertContains(today, "<h1>ГРУППЫ НА СЕГОДНЯ</h1>")
        self.assertContains(other, "<h1>ГРУППЫ НА ДЕНЬ</h1>")

    def test_main_page_schedule_choice_uses_the_home_button(self):
        set_group(self.user, self.group)
        self.client.force_login(self.user)

        html = self.client.get(reverse("home")).content.decode()

        self.assertIn(
            f'<a class="hero-choice-link" href="{reverse("group_schedule", args=[self.group.pk])}">',
            html,
        )

    def test_journals_go_back_to_the_diary(self):
        for name in ("diary_journal",):
            with self.subTest(page=name):
                response = self.page(name, who=self.admin)

                self.assertEqual(
                    response.context["nav_back_url"], reverse("diary_home")
                )


class ModeSwitchTests(BaseTestCase):
    """Переключатель «Расписание | Дневник» и запоминание режима студента."""

    WEEK = "2026-10-20"

    def setUp(self):
        User = get_user_model()
        self.teacher_account = User.objects.get(
            username="teacherivanov@gmail.com"
        )
        self.other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )

    def schedule(self, who, group=None, **params):
        self.client.force_login(who)
        params.setdefault("date", self.WEEK)

        return self.client.get(
            reverse("group_schedule", args=[(group or self.group).pk]), params
        )

    def diary(self, who, **params):
        self.client.force_login(who)
        params.setdefault("date", self.WEEK)

        return self.client.get(reverse("diary_home"), params)

    def diary_group_url(self, group=None):
        return reverse("diary_group", args=[(group or self.group).pk])

    ACTIVE_SCHEDULE = (
        '<span class="mode-switch-item is-active" aria-current="page">'
        "Расписание</span>"
    )
    ACTIVE_DIARY = (
        '<span class="mode-switch-item is-active" aria-current="page">'
        "Дневник</span>"
    )

    def test_admin_switch_keeps_group_and_week(self):
        response = self.schedule(self.admin)

        self.assertContains(response, self.ACTIVE_SCHEDULE)
        self.assertContains(
            response,
            f'<a class="mode-switch-item" '
            f'href="{self.diary_group_url()}?date={self.WEEK}">Дневник</a>',
        )

    def test_student_switch_leads_to_own_diary(self):
        set_group(self.user, self.group)

        response = self.schedule(self.user)

        self.assertContains(
            response,
            f'<a class="mode-switch-item" '
            f'href="{reverse("diary_home")}?date={self.WEEK}">Дневник</a>',
        )

    def test_student_has_no_switch_on_another_group(self):
        set_group(self.user, self.group)

        response = self.schedule(self.user, self.other)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "mode-switch")

    def test_teacher_of_the_group_and_curator_have_switch(self):
        outsider = make_teacher("Сидоров С. С.", "sidorov@gmail.com")
        outsider_user = get_user_model().objects.get(
            username="sidorov@gmail.com"
        )

        # преподаватель, который ведёт пару в группе
        self.assertContains(
            self.schedule(self.teacher_account), "mode-switch-item"
        )
        # посторонний преподаватель дневника этой группы не видит
        self.assertNotContains(
            self.schedule(outsider_user), "mode-switch"
        )

        # куратор видит дневник своей группы, даже если ничего не ведёт
        self.group.group_curator = outsider
        self.group.save()

        self.assertContains(self.schedule(outsider_user), "mode-switch-item")

    def test_diary_page_switch_leads_back_to_the_same_week(self):
        self.client.force_login(self.admin)

        response = self.client.get(
            self.diary_group_url(), {"date": self.WEEK}
        )

        self.assertContains(response, self.ACTIVE_DIARY)
        self.assertContains(
            response,
            f'<a class="mode-switch-item" '
            f'href="{reverse("group_schedule", args=[self.group.pk])}'
            f'?date=2026-10-19">Расписание</a>',
        )

    def test_student_diary_switch_leads_to_own_schedule(self):
        set_group(self.user, self.group)

        response = self.diary(self.user)

        self.assertContains(response, self.ACTIVE_DIARY)
        self.assertContains(
            response,
            f'href="{reverse("group_schedule", args=[self.group.pk])}'
            f'?date=2026-10-19">Расписание</a>',
        )

    def test_student_without_group_has_no_switch(self):
        response = self.diary(self.user)

        self.assertNotContains(response, "mode-switch")

    def test_student_choice_is_remembered_in_a_cookie(self):
        set_group(self.user, self.group)

        schedule = self.schedule(self.user)
        cookie = schedule.cookies["raspisite_mode"]

        self.assertEqual(cookie.value, "schedule")
        self.assertEqual(cookie["max-age"], 365 * 24 * 60 * 60)
        self.assertTrue(cookie["httponly"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(cookie["path"], "/")

        diary = self.diary(self.user)

        self.assertEqual(diary.cookies["raspisite_mode"].value, "diary")

    def test_cookie_is_not_rewritten_when_nothing_changes(self):
        set_group(self.user, self.group)
        self.client.cookies["raspisite_mode"] = "diary"

        self.assertNotIn("raspisite_mode", self.diary(self.user).cookies)

    def test_staff_get_the_cookie_from_the_section_they_open(self):
        for who in (self.admin, self.teacher_account):
            with self.subTest(user=who.username):
                self.client.cookies.clear()
                response = self.schedule(who)

                self.assertEqual(
                    response.cookies["raspisite_mode"].value, "schedule"
                )

        self.client.cookies.clear()

        self.assertEqual(
            self.diary(self.admin).cookies["raspisite_mode"].value, "diary"
        )

    def test_middleware_ignores_neutral_pages_and_errors(self):
        self.client.force_login(self.admin)

        self.assertNotIn(
            "raspisite_mode",
            self.client.get(reverse("calendar")).cookies,
        )
        self.assertNotIn(
            "raspisite_mode",
            self.client.get(reverse("group_schedule", args=[99999])).cookies,
        )

    def test_looking_at_another_group_does_not_change_the_choice(self):
        set_group(self.user, self.group)

        response = self.schedule(self.user, self.other)

        self.assertNotIn("raspisite_mode", response.cookies)

    def test_home_button_follows_the_remembered_mode(self):
        set_group(self.user, self.group)
        own = reverse("group_schedule", args=[self.group.pk])
        self.client.force_login(self.user)

        plain = self.client.get(reverse("calendar"))

        self.assertEqual(plain.context["my_home_url"], own)
        self.assertEqual(plain.context["my_home_label"], "Моё расписание")

        self.client.cookies["raspisite_mode"] = "diary"
        remembered = self.client.get(reverse("calendar"))

        self.assertEqual(
            remembered.context["my_home_url"], reverse("diary_home")
        )
        self.assertEqual(remembered.context["my_home_label"], "Мой дневник")
        self.assertContains(
            remembered, f'href="{reverse("diary_home")}" class="nav-home"'
        )

    def test_junk_cookie_means_schedule(self):
        set_group(self.user, self.group)
        self.client.cookies["raspisite_mode"] = "<script>"
        self.client.force_login(self.user)

        page = self.client.get(reverse("calendar"))

        self.assertEqual(
            page.context["my_home_url"],
            reverse("group_schedule", args=[self.group.pk]),
        )

    def test_cookie_does_not_affect_other_roles_or_a_student_without_group(self):
        self.client.cookies["raspisite_mode"] = "diary"

        for who, expected in (
            (self.admin, reverse("groups")),
            (self.user, reverse("groups")),
        ):
            with self.subTest(user=who.username):
                self.client.force_login(who)
                page = self.client.get(reverse("calendar"))

                self.assertEqual(page.context["my_home_url"], expected)
                self.assertEqual(
                    page.context["my_home_label"], "Моё расписание"
                )

    def test_main_page_choice_stays_the_schedule(self):
        set_group(self.user, self.group)
        self.client.cookies["raspisite_mode"] = "diary"
        self.client.force_login(self.user)

        html = self.client.get(reverse("home")).content.decode()
        match = re.search(
            r'<a class="hero-choice-link"\s+href="([^"]+)"', html
        )

        self.assertEqual(
            match.group(1),
            reverse("group_schedule", args=[self.group.pk]),
        )

    def test_switch_css(self):
        css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

        self.assertRegex(css, r"\.mode-switch \{[^}]*border-radius: 999px")
        self.assertRegex(
            css, r"\.mode-switch-item\.is-active \{[^}]*background: var\(--accent\)"
        )

    def test_read_mode_defaults_to_schedule(self):
        from .modes import read_mode

        request = mock.Mock(COOKIES={})
        self.assertEqual(read_mode(request), "schedule")

        request = mock.Mock(COOKIES={"raspisite_mode": "diary"})
        self.assertEqual(read_mode(request), "diary")

        request = mock.Mock(COOKIES={"raspisite_mode": "x"})
        self.assertEqual(read_mode(request), "schedule")


class ModeLinksTests(BaseTestCase):
    """Ссылки по режиму: расписание → страницы расписания, дневник → дневника."""

    MONDAY = "2026-10-19"

    def setUp(self):
        User = get_user_model()
        self.teacher_user = User.objects.get(username="teacherivanov@gmail.com")
        self.outsider = make_teacher("Сидоров С. С.", "teachersidorov@gmail.com")
        self.outsider_user = User.objects.get(username="teachersidorov@gmail.com")
        self.other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )

    def request_for(self, user, name="calendar", cookie=None):
        from django.test import RequestFactory

        request = RequestFactory().get("/")
        request.user = user
        request.resolver_match = mock.Mock(url_name=name)
        request.COOKIES = {"raspisite_mode": cookie} if cookie else {}

        return request

    def test_page_mode_follows_the_section(self):
        from .links import page_mode

        for name, mode in (
            ("groups", "schedule"), ("group_schedule", "schedule"),
            ("diary_home", "diary"), ("diary_journal", "diary"),
        ):
            with self.subTest(page=name):
                # В своём разделе cookie не важна
                request = self.request_for(self.admin, name, cookie="diary"
                                           if mode == "schedule" else "schedule")

                self.assertEqual(page_mode(request), mode)

    def test_common_pages_use_the_remembered_mode(self):
        from .links import page_mode

        self.assertEqual(page_mode(self.request_for(self.admin)), "schedule")
        self.assertEqual(
            page_mode(self.request_for(self.admin, cookie="diary")), "diary"
        )
        self.assertEqual(
            page_mode(self.request_for(self.admin, cookie="junk")), "schedule"
        )

    def test_group_link_in_schedule_mode(self):
        from .links import group_url

        request = self.request_for(self.admin, "groups")

        self.assertEqual(
            group_url(request, self.group.pk, self.MONDAY),
            reverse("group_schedule", args=[self.group.pk])
            + f"?date={self.MONDAY}",
        )
        self.assertEqual(
            group_url(request, self.group.pk),
            reverse("group_schedule", args=[self.group.pk]),
        )

    def test_group_link_in_diary_mode_depends_on_access(self):
        from .links import group_url

        schedule = reverse("group_schedule", args=[self.group.pk])
        diary = reverse("diary_group", args=[self.group.pk])

        for who, expected in (
            (self.admin, diary),
            (self.teacher_user, diary),
            # Посторонний преподаватель дневник открыть не может: расписание
            (self.outsider_user, schedule),
        ):
            with self.subTest(user=who.username):
                request = self.request_for(who, "diary_home")

                self.assertEqual(group_url(request, self.group.pk), expected)

    def test_student_gets_own_diary_or_the_schedule(self):
        from .links import group_url

        set_group(self.user, self.group)
        request = self.request_for(self.user, "diary_home")

        self.assertEqual(
            group_url(request, self.group.pk, self.MONDAY),
            reverse("diary_home") + f"?date={self.MONDAY}",
        )
        self.assertEqual(
            group_url(request, self.other.pk),
            reverse("group_schedule", args=[self.other.pk]),
        )

    def test_curator_reaches_the_diary_of_the_group(self):
        from .links import group_url

        self.other.group_curator = self.outsider
        self.other.save()
        request = self.request_for(self.outsider_user, "diary_home")

        self.assertEqual(
            group_url(request, self.other.pk),
            reverse("diary_group", args=[self.other.pk]),
        )

    def test_teacher_link(self):
        from .links import teacher_url

        pk = self.teacher.pk

        self.assertEqual(
            teacher_url(self.request_for(self.admin, "groups"), pk,
                        self.MONDAY),
            f"{reverse('teachers')}?teacher={pk}&date={self.MONDAY}",
        )
        self.assertEqual(
            teacher_url(self.request_for(self.admin, "groups"), pk),
            f"{reverse('teachers')}?teacher={pk}",
        )
        self.assertEqual(
            teacher_url(self.request_for(self.admin, "diary_home"), pk),
            reverse("teacher_card", args=[pk]),
        )

    def test_diary_group_ids_are_computed_once_per_request(self):
        from .links import group_url

        request = self.request_for(self.teacher_user, "diary_home")

        group_url(request, self.group.pk)

        with CaptureQueriesContext(connection) as queries:
            for _ in range(20):
                group_url(request, self.group.pk)

        self.assertEqual(len(queries), 0)

    def test_lessons_carry_the_teacher_id(self):
        from .changes import describe_original

        self.assertEqual(
            describe_original(self.pair, None)["teacher_id"], self.teacher.pk
        )

    def test_name_without_id_is_plain_text(self):
        from django.template.loader import render_to_string

        html = render_to_string(
            "teacher_link.html", {"teacher_id": None, "name": "Иванов И. И."}
        )

        self.assertIn("Иванов", html)
        self.assertNotIn("<a ", html)

    def test_group_schedule_links_the_teacher_to_his_schedule(self):
        self.client.force_login(self.admin)

        html = self.client.get(
            reverse("group_schedule", args=[self.group.pk]),
            {"date": self.MONDAY},
        ).content.decode()

        self.assertIn(
            f'href="{reverse("teachers")}?teacher={self.teacher.pk}'
            f'&amp;date={self.MONDAY}"',
            html,
        )

    def test_groups_page_links_group_and_curator_to_schedule_pages(self):
        self.group.group_curator = self.teacher
        self.group.save()
        self.client.force_login(self.admin)

        html = self.client.get(
            reverse("groups"), {"date": self.MONDAY}
        ).content.decode()

        self.assertIn(
            f'href="{reverse("group_schedule", args=[self.group.pk])}'
            f'?date={self.MONDAY}"',
            html,
        )
        self.assertIn(
            f'href="{reverse("teachers")}?teacher={self.teacher.pk}'
            f'&amp;date={self.MONDAY}"',
            html,
        )

    def test_teacher_page_links_groups_to_group_schedule(self):
        self.client.force_login(self.admin)

        html = self.client.get(
            reverse("teachers"),
            {"teacher": self.teacher.pk, "date": self.MONDAY},
        ).content.decode()

        self.assertIn(
            f'href="{reverse("group_schedule", args=[self.group.pk])}', html
        )

    def test_cards_follow_the_remembered_mode(self):
        set_group(self.user, self.group)
        self.group.group_curator = self.teacher
        self.group.save()
        self.client.force_login(self.admin)
        card = reverse("student_card", args=[self.user.pk])
        schedule = reverse("group_schedule", args=[self.group.pk])
        diary = reverse("diary_group", args=[self.group.pk])

        html = self.client.get(card).content.decode()

        self.assertIn(f'href="{schedule}"', html)
        self.assertIn(
            f'href="{reverse("teachers")}?teacher={self.teacher.pk}"', html
        )

        self.client.cookies["raspisite_mode"] = "diary"
        html = self.client.get(card).content.decode()

        self.assertIn(f'href="{diary}"', html)
        self.assertIn(
            f'href="{reverse("teacher_card", args=[self.teacher.pk])}"', html
        )

    def test_group_and_teacher_cards_follow_the_mode_too(self):
        self.group.group_curator = self.teacher
        self.group.save()
        self.client.force_login(self.admin)
        self.client.cookies["raspisite_mode"] = "diary"

        group_card = self.client.get(
            reverse("group_card", args=[self.group.pk])
        ).content.decode()
        teacher_card = self.client.get(
            reverse("teacher_card", args=[self.teacher.pk])
        ).content.decode()

        self.assertIn(
            f'href="{reverse("teacher_card", args=[self.teacher.pk])}"',
            group_card,
        )
        self.assertIn(
            f'href="{reverse("diary_group", args=[self.group.pk])}"',
            teacher_card,
        )

    def test_student_diary_links_the_teacher_to_his_card(self):
        set_group(self.user, self.group)
        self.client.force_login(self.user)

        html = self.client.get(
            reverse("diary_home"), {"date": self.MONDAY}
        ).content.decode()

        self.assertIn(
            f'href="{reverse("teacher_card", args=[self.teacher.pk])}"', html
        )


class ScrollMemoryTests(BaseTestCase):
    """Запоминание прокрутки (scroll.js) и всплывающие сообщения."""

    def source(self, *parts):
        base = STATIC_DIR.parent.parent

        return (base.joinpath(*parts)).read_text(encoding="utf-8")

    def test_script_is_loaded_on_every_page_after_nav_js(self):
        self.client.force_login(self.admin)
        pages = (
            self.client.get(reverse("groups")),
            self.client.get(reverse("users")),
            self.client.get("/"),
        )
        self.client.logout()
        pages += (self.client.get(reverse("login")),)

        for response in pages:
            html = response.content.decode()

            self.assertIn("scroll.js", html)
            self.assertLess(html.index("nav.js"), html.index("scroll.js"))

    def test_wide_tables_are_marked_for_horizontal_memory(self):
        files = (
            ("schedule", "templates", "workshop.html"),
            ("schedule", "templates", "users.html"),
            ("schedule", "templates", "overview.html"),
            ("diary", "templates", "diary", "group.html"),
            ("diary", "templates", "diary", "journal.html"),
        )

        for parts in files:
            with self.subTest(template="/".join(parts)):
                self.assertIn("data-scroll-x", self.source(*parts))

    def test_users_page_table_wrapper_is_marked(self):
        self.client.force_login(self.admin)

        self.assertContains(
            self.client.get(reverse("users")),
            'class="workshop-table-wrap" data-scroll-x',
        )

    def test_script_rules(self):
        script = (STATIC_DIR / "scroll.js").read_text(encoding="utf-8")

        for marker in (
            "sessionStorage",
            "raspisite:scroll",
            "raspisite:scroll-pending",
            "data-scroll-x",
            '"reload"',
            "window.location.hash",
            'addEventListener("submit"',
            "is-floating",
            "is-gone",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, script)

        # на ссылки скрипт не влияет: нет перехвата кликов
        self.assertNotIn('"click"', script.replace('list.addEventListener("click"', ""))

    def test_floating_messages_css(self):
        css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

        self.assertRegex(css, r"\.messages\.is-floating \{[^}]*position: fixed")
        self.assertRegex(css, r"\.messages\.is-gone \{\s*display: none")

    def test_messages_markup_is_plain_and_floating_is_added_by_script(self):
        template = self.source("schedule", "templates", "main.html")

        self.assertIn('<ul class="messages">', template)
        self.assertNotIn("is-floating", template)


class MainPageChoiceTests(BaseTestCase):
    """Главная: выбор между расписанием и дневником."""

    def open(self, user=None):
        self.client.force_login(user or self.user)

        return self.client.get(reverse("home"))

    def test_schedule_and_diary_are_offered(self):
        html = self.open().content.decode()

        self.assertIn('class="hero-choice"', html)
        self.assertIn("Расписание", html)
        self.assertIn("Дневник", html)

    def test_diary_leads_to_the_diary(self):
        html = self.open().content.decode()

        self.assertIn(
            f'<a class="hero-choice-link" href="{reverse("diary_home")}">',
            html,
        )
        self.assertNotIn("is-soon", html)

    def test_menu_has_the_diary_link(self):
        self.client.force_login(self.user)

        page = self.client.get(reverse("groups"))

        self.assertContains(page, f'href="{reverse("diary_home")}"')

    def schedule_link(self):
        html = self.open().content.decode()
        match = re.search(
            r'<a class="hero-choice-link"\s+href="([^"]+)"', html
        )

        self.assertIsNotNone(match)

        return match.group(1)

    def test_schedule_leads_to_groups_without_a_group(self):
        self.assertEqual(self.schedule_link(), reverse("groups"))

    def test_schedule_leads_to_the_students_own_group(self):
        set_group(self.user, self.group)

        self.assertEqual(
            self.schedule_link(),
            reverse("group_schedule", args=[self.group.pk]),
        )

    def test_script_is_only_on_other_pages(self):
        self.assertNotContains(self.open(), "filter.js")

        page = self.client.get(reverse("groups"))

        self.assertContains(page, "filter.js")


class CourseShiftPillsTests(BaseTestCase):
    """Курс и смена рядом с группой: цифры в плашках, полный текст в title."""

    PILLS = (
        '<span class="group-pill" title="1 курс">1</span>'
        '<span class="group-pill" title="1 смена">1</span>'
    )

    def page(self, name, *args):
        self.client.force_login(self.admin)

        with fake_today(MONDAY):
            return self.client.get(reverse(name, args=args))

    def test_pills_on_every_page_with_a_group_name(self):
        pages = [
            page
            for page in (
                self.page("group_schedule", self.group.pk),
                self.page("groups"),
                self.page("overview"),
                self.page("group_edit", self.group.pk),
            )
        ]

        for page in pages:
            self.assertContains(page, self.PILLS)

    def test_old_gray_text_is_gone(self):
        page = self.page("group_schedule", self.group.pk)

        self.assertNotContains(page, "1 курс\n")
        self.assertNotContains(page, "1 курс ·")

    def test_pill_style_is_dark_digits_on_light_gray(self):
        css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
        rule = re.search(r"\.group-pill \{(.*?)\}", css, re.S).group(1)

        self.assertIn("background: var(--line)", rule)
        self.assertIn("color: var(--ink-strong)", rule)
        self.assertIn("font-weight: 700", rule)


class ProfileNamingTests(BaseTestCase):
    """«Карточка» переименована в «Профиль»: надписи и адреса."""

    def test_urls_end_with_profile(self):
        self.assertEqual(
            reverse("student_card", args=[5]), "/students/5/profile/"
        )
        self.assertEqual(
            reverse("teacher_card", args=[5]), "/teachers/5/profile/"
        )
        self.assertEqual(
            reverse("group_card", args=[5]), "/groups/5/profile/"
        )

    def test_no_card_word_on_pages(self):
        self.client.force_login(self.admin)

        with fake_today(MONDAY):
            for name, args in (
                ("group_schedule", [self.group.pk]),
                ("groups", []),
                ("teachers", []),
                ("group_card", [self.group.pk]),
                ("teacher_card", [self.teacher.pk]),
            ):
                page = self.client.get(reverse(name, args=args))

                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, "арточк")

        self.assertContains(page, "Профиль")

    def test_group_schedule_name_leads_to_profile(self):
        self.client.force_login(self.admin)

        with fake_today(MONDAY):
            page = self.client.get(
                reverse("group_schedule", args=[self.group.pk])
            )

        self.assertContains(
            page,
            reverse("group_card", args=[self.group.pk]),
        )
        self.assertContains(page, 'title="Профиль группы"')


class LinkStyleTests(TestCase):
    """Ссылки без подчёркивания: оно появляется только при наведении."""

    def setUp(self):
        self.css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

    def test_links_are_not_underlined_by_default(self):
        rule = re.search(r"\na \{(.*?)\}", self.css, re.S).group(1)

        self.assertIn("text-decoration: none", rule)

    def test_underline_on_hover_only(self):
        rule = re.search(
            r"\na:hover,\na:focus-visible \{(.*?)\}", self.css, re.S
        ).group(1)

        self.assertIn("text-decoration: underline", rule)

    def test_buttons_are_not_underlined_on_hover(self):
        self.assertRegex(
            self.css, r"a\.date-nav-link:hover,[^{]*\{\s*text-decoration: none"
        )


class GroupNameRuleTests(BaseTestCase):
    """Название группы собирается само: факультет, курс, номер (ПО-207)."""

    def setUp(self):
        self.client.force_login(self.admin)
        self.po = GroupTag.objects.create(code="ПО", tag_name="Программное")
        self.yur = GroupTag.objects.create(code="ЮР", tag_name="Юридический")
        Course.objects.get_or_create(course_id=2)

    def fields(self, faculty, course, number, **extra):
        return {
            "group-group_tag": faculty.pk,
            "group-group_course": course,
            "group-number": number,
            "group-shift": 1,
            "group-group_curator": "",
            **extra,
        }

    def add(self, faculty, course, number, **extra):
        return self.client.post(reverse("workshop"), {
            "action": "add_group", **self.fields(faculty, course, number, **extra),
        }, follow=True)

    def edit(self, group, faculty, course, number):
        return self.client.post(reverse("workshop"), {
            "action": "update_item", "edit": "group", "item": group.pk,
            **self.fields(faculty, course, number),
        }, follow=True)

    def form_errors(self, response):
        return response.context["cards"]["group"]["form"].errors

    # --- сами правила названия -------------------------------------------

    def test_valid_names_pass(self):
        for name in ("ПО-107", "ИС-101", "ЁЖ-399", "АБ-199"):
            self.assertEqual(check_group_name(name), name)

    def test_wrong_names_are_rejected(self):
        for name in (
            "ПО107", "по-107", "По-107", "ПО-17", "ПО-1070", "П-107",
            "ПОО-107", "ПО–107", "ПО 107", "PO-107", "ПO-107", "ПО-1O7",
            "ПО-100", "ПО-007", "", "А-01", "ХХ-399 ",
        ):
            if name == "ХХ-399 ":
                # Пробелы по краям срезаются, остальное в порядке
                self.assertEqual(check_group_name(name), "ХХ-399")
                continue

            with self.assertRaises(ValueError, msg=name):
                check_group_name(name)

    def test_course_is_compared_with_the_first_digit_only(self):
        self.assertEqual(check_group_name("ПО-307", 3), "ПО-307")

        with self.assertRaises(ValueError):
            check_group_name("ПО-307", 1)

    def test_standard_name_helper(self):
        self.assertTrue(is_standard_name("ПО-107"))
        self.assertFalse(is_standard_name("А-01"))
        self.assertFalse(is_standard_name(None))

    def test_name_helpers(self):
        from .group_names import make_name, parse_number, suffix_of

        self.assertEqual(make_name("ПО", 2, 7), "ПО-207")
        self.assertEqual(make_name("ЮР", 1, 12), "ЮР-112")
        self.assertEqual(suffix_of("ПО-207"), "207")
        self.assertIsNone(suffix_of("А-01"))
        self.assertEqual(parse_number(" 7 "), 7)
        self.assertEqual(parse_number("07"), 7)

        for bad in ("", "0", "00", "100", "abc", "-1", "1.5", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                parse_number(bad)

    # --- форма: название не вводят --------------------------------------

    def test_form_has_no_name_field_and_asks_faculty_course_number(self):
        form = self.client.get(reverse("workshop")).context["cards"]["group"]["form"]

        self.assertNotIn("group_name", form.fields)
        self.assertTrue(form.fields["group_tag"].required)
        self.assertTrue(form.fields["number"].required)
        self.assertEqual(form.fields["group_tag"].label, "Факультет")

    def test_name_is_built_from_faculty_course_and_number(self):
        response = self.add(self.po, 1, "7")

        self.assertContains(response, "Запись добавлена.")
        group = Group.objects.get(group_name="ПО-107")
        self.assertEqual(group.group_tag_id, self.po.pk)
        self.assertEqual(group.group_course_id, 1)

    def test_a_typed_name_is_ignored(self):
        self.add(self.po, 1, "08", **{"group-group_name": "ХХ-399"})

        self.assertTrue(Group.objects.filter(group_name="ПО-108").exists())
        self.assertFalse(Group.objects.filter(group_name="ХХ-399").exists())

    def test_faculty_is_required(self):
        response = self.client.post(reverse("workshop"), {
            "action": "add_group",
            "group-group_course": 1, "group-number": "09", "group-shift": 1,
            "group-group_tag": "",
        }, follow=True)

        self.assertContains(response, "Проверьте заполненные поля.")
        self.assertIn("group_tag", self.form_errors(response))
        self.assertFalse(Group.objects.filter(group_name__endswith="109").exists())

    def test_unknown_faculty_cannot_be_chosen(self):
        response = self.client.post(reverse("workshop"), {
            "action": "add_group",
            **self.fields(self.po, 1, "10", **{"group-group_tag": 99999}),
        }, follow=True)

        self.assertIn("group_tag", self.form_errors(response))
        self.assertEqual(Group.objects.count(), 1)

    def test_bad_numbers_are_rejected(self):
        for bad in ("", "0", "00", "100", "ab", "-5", "1 2"):
            with self.subTest(number=bad):
                response = self.add(self.po, 1, bad)

                self.assertIn("number", self.form_errors(response))

        self.assertEqual(Group.objects.count(), 1)

    # --- три цифры не повторяются у разных факультетов ----------------------

    def test_same_digits_in_another_faculty_are_rejected(self):
        self.add(self.po, 2, "07")

        response = self.add(self.yur, 2, "07")

        self.assertContains(response, "Проверьте заполненные поля.")
        self.assertIn("ПО-207", self.form_errors(response)["number"][0])
        self.assertFalse(Group.objects.filter(group_name="ЮР-207").exists())

    def test_same_digits_in_the_same_faculty_are_rejected(self):
        self.add(self.po, 1, "04")

        response = self.add(self.po, 1, "4")

        self.assertIn("number", self.form_errors(response))
        self.assertEqual(Group.objects.filter(group_name="ПО-104").count(), 1)

    def test_same_number_in_another_course_is_fine(self):
        self.add(self.po, 1, "04")

        response = self.add(self.po, 2, "04")

        self.assertContains(response, "Запись добавлена.")
        self.assertTrue(Group.objects.filter(group_name="ПО-104").exists())
        self.assertTrue(Group.objects.filter(group_name="ПО-204").exists())

    def test_same_number_in_another_course_of_another_faculty_is_fine(self):
        self.add(self.po, 1, "04")

        self.add(self.yur, 2, "04")

        self.assertTrue(Group.objects.filter(group_name="ЮР-204").exists())

    def test_number_owner_helper(self):
        from .group_names import number_owner

        group = Group.objects.create(
            group_tag=self.po, group_name="ПО-207",
            group_course=Course.objects.get(course_id=2), shift=self.shift,
        )

        self.assertEqual(number_owner(2, 7), group)
        self.assertIsNone(number_owner(2, 7, exclude_pk=group.pk))
        self.assertIsNone(number_owner(1, 7))
        self.assertIsNone(number_owner(2, 70))

    # --- правка группы -----------------------------------------------------

    def test_group_can_keep_its_own_number(self):
        self.add(self.po, 1, "04")
        group = Group.objects.get(group_name="ПО-104")

        response = self.edit(group, self.po, 1, "04")

        self.assertContains(response, "Изменения сохранены")

    def test_edit_rebuilds_the_name(self):
        self.add(self.po, 1, "04")
        group = Group.objects.get(group_name="ПО-104")

        self.edit(group, self.po, 1, "15")

        group.refresh_from_db()
        self.assertEqual(group.group_name, "ПО-115")

    def test_form_shows_the_current_number(self):
        self.add(self.po, 1, "04")
        group = Group.objects.get(group_name="ПО-104")

        response = self.client.get(
            reverse("workshop"), {"edit": "group", "item": group.pk}
        )
        form = response.context["cards"]["group"]["form"]

        self.assertEqual(form["number"].value(), "04")

    def test_faculty_and_course_are_locked_while_pairs_are_attached(self):
        group = Group.objects.get(pk=self.group.pk)

        for faculty, course in ((self.po, 1), (self.faculty, 2)):
            with self.subTest(faculty=faculty.code, course=course):
                response = self.edit(group, faculty, course, "01")

                self.assertContains(response, "Проверьте заполненные поля.")
                self.assertContains(response, "привязанные пары")
                group.refresh_from_db()
                self.assertEqual(group.group_tag_id, self.faculty.pk)
                self.assertEqual(group.group_course_id, 1)

    def test_faculty_and_course_can_change_without_pairs(self):
        self.add(self.po, 1, "04")
        group = Group.objects.get(group_name="ПО-104")

        self.edit(group, self.yur, 2, "04")

        group.refresh_from_db()
        self.assertEqual(group.group_name, "ЮР-204")

    # --- коды факультетов ------------------------------------------------

    def add_faculty(self, code, name="Новый", **extra):
        return self.client.post(reverse("workshop"), {
            "action": "add_group_tag",
            "group_tag-code": code, "group_tag-tag_name": name, **extra,
        }, follow=True)

    def test_faculty_code_is_required(self):
        response = self.add_faculty("")

        self.assertContains(response, "Проверьте заполненные поля.")
        self.assertFalse(GroupTag.objects.filter(tag_name="Новый").exists())

    def test_faculty_code_is_two_capital_russian_letters(self):
        for bad in ("П", "ПОО", "PO", "ПO", "12", "П1", "П О", "П-"):
            with self.subTest(code=bad):
                self.add_faculty(bad)

                self.assertFalse(GroupTag.objects.filter(tag_name="Новый").exists())

    def test_lowercase_code_is_turned_into_capitals(self):
        self.add_faculty("эк", "Экономика")

        self.assertEqual(GroupTag.objects.get(tag_name="Экономика").code, "ЭК")

    def test_faculty_code_is_unique(self):
        response = self.add_faculty("ПО", "Другой")

        self.assertContains(response, "уже занят")
        self.assertFalse(GroupTag.objects.filter(tag_name="Другой").exists())

    def test_faculty_code_is_locked_while_it_has_groups(self):
        self.add(self.po, 1, "04")

        response = self.client.post(reverse("workshop"), {
            "action": "update_item", "edit": "group_tag", "item": self.po.pk,
            "group_tag-code": "ПЭ", "group_tag-tag_name": "Программное",
        }, follow=True)

        self.assertContains(response, "Код нельзя менять")
        self.po.refresh_from_db()
        self.assertEqual(self.po.code, "ПО")

    def test_faculty_code_can_change_without_groups(self):
        self.client.post(reverse("workshop"), {
            "action": "update_item", "edit": "group_tag", "item": self.yur.pk,
            "group_tag-code": "ЮК", "group_tag-tag_name": "Юридический",
        }, follow=True)

        self.yur.refresh_from_db()
        self.assertEqual(self.yur.code, "ЮК")

    def test_faculty_name_may_change_with_groups(self):
        self.add(self.po, 1, "04")

        self.client.post(reverse("workshop"), {
            "action": "update_item", "edit": "group_tag", "item": self.po.pk,
            "group_tag-code": "ПО", "group_tag-tag_name": "Информатика",
        }, follow=True)

        self.po.refresh_from_db()
        self.assertEqual(self.po.tag_name, "Информатика")

    def test_faculty_is_protected_from_deletion_while_it_has_groups_or_pairs(self):
        self.add(self.po, 1, "04")
        response = self.client.post(reverse("workshop"), {
            "action": "delete_confirmed", "edit": "group_tag",
            "item": self.po.pk,
        }, follow=True)

        self.assertContains(response, "Факультет нельзя удалить")
        self.assertTrue(GroupTag.objects.filter(pk=self.po.pk).exists())

        Pair.objects.create(
            faculty=self.yur, course=self.course, teacher=self.teacher,
            pair_name="Право",
        )
        response = self.client.post(reverse("workshop"), {
            "action": "delete_confirmed", "edit": "group_tag",
            "item": self.yur.pk,
        }, follow=True)

        self.assertContains(response, "пар: 1")
        self.assertTrue(GroupTag.objects.filter(pk=self.yur.pk).exists())

    # --- пары привязаны к факультету и курсу -----------------------------------

    def pair_fields(self, faculty, course, groups=(), name="Право"):
        return {
            "pair-pair_name": name, "pair-teacher": self.teacher.pk,
            "pair-faculty": faculty.pk, "pair-course": course,
            "pair-groups": [group.pk for group in groups],
        }

    def new_group(self, faculty, course, number):
        self.add(faculty, course, number)

        return Group.objects.get(group_name=f"{faculty.code}-{course}{number}")

    def add_pair(self, **fields):
        return self.client.post(reverse("workshop"), {
            "action": "add_pair", **fields
        }, follow=True)

    def test_pair_needs_faculty_and_course(self):
        for missing in ("pair-faculty", "pair-course"):
            with self.subTest(missing=missing):
                data = self.pair_fields(self.po, 1)
                data.pop(missing)

                response = self.add_pair(**data)

                self.assertContains(response, "Проверьте заполненные поля.")

        self.assertFalse(Pair.objects.filter(pair_name="Право").exists())

    def test_pair_takes_groups_of_its_faculty_and_course(self):
        first = self.new_group(self.po, 1, "01")
        second = self.new_group(self.po, 1, "02")

        response = self.add_pair(**self.pair_fields(self.po, 1, [first, second]))

        self.assertContains(response, "Запись добавлена.")
        pair = Pair.objects.get(pair_name="Право")
        self.assertEqual((pair.faculty_id, pair.course_id), (self.po.pk, 1))
        self.assertEqual(pair.groups.count(), 2)

    def test_pair_rejects_a_group_of_another_faculty_or_course(self):
        other_faculty = self.new_group(self.yur, 1, "01")
        other_course = self.new_group(self.po, 2, "03")

        for group in (other_faculty, other_course):
            with self.subTest(group=group.group_name):
                response = self.add_pair(**self.pair_fields(self.po, 1, [group]))

                self.assertContains(response, "Не подходят по факультету или курсу")
                self.assertContains(response, group.group_name)

        self.assertFalse(Pair.objects.filter(pair_name="Право").exists())

    def test_pair_cannot_move_to_another_faculty_under_its_groups(self):
        group = self.new_group(self.po, 1, "01")
        pair = make_pair(group, self.teacher, "Право")

        response = self.client.post(reverse("workshop"), {
            "action": "update_item", "edit": "pair", "item": pair.pk,
            **self.pair_fields(self.yur, 1, [group]),
        }, follow=True)

        self.assertContains(response, "Не подходят по факультету или курсу")
        pair.refresh_from_db()
        self.assertEqual(pair.faculty_id, self.po.pk)

    def test_same_pair_name_is_allowed_in_another_faculty_or_course(self):
        make_pair(self.group, self.teacher, "Право")

        for faculty, course in ((self.po, 1), (self.faculty, 2)):
            with self.subTest(faculty=faculty.code, course=course):
                response = self.add_pair(**self.pair_fields(faculty, course))

                self.assertContains(response, "Запись добавлена.")

    def test_pair_picker_script_filters_the_groups(self):
        html = self.client.get(reverse("workshop")).content.decode()

        self.assertIn('data-faculty="', html)
        self.assertIn('data-course="', html)

    # --- загрузка CSV ----------------------------------------------------

    def upload(self, text):
        return self.client.post(reverse("workshop"), {
            "action": "import_csv",
            "kind": "groups",
            "file": SimpleUploadedFile(
                "data.csv", text.encode("utf-8-sig"), content_type="text/csv"
            ),
        })

    HEAD = "Название;Курс;Смена;Куратор;Факультет\r\n"

    def test_csv_creates_new_group_with_good_name(self):
        response = self.upload(self.HEAD + "ПО-107;1;1;;\r\n")

        self.assertEqual(response.context["import_report"]["created"], 1)
        group = Group.objects.get(group_name="ПО-107")
        self.assertEqual(group.group_tag_id, self.po.pk)

    def test_csv_group_with_unknown_faculty_code_is_rejected(self):
        response = self.upload(self.HEAD + "ХХ-399;3;1;;\r\n")
        report = response.context["import_report"]

        self.assertEqual(len(report["errors"]), 1)
        self.assertIn("ХХ", report["errors"][0])
        self.assertFalse(Group.objects.filter(group_name="ХХ-399").exists())

    def test_csv_rejects_bad_name_and_wrong_course(self):
        response = self.upload(
            self.HEAD + "Новая;1;1;;\n" + "ПО-207;1;1;;\n"
        )
        report = response.context["import_report"]

        self.assertEqual(len(report["errors"]), 2)
        self.assertIn("две заглавные русские буквы", report["errors"][0])
        self.assertIn("не совпадает", report["errors"][1])
        self.assertEqual(Group.objects.count(), 1)

    def test_csv_rejects_digits_taken_in_another_faculty(self):
        self.add(self.po, 2, "07")

        response = self.upload(self.HEAD + "ЮР-207;2;1;;\r\n")
        report = response.context["import_report"]

        self.assertEqual(len(report["errors"]), 1)
        self.assertIn("ПО-207", report["errors"][0])
        self.assertFalse(Group.objects.filter(group_name="ЮР-207").exists())

    def test_csv_faculty_column_must_agree_with_the_name(self):
        response = self.upload(self.HEAD + "ПО-107;1;1;;Юридический\r\n")
        report = response.context["import_report"]

        self.assertEqual(len(report["errors"]), 1)
        self.assertIn("не совпадает с названием", report["errors"][0])

    def test_csv_faculty_column_by_code_or_name_is_accepted(self):
        response = self.upload(
            self.HEAD + "ПО-107;1;1;;ПО\r\nЮР-108;1;1;;Юридический\r\n"
        )

        self.assertEqual(response.context["import_report"]["created"], 2)

    def test_csv_never_creates_a_faculty(self):
        self.upload(self.HEAD + "ЭК-107;1;1;;Экономика\r\n")

        self.assertFalse(GroupTag.objects.filter(code="ЭК").exists())

    def test_csv_group_with_pairs_keeps_its_course(self):
        Group.objects.filter(pk=self.group.pk).update(group_name="ТТ-101")

        response = self.upload(self.HEAD + "ТТ-101;2;1;;\r\n")

        self.assertTrue(response.context["import_report"]["errors"])
        self.assertEqual(Group.objects.get(pk=self.group.pk).group_course_id, 1)

    # --- миграция стирает старое --------------------------------------------

    def test_wipe_migration_removes_groups_pairs_and_faculties_but_keeps_users(self):
        import importlib

        from django.apps import apps as real_apps

        module = importlib.import_module(
            "schedule.migrations.0017_wipe_groups_pairs"
        )
        set_group(self.user, self.group)

        module.wipe_old_data(real_apps, None)

        self.assertFalse(Group.objects.exists())
        self.assertFalse(Pair.objects.exists())
        self.assertFalse(GroupTag.objects.exists())
        self.assertFalse(Day.objects.exists())
        self.assertTrue(get_user_model().objects.filter(pk=self.user.pk).exists())
        self.assertTrue(Teacher.objects.filter(pk=self.teacher.pk).exists())
        self.assertIsNone(
            Profile.objects.get(user=self.user).group_id
        )


class ShortNameTests(TestCase):
    """«Фамилия Имя Отчество» в списках: «Отчество И. И.»."""

    def test_full_name_becomes_patronymic_and_two_initials(self):
        self.assertEqual(
            short_name("Иванов Иван Константинович"), "Константинович И. И."
        )
        self.assertEqual(
            short_name("Салтыков-Щедрин Михаил Евграфович"), "Евграфович М. С."
        )

    def test_without_patronymic_it_is_surname_and_initial(self):
        self.assertEqual(short_name("Петров Пётр"), "Петров П.")

    def test_unparsable_and_already_short_names_stay(self):
        for name in ("Иванов И. И.", "Иванов И.", "Иванов", "А Б В Г", ""):
            self.assertEqual(short_name(name), name)

    def test_extra_spaces_are_ignored(self):
        self.assertEqual(short_name("  Иванов   Иван  Иванович "), "Иванович И. И.")

    def test_split_name(self):
        self.assertEqual(
            split_name("Иванов Иван Иванович"), ("Иванов", "Иван", "Иванович")
        )
        self.assertEqual(split_name("Иванов Иван"), ("Иванов", "Иван", ""))
        self.assertIsNone(split_name("Иванов И. И."))

    def test_html_has_full_name_in_title(self):
        html = person_html("Иванов Иван Константинович")

        self.assertEqual(
            str(html),
            '<span class="person-name" title="Иванов Иван Константинович">'
            "Константинович И. И.</span>",
        )

    def test_html_is_escaped_and_plain_when_nothing_to_shorten(self):
        self.assertEqual(str(person_html("Иванов И. И.")), "Иванов И. И.")
        self.assertNotIn("<script>", str(person_html('Х<script> Ы"')))


class FullNameDisplayTests(BaseTestCase):
    """Где ФИО короткое, а где полное."""

    FULL = "Иванов Иван Константинович"
    SHORT = "Константинович И. И."

    def setUp(self):
        self.teacher.teacher_name = self.FULL
        self.teacher.save()
        self.group.group_curator = self.teacher
        self.group.save()
        self.client.force_login(self.admin)

    def get(self, name, *args, **params):
        with fake_today(MONDAY):
            return self.client.get(reverse(name, args=args), params)

    def test_schedule_cell_shows_short_name_with_full_hint(self):
        page = self.get("group_schedule", self.group.pk)

        self.assertContains(page, self.SHORT)
        self.assertContains(page, f'title="{self.FULL}"')

    def test_teacher_list_shows_short_name_but_search_uses_full(self):
        page = self.get("teachers")

        self.assertContains(page, self.SHORT)
        self.assertContains(page, f'data-filter-text="{self.FULL}"')

    def test_big_headings_show_full_name(self):
        page = self.get("teacher_card", self.teacher.pk)
        self.assertContains(page, f">{self.FULL}</h1>")

        page = self.get("teachers", teacher=self.teacher.pk)
        self.assertContains(page, f">{self.FULL}</a></h1>")

    def test_group_card_list_is_short_and_curator_tile_is_full(self):
        page = self.get("group_card", self.group.pk)

        self.assertContains(page, f">{self.FULL}</a>")
        self.assertContains(page, self.SHORT)

    def test_select_options_show_full_name(self):
        page = self.get("users")

        self.assertContains(page, f"А-01 · куратор: {self.FULL}")

    def test_new_user_form_order_is_name_patronymic_surname(self):
        form = self.get("users").context["new_user_form"]

        self.assertEqual(
            list(form.fields),
            ["role", "first_name", "patronymic", "last_name",
             "username", "password", "group"],
        )

    def test_patronymic_label_does_not_say_optional(self):
        form = self.get("users").context["new_user_form"]

        self.assertEqual(form.fields["patronymic"].label, "Отчество")
        self.assertFalse(form.fields["patronymic"].required)
        self.assertEqual(form.fields["first_name"].label, "Имя")
        self.assertEqual(form.fields["last_name"].label, "Фамилия")

    def test_form_page_lists_fields_in_that_order(self):
        html = self.get("users").content.decode()

        positions = [
            html.index(f'name="new_user-{name}"')
            for name in ("first_name", "patronymic", "last_name")
        ]

        self.assertEqual(positions, sorted(positions))


class SiteHeaderTests(BaseTestCase):
    """Шапка: «Выйти» без почты, меню-бургер и кнопка «Назад»."""

    def get(self, name, *args, who=None, **params):
        if who is not None:
            self.client.force_login(who)

        with fake_today(MONDAY):
            return self.client.get(reverse(name, args=args), params)

    def back_url(self, response):
        return response.context["nav_back_url"]

    def test_logout_button_has_no_email(self):
        page = self.get("groups", who=self.admin)

        self.assertRegex(page.content.decode(), r">\s*Выйти\s*</button>")
        self.assertNotContains(page, "Выйти (")

    def test_email_is_a_muted_line_in_the_menu_and_a_hint_on_the_button(self):
        page = self.get("groups", who=self.admin)

        self.assertContains(
            page, f'<p class="nav-user">{self.admin.get_username()}</p>'
        )
        self.assertContains(
            page, f'title="{self.admin.get_username()}"'
        )

    def test_menu_button_and_script_for_logged_in_users_only(self):
        page = self.get("groups", who=self.admin)

        self.assertContains(page, "data-nav-toggle")
        self.assertContains(page, 'aria-expanded="false"')
        self.assertContains(page, "nav.js")
        self.assertContains(page, 'className += " js"')

        self.client.logout()
        page = self.client.get(reverse("login"))

        self.assertNotContains(page, "data-nav-toggle")

    def test_back_strip_is_inside_main_and_not_in_the_header(self):
        html = self.get("groups", who=self.admin).content.decode()
        header = html[html.index("<header"):html.index("</header>")]

        self.assertIn("data-back", html)
        self.assertNotIn("data-back", header)
        self.assertNotIn("← Назад", html)
        # Планка — первый элемент main: она привязана к его верху
        self.assertLess(html.index("<main"), html.index("back-strip"))
        self.assertLess(html.index("back-strip"), html.index("</main>"))

    def test_no_back_button_on_home_and_login(self):
        self.client.force_login(self.admin)

        with fake_today(MONDAY):
            home = self.client.get("/")

        self.assertNotContains(home, "data-back")
        self.assertIsNone(home.context["nav_back_url"])

        self.client.logout()

        self.assertNotContains(self.client.get(reverse("login")), "data-back")

    def test_fallback_parent_of_each_page(self):
        group = self.group.pk
        cases = (
            (("group_schedule", group), reverse("groups")),
            (("group_edit", group), reverse("group_schedule", args=[group])),
            (("group_card", group), reverse("groups")),
            (("teacher_card", self.teacher.pk), reverse("teachers")),
            (("student_card", self.user.pk), reverse("users")),
            (("groups",), reverse("home")),
            (("users",), reverse("home")),
            (("calendar",), reverse("home")),
        )

        self.client.force_login(self.admin)

        for (name, *args), expected in cases:
            with self.subTest(page=name):
                self.assertEqual(
                    self.back_url(self.get(name, *args)), expected
                )

    def test_page_own_back_url_is_not_overwritten(self):
        # change.html сам передаёт back_url: шапка использует отдельное имя
        response = self.get("groups", who=self.admin)

        self.assertIn("nav_back_url", response.context)
        self.assertNotIn("back_url", response.context)

    def test_script_goes_back_in_history_only_within_the_site(self):
        script = (STATIC_DIR / "nav.js").read_text(encoding="utf-8")

        self.assertIn("history.back()", script)
        self.assertIn("document.referrer", script)
        self.assertIn("from.origin === window.location.origin", script)
        self.assertIn("data-back", script)
        self.assertIn("Escape", script)

    def test_menu_panel_css(self):
        css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

        # С JavaScript панель выезжает справа, без него лежит под шапкой
        self.assertRegex(
            css, r"\.js \.nav-toggle ~ \.main-nav \{[^}]*position: fixed"
        )
        self.assertRegex(
            css, r"\.js \.nav-toggle ~ \.main-nav \{[^}]*right: 0"
        )
        self.assertRegex(
            css,
            r"\.js \.nav-toggle ~ \.main-nav \{[^}]*"
            r"transform: translateX\(100%\)",
        )
        self.assertRegex(css, r"\.nav-toggle \{\s*display: none")
        self.assertRegex(css, r"\.js \.nav-toggle \{\s*display: inline-flex")
        # Фон панели — тёмный (раунд 86), не акцентный синий; на телефоне
        # панель на всю ширину
        self.assertRegex(css, r"\.main-nav \{[^}]*background: var\(--panel-bg\)")
        self.assertNotRegex(css, r"\.main-nav \{[^}]*background: var\(--accent\)")
        self.assertRegex(
            css,
            r"@media \(max-width: 600px\) \{\s*"
            r"\.js \.nav-toggle ~ \.main-nav \{\s*width: 100%",
        )
        self.assertIn("html.nav-open", css)

    def test_language_and_theme_are_at_the_top_of_the_panel(self):
        html = self.get("groups", who=self.admin).content.decode()
        # Панель лежит внутри <header>: шапка — всё, что до неё
        header = html[html.index("<header"):html.index('id="main-nav"')]
        panel = html[html.index('id="main-nav"'):html.index("</nav>")]

        # Вошедшему они нужны только в панели, не в шапке
        self.assertNotIn("lang-switch", header)
        self.assertNotIn("theme-switch", header)
        self.assertIn("nav-tools", panel)
        self.assertLess(panel.index("nav-head"), panel.index("lang-switch"))
        self.assertLess(panel.index("lang-switch"), panel.index("theme-switch"))
        self.assertLess(panel.index("theme-switch"), panel.index("nav-home"))
        self.assertLess(panel.index("theme-switch"), panel.index("nav-section"))
        self.assertEqual(html.count('class="lang-switch"'), 1)
        self.assertEqual(html.count('class="theme-switch"'), 1)

    def test_guests_keep_language_and_theme_in_the_header(self):
        self.client.logout()
        html = self.client.get(reverse("login")).content.decode()
        header = html[html.index("<header"):html.index("</header>")]

        self.assertIn("lang-switch", header)
        self.assertIn("theme-switch", header)
        self.assertNotIn("nav-tools", html)

    def test_panel_is_dark_in_every_theme(self):
        theme = (STATIC_DIR / "theme.css").read_text(encoding="utf-8")
        values = re.findall(r"--panel-bg:\s*#([0-9a-f]{6})", theme)

        # светлая тема, тёмная по системе и тёмная по выбору
        self.assertEqual(len(values), 3)

        for value in values:
            red, green, blue = (int(value[i:i + 2], 16) for i in (0, 2, 4))
            brightness = (red * 299 + green * 587 + blue * 114) / 1000

            self.assertLess(brightness, 60, value)

    def test_panel_tools_have_light_ink_on_the_dark_panel(self):
        css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

        self.assertRegex(css, r"\.main-nav \.lang-button \{[^}]*color: rgba\(255")
        self.assertRegex(css, r"\.main-nav \.theme-button \{[^}]*color: rgba\(255")

    def test_back_strip_css(self):
        css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

        # Вертикальная планка внутри main: absolute, а не fixed к окну
        self.assertRegex(css, r"\.back-strip \{[^}]*position: absolute")
        self.assertNotRegex(css, r"\.back-strip \{[^}]*position: fixed")
        self.assertRegex(css, r"\.back-strip \{[^}]*width: 18px;\s*height: 104px")
        self.assertRegex(css, r"\.page-content \{[^}]*position: relative")
        # цвета теперь берутся из палитры (раунд 83), светлое значение — #111111
        self.assertRegex(css, r"\.back-strip \{[^}]*color: var\(--strip-ink\)")
        self.assertIn(
            "--strip-ink: #111111;",
            (STATIC_DIR / "theme.css").read_text(encoding="utf-8"),
        )
        self.assertNotIn(".nav-back", css)

    def test_profile_heads_have_no_back_buttons(self):
        for name, args in (
            ("student_card", [self.user.pk]),
            ("teacher_card", [self.teacher.pk]),
            ("group_card", [self.group.pk]),
        ):
            with self.subTest(page=name):
                head = header_of(self.get(name, *args, who=self.admin))

                self.assertNotIn("←", head)
                self.assertNotIn("К пользователям", head)


def tile_labels(response):
    """Подписи плиток профиля по порядку."""
    return re.findall(r"<dt>(.*?)</dt>", response.content.decode())


class ProfileTilesTests(BaseTestCase):
    """Профили плитками: состав, ссылки, «Редактировать», «Расписание»."""

    def setUp(self):
        User = get_user_model()
        self.group.group_curator = self.teacher
        self.group.save()
        set_group(self.user, self.group)
        self.teacher_user = User.objects.get(username="teacherivanov@gmail.com")
        self.student_url = reverse("student_card", args=[self.user.pk])
        self.teacher_url = reverse("teacher_card", args=[self.teacher.pk])
        self.group_url = reverse("group_card", args=[self.group.pk])

    def open(self, who, url):
        self.client.force_login(who)

        return self.client.get(url)

    def tag_group(self):
        self.tag = GroupTag.objects.create(code=tag_code("Высшая"), tag_name="Высшая")
        self.group.group_tag = self.tag
        self.group.save()

    # --- состав плиток -------------------------------------------------------

    def test_student_has_four_tiles(self):
        response = self.open(self.admin, self.student_url)

        self.assertEqual(
            tile_labels(response),
            ["Учится в группе", "Куратор студента", "Курс и смена",
             "Почта (логин)"],
        )
        self.assertContains(response, "profile-facts cols-4")
        self.assertContains(response, "1 курс<span")
        self.assertContains(response, "|</span>1 смена")

    def test_student_tiles_link_to_group_and_curator(self):
        response = self.open(self.admin, self.student_url)

        # В режиме расписания имя группы и куратора ведёт на расписание
        self.assertContains(
            response,
            f'href="{reverse("group_schedule", args=[self.group.pk])}">А-01</a>',
        )
        self.assertContains(
            response,
            f'href="{reverse("teachers")}?teacher={self.teacher.pk}">'
            f'{self.teacher.teacher_name}</a>',
        )

    def test_student_without_group_has_placeholders(self):
        set_group(self.user, None)

        response = self.open(self.admin, self.student_url)

        self.assertEqual(len(tile_labels(response)), 4)
        self.assertContains(response, "не назначена")
        self.assertContains(response, "нет</span>")
        self.assertNotContains(response, "курс<span")

    def test_teacher_has_three_tiles_and_pairs_section(self):
        response = self.open(self.admin, self.teacher_url)

        self.assertEqual(
            tile_labels(response),
            ["Тег преподавателя", "Курирует", "Учётная запись"],
        )
        self.assertContains(response, "profile-facts cols-3")
        self.assertContains(
            response,
            'Пары <span class="profile-count">1</span>',
        )
        self.assertContains(
            response,
            f'href="{reverse("group_schedule", args=[self.group.pk])}">А-01</a>',
            count=2,
        )

    def test_group_has_three_tiles_and_two_sections_with_counts(self):
        response = self.open(self.admin, self.group_url)

        self.assertEqual(
            tile_labels(response), ["Факультет", "Куратор", "Курс и смена"]
        )
        self.assertContains(
            response, 'Студенты <span class="profile-count">1</span>'
        )
        self.assertContains(
            response, 'Пары <span class="profile-count">1</span>'
        )
        self.assertContains(response, "1 курс<span")

    def test_group_students_list_is_numbered_and_short(self):
        self.user.last_name, self.user.first_name = "Абрамов", "Аркадий"
        self.user.save()

        response = self.open(self.admin, self.group_url)

        self.assertContains(response, '<span class="num">1</span>')
        self.assertContains(response, 'title="Абрамов Аркадий">Абрамов А.</span>')

    def test_group_student_count_is_shown_to_everyone(self):
        stranger = get_user_model().objects.create_user(
            "stranger", password=PASSWORD
        )

        response = self.open(stranger, self.group_url)

        self.assertContains(
            response, 'Студенты <span class="profile-count">1</span>'
        )
        self.assertContains(response, "Список студентов видят")

    # --- ссылки на тег ---------------------------------------------------------

    def test_tag_tile_leads_admin_to_users_with_that_tag(self):
        self.tag_group()
        link = f'href="{reverse("users")}?tag=g{self.tag.pk}"'

        self.assertContains(self.open(self.admin, self.group_url), link)

        for who in (self.user, self.teacher_user):
            self.assertNotContains(self.open(who, self.group_url), link)

    def test_tag_link_opens_filtered_users_page(self):
        self.tag_group()

        response = self.open(
            self.admin, f"{reverse('users')}?tag=g{self.tag.pk}"
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.student_url)

    # --- кнопки ---------------------------------------------------------------

    def head(self, who, url):
        html = self.open(who, url).content.decode()

        start = html.index('class="page-head-actions')

        return html[start:html.index("</header>", start)]

    def test_every_profile_has_schedule_button(self):
        self.assertIn(
            reverse("group_schedule", args=[self.group.pk]),
            self.head(self.admin, self.student_url),
        )
        self.assertIn(
            f"{reverse('teachers')}?teacher={self.teacher.pk}",
            self.head(self.admin, self.teacher_url),
        )
        self.assertIn(
            reverse("group_schedule", args=[self.group.pk]),
            self.head(self.admin, self.group_url),
        )

        for url in (self.student_url, self.teacher_url, self.group_url):
            self.assertIn("Расписание", self.head(self.admin, url))

    def test_edit_button_is_for_admin_only(self):
        for url in (self.student_url, self.teacher_url, self.group_url):
            self.assertIn("Редактировать", self.head(self.admin, url))
            self.assertNotIn("Редактировать", self.head(self.teacher_user, url))

    def test_group_edit_button_leads_to_group_editor(self):
        self.assertIn(
            reverse("group_edit", args=[self.group.pk]),
            self.head(self.admin, self.group_url),
        )

    def test_user_edit_button_leads_to_the_row_on_users_page(self):
        head = self.head(self.admin, self.student_url)
        query = urlencode({"q": self.user.get_username(), "new": self.user.pk})

        self.assertIn(f"{reverse('users')}?{query}".replace("&", "&amp;"), head)

        response = self.open(
            self.admin, f"{reverse('users')}?{query}"
        )

        self.assertContains(response, self.student_url)
        self.assertContains(response, 'class="is-new ')

    def test_teacher_without_account_has_no_edit_button(self):
        legacy = Teacher.objects.create(teacher_name="Старый С. С.")

        head = self.head(
            self.admin, reverse("teacher_card", args=[legacy.pk])
        )

        self.assertNotIn("Редактировать", head)

    # --- стили ----------------------------------------------------------------

    def test_css_has_two_tile_wide_lists_and_mobile_rows(self):
        css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")

        self.assertRegex(css, r"\.profile-section \{\s*grid-column: span 2;")
        self.assertRegex(css, r"\.profile-facts\.cols-4 \{\s*grid-template-columns: repeat\(4")
        self.assertIn("flex-direction: row;", css[css.index("Раунд 15"):])


# ---------------------------------------------------------------------------
# Раунд 22: семестры (основа для фильтров журнала)
# ---------------------------------------------------------------------------

from .semesters import (
    course_of_semester,
    semester_at,
    semester_ranges,
    semesters_of_course,
)


def semester_data(number, start, end, prefix="semester"):
    return {
        f"{prefix}-semester_number": number,
        f"{prefix}-start_date": start,
        f"{prefix}-end_date": end,
    }


class SemesterKuznyaTests(BaseTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def add(self, number, start, end):
        return self.client.post(
            reverse("workshop"),
            {"action": "add_semester", **semester_data(number, start, end)},
        )

    def form_errors(self, response):
        return response.context["cards"]["semester"]["form"].errors

    def test_card_is_on_the_page(self):
        response = self.client.get(reverse("workshop"))

        self.assertContains(response, "<h2>Семестры</h2>", html=True)
        self.assertContains(response, 'name="semester-start_date"')
        self.assertContains(response, 'type="date"')

    def test_add_semester(self):
        response = self.add(1, "2026-09-01", "2026-12-31")

        self.assertEqual(response.status_code, 302)
        item = Semester.objects.get()

        self.assertEqual(item.semester_number, 1)
        self.assertEqual(item.start_date, date(2026, 9, 1))
        self.assertEqual(item.course, 1)

    def test_number_must_be_from_one_to_eight(self):
        for bad in (0, 9, "x"):
            with self.subTest(bad=bad):
                response = self.add(bad, "2026-09-01", "2026-12-31")

                self.assertIn("semester_number", self.form_errors(response))

        self.assertFalse(Semester.objects.exists())

    def test_one_interval_per_semester(self):
        self.add(1, "2026-09-01", "2026-12-31")
        response = self.add(1, "2027-01-10", "2027-05-31")

        self.assertIn("уже задан", str(self.form_errors(response)))
        self.assertEqual(Semester.objects.count(), 1)

    def test_end_before_start_is_an_error(self):
        response = self.add(1, "2026-12-31", "2026-09-01")

        self.assertIn("раньше начала", str(self.form_errors(response)))
        self.assertFalse(Semester.objects.exists())

    def test_one_day_semester_is_allowed(self):
        self.add(1, "2026-09-01", "2026-09-01")

        self.assertEqual(Semester.objects.count(), 1)

    def test_overlap_is_an_error_and_names_the_other_semester(self):
        self.add(1, "2026-09-01", "2026-12-31")
        response = self.add(2, "2026-12-20", "2027-05-31")

        self.assertIn("пересекаются с 1 семестром", str(self.form_errors(response)))
        self.assertEqual(Semester.objects.count(), 1)

    def test_shared_boundary_day_counts_as_overlap(self):
        self.add(1, "2026-09-01", "2026-12-31")
        self.add(2, "2026-12-31", "2027-05-31")

        self.assertEqual(Semester.objects.count(), 1)

    def test_adjacent_semesters_are_fine(self):
        self.add(1, "2026-09-01", "2026-12-31")
        self.add(2, "2027-01-01", "2027-05-31")

        self.assertEqual(Semester.objects.count(), 2)

    def test_edit_can_move_dates_but_not_into_another_semester(self):
        self.add(1, "2026-09-01", "2026-12-31")
        self.add(2, "2027-01-10", "2027-05-31")
        first = Semester.objects.get(semester_number=1)

        def update(start, end):
            return self.client.post(reverse("workshop"), {
                "action": "update_item", "edit": "semester", "item": first.pk,
                **semester_data(1, start, end),
            })

        # Свой же прежний интервал пересечением не считается
        update("2026-09-02", "2026-12-30")
        first.refresh_from_db()
        self.assertEqual(first.start_date, date(2026, 9, 2))

        # Заезд на второй семестр — ошибка, дат не меняет
        response = update("2026-09-02", "2027-02-01")
        first.refresh_from_db()

        self.assertEqual(first.end_date, date(2026, 12, 30))
        self.assertContains(response, "Проверьте заполненные поля")

    def test_picker_lists_semesters_in_order(self):
        self.add(2, "2027-01-10", "2027-05-31")
        self.add(1, "2026-09-01", "2026-12-31")

        response = self.client.get(reverse("workshop"), {"edit": "semester"})
        labels = [e["label"] for e in response.context["cards"]["semester"]["items"]]

        self.assertEqual(labels, [
            "1 семестр · 01.09.2026 — 31.12.2026",
            "2 семестр · 10.01.2027 — 31.05.2027",
        ])

    def test_delete_with_confirmation(self):
        self.add(1, "2026-09-01", "2026-12-31")
        item = Semester.objects.get()
        url = reverse("workshop")
        fields = {"edit": "semester", "item": item.pk}

        response = self.client.post(url, {"action": "delete_item", **fields})
        self.assertContains(response, "Удалить «1 семестр")
        self.assertTrue(Semester.objects.exists())

        self.client.post(url, {"action": "delete_confirmed", **fields})
        self.assertFalse(Semester.objects.exists())

    def test_only_staff_can_add(self):
        self.client.force_login(self.user)
        response = self.add(1, "2026-09-01", "2026-12-31")

        self.assertFalse(Semester.objects.exists())
        self.assertNotEqual(response.status_code, 200)


class SemesterHelpersTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Semester.objects.create(
            semester_number=1, start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 31))
        Semester.objects.create(
            semester_number=2, start_date=date(2027, 1, 11),
            end_date=date(2027, 5, 31))

    def test_course_numbers(self):
        self.assertEqual(semesters_of_course(1), (1, 2))
        self.assertEqual(semesters_of_course(4), (7, 8))
        self.assertEqual(
            [course_of_semester(n) for n in range(1, 9)],
            [1, 1, 2, 2, 3, 3, 4, 4],
        )

    def test_semester_at_date(self):
        self.assertEqual(semester_at(date(2026, 9, 1)).semester_number, 1)
        self.assertEqual(semester_at(date(2026, 12, 31)).semester_number, 1)
        self.assertEqual(semester_at(date(2027, 3, 3)).semester_number, 2)

    def test_holidays_have_no_semester(self):
        self.assertIsNone(semester_at(date(2027, 1, 5)))
        self.assertIsNone(semester_at(date(2026, 8, 31)))

    def test_ranges_for_chosen_semesters(self):
        self.assertEqual(
            semester_ranges([2]), [(date(2027, 1, 11), date(2027, 5, 31))]
        )
        self.assertEqual(len(semester_ranges()), 2)
        self.assertEqual(semester_ranges([7, 8]), [])
        self.assertEqual(semester_ranges([99]), [])

    def test_database_constraint_rejects_reversed_dates(self):
        from django.db import IntegrityError, transaction

        with self.assertRaises(IntegrityError), transaction.atomic():
            Semester.objects.create(
                semester_number=3, start_date=date(2027, 6, 2),
                end_date=date(2027, 6, 1))


class PairLimitTests(TestCase):
    """Четыре пары в день: одно место для числа и база, которая его знает."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        base = Path(settings.BASE_DIR)
        cls.css = (
            base / "schedule" / "static" / "style.css"
        ).read_text(encoding="utf-8")

    def test_limits_are_four_pairs_and_three_breaks(self):
        from .limits import (
            BREAK_COUNT,
            BREAK_NUMBERS,
            FIRST_PAIR,
            LAST_PAIR,
            PAIR_NUMBERS,
            pair_range_text,
        )

        self.assertEqual((FIRST_PAIR, LAST_PAIR), (1, 4))
        self.assertEqual(list(PAIR_NUMBERS), [1, 2, 3, 4])
        self.assertEqual(list(BREAK_NUMBERS), [1, 2, 3])
        self.assertEqual(BREAK_COUNT, 3)
        self.assertEqual(pair_range_text(), "от 1 до 4")

    def test_mark_on_fifth_pair_is_rejected(self):
        from diary.models import MARK_SCORE

        mark = Mark(
            student=get_user_model().objects.create_user("limit-s"),
            pair=Pair.objects.create(
                faculty=GroupTag.objects.create(code="ТТ", tag_name="Тест"),
                course=Course.objects.get_or_create(course_id=1)[0],
                teacher=Teacher.objects.create(teacher_name="Т. Т."),
                pair_name="Физика",
            ),
            lesson_date=date(2026, 10, 19),
            pair_number=5,
            kind=MARK_SCORE,
            score=80,
        )

        with self.assertRaises(ValidationError):
            mark.full_clean()

    def test_css_has_no_do_not_touch_block(self):
        self.assertNotIn("Не трогать", self.css)
        self.assertNotIn("не трогать", self.css.lower())


class PairDescriptionTests(BaseTestCase):
    """Описание предмета: подсказка, журнал, права на изменение."""

    WEEK = "2026-10-19"

    def setUp(self):
        User = get_user_model()
        self.teacher_account = User.objects.get(
            username="teacherivanov@gmail.com"
        )
        other = make_teacher("Петров П. П.", "teacherpetrov@gmail.com")
        self.other_account = User.objects.get(
            username="teacherpetrov@gmail.com"
        )
        self.other_pair = make_pair(self.group, other, "Физика")
        Day.objects.create(
            group=self.group, pair=self.other_pair, pair_number=2,
            weekday=Weekday.objects.get(pk=1),
        )

    def save(self, who, pair=None, text="", **extra):
        self.client.force_login(who)

        return self.client.post(
            reverse("pair_description", args=[(pair or self.pair).pk]),
            {"description": text, **extra},
        )

    def test_description_defaults_to_empty_and_limit_is_500(self):
        self.assertEqual(self.pair.description, "")
        self.assertEqual(
            Pair._meta.get_field("description").max_length, 500
        )

    def test_teacher_of_the_pair_saves_description(self):
        response = self.save(self.teacher_account, text="  Алгебра\n\n\n\nи   начала анализа ")

        self.assertEqual(response.status_code, 302)
        self.pair.refresh_from_db()
        self.assertEqual(self.pair.description, "Алгебра\n\nи начала анализа")

    def test_admin_saves_description_of_any_pair(self):
        self.save(self.admin, pair=self.other_pair, text="Механика")

        self.other_pair.refresh_from_db()
        self.assertEqual(self.other_pair.description, "Механика")

    def test_other_teacher_and_student_cannot_save(self):
        for who in (self.other_account, self.user):
            response = self.save(who, text="Взлом")

            self.assertEqual(response.status_code, 403)

        self.pair.refresh_from_db()
        self.assertEqual(self.pair.description, "")

    def test_too_long_description_is_not_saved(self):
        response = self.save(self.admin, text="я" * 501)

        self.assertEqual(response.status_code, 302)
        self.pair.refresh_from_db()
        self.assertEqual(self.pair.description, "")
        self.assertTrue(any(
            "500" in str(message) for message in get_messages(response.wsgi_request)
        ))

    def test_exactly_500_characters_are_saved(self):
        self.save(self.admin, text="я" * 500)

        self.pair.refresh_from_db()
        self.assertEqual(len(self.pair.description), 500)

    def test_empty_text_clears_description(self):
        self.pair.description = "Что-то"
        self.pair.save()

        self.save(self.admin, text="   ")

        self.pair.refresh_from_db()
        self.assertEqual(self.pair.description, "")

    def test_only_post_and_login(self):
        url = reverse("pair_description", args=[self.pair.pk])

        self.assertEqual(self.client.post(url, {}).status_code, 302)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 405)

    def test_redirect_stays_on_this_site(self):
        diary = reverse("diary_group", args=[self.group.pk])

        local = self.save(self.admin, text="а", next=diary)
        outside = self.save(self.admin, text="б", next="https://evil.example/")

        self.assertEqual(local["Location"], diary)
        self.assertEqual(outside["Location"], reverse("diary_home"))

    def test_schedule_shows_description_in_tooltip(self):
        self.pair.description = "Линейная алгебра"
        self.pair.save()
        self.client.force_login(self.user)

        with fake_today(MONDAY):
            html = self.client.get(
                reverse("group_schedule", args=[self.group.pk]),
                {"date": self.WEEK},
            ).content.decode()

        self.assertIn('title="Линейная алгебра"', html)
        self.assertEqual(html.count("has-description"), 1)

    def test_schedule_without_description_has_no_tooltip(self):
        self.client.force_login(self.user)

        with fake_today(MONDAY):
            html = self.client.get(
                reverse("group_schedule", args=[self.group.pk]),
                {"date": self.WEEK},
            ).content.decode()

        self.assertNotIn("has-description", html)

    def test_replaced_subject_does_not_keep_old_description(self):
        from .changes import describe_original

        self.pair.description = "Описание математики"
        change = ScheduleChange(
            change_type="REPLACE", new_pair_name="Информатика",
        )

        lesson = describe_original(self.pair, change)

        self.assertEqual(lesson["subject"], "Информатика")
        self.assertEqual(lesson["description"], "")
        self.assertEqual(
            describe_original(self.pair, None)["description"],
            "Описание математики",
        )

    def test_diary_group_lists_descriptions_with_edit_form(self):
        self.pair.description = "Линейная алгебра"
        self.pair.save()

        for who in (self.admin, self.teacher_account):
            self.client.force_login(who)

            with fake_today(MONDAY):
                response = self.client.get(
                    reverse("diary_group", args=[self.group.pk]),
                    {"date": self.WEEK},
                )

            self.assertContains(response, "Описание предметов")
            self.assertContains(response, "Линейная алгебра")
            self.assertContains(
                response,
                reverse("pair_description", args=[self.pair.pk]),
            )

    def test_teacher_sees_edit_form_only_for_own_pair(self):
        self.client.force_login(self.teacher_account)

        with mock.patch(
            "django.utils.timezone.localdate", return_value=MONDAY
        ):
            html = self.client.get(
                reverse("diary_group", args=[self.group.pk]),
                {"date": self.WEEK},
            ).content.decode()

        self.assertIn(reverse("pair_description", args=[self.pair.pk]), html)
        self.assertNotIn(
            reverse("pair_description", args=[self.other_pair.pk]), html
        )

    def test_workshop_pair_form_has_description_field(self):
        from .forms import PairForm

        form = PairForm(data={
            "pair_name": "Химия",
            "teacher": self.teacher.pk,
            "description": "я" * 501,
        })

        self.assertFalse(form.is_valid())
        self.assertIn("description", form.errors)
        self.assertIn('maxlength="500"', str(form["description"]))


class UserInlineEditTests(BaseTestCase):
    """Правка пользователя в строке: ФИО, почта, доступ (action=edit_user)."""

    def setUp(self):
        self.client.force_login(self.admin)
        User = get_user_model()
        self.teacher_user = User.objects.get(
            username="teacherivanov@gmail.com"
        )

    def post(self, user, **fields):
        data = {
            "action": "edit_user",
            "user_id": user.pk,
            "last_name": user.last_name or "Иванов",
            "first_name": user.first_name or "Иван",
            "patronymic": "",
            "username": user.get_username(),
            "is_active": "on" if user.is_active else "",
        }
        data.update(fields)

        return self.client.post(reverse("users"), data)

    def fresh(self, user):
        return get_user_model().objects.get(pk=user.pk)

    def test_edit_link_opens_form_only_for_that_row(self):
        plain = self.client.get(reverse("users")).content.decode()
        opened = self.client.get(
            reverse("users"), {"edit": self.user.pk}
        ).content.decode()

        self.assertNotIn('value="edit_user"', plain)
        self.assertEqual(opened.count('value="edit_user"'), 1)
        self.assertIn('id="user-%d"' % self.user.pk, opened)
        self.assertEqual(
            plain.count("user-edit-link"),
            get_user_model().objects.count(),
        )

    def test_unknown_edit_id_changes_nothing(self):
        page = self.client.get(reverse("users"), {"edit": 99999})

        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'value="edit_user"')

    def test_student_name_is_saved(self):
        response = self.post(
            self.user, last_name="Сидоров", first_name="Пётр",
            patronymic="Игоревич",
        )

        self.assertEqual(response.status_code, 302)
        user = self.fresh(self.user)
        self.assertEqual(
            (user.last_name, user.first_name, user.profile.patronymic),
            ("Сидоров", "Пётр", "Игоревич"),
        )
        self.assertEqual(mail.outbox, [])

    def test_teacher_name_updates_teacher_record(self):
        self.post(
            self.teacher_user, last_name="Петров", first_name="Пётр",
            patronymic="Петрович",
        )

        teacher = Teacher.objects.get(pk=self.teacher.pk)
        self.assertEqual(teacher.teacher_name, "Петров Пётр Петрович")

    def test_email_change_notifies_old_and_new_address(self):
        old = self.user.get_username()

        self.post(self.user, username="New.Address@Gmail.com")

        user = self.fresh(self.user)
        self.assertEqual(user.username, "newaddress@gmail.com")
        self.assertEqual(user.email, "newaddress@gmail.com")
        self.assertEqual(
            sorted(m.to[0] for m in mail.outbox),
            sorted([old, "newaddress@gmail.com"]),
        )
        # В обоих письмах названа прежняя почта; в письме на старый адрес
        # есть и новая, а письмо на новый адрес приходит именно на неё.
        self.assertTrue(all(old in m.body for m in mail.outbox))
        by_address = {m.to[0]: m.body for m in mail.outbox}
        self.assertIn("newaddress@gmail.com", by_address[old])

    def test_password_survives_email_change(self):
        self.post(self.user, username="another@gmail.com")

        self.assertIsNotNone(authenticate(
            username="another@gmail.com", password=PASSWORD
        ))

    def test_busy_or_wrong_email_is_rejected_without_mail(self):
        busy = self.teacher_user.get_username()

        for bad in (busy.upper(), "name@yahoo.com", "bad", ""):
            response = self.post(self.user, username=bad)

            self.assertEqual(response.status_code, 200, bad)
            self.assertContains(response, 'value="edit_user"')

        self.assertEqual(
            self.fresh(self.user).username, self.user.get_username()
        )
        self.assertEqual(mail.outbox, [])

    def test_failed_mail_still_saves_and_warns(self):
        with mock.patch(
            "schedule.mail.send_mail", side_effect=OSError("нет сети")
        ):
            response = self.post(self.user, username="latemail@gmail.com")

        self.assertEqual(self.fresh(self.user).username, "latemail@gmail.com")
        texts = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("письмо не ушло" in t for t in texts))

    def test_legacy_login_without_gmail_stays_if_untouched(self):
        old = get_user_model().objects.create_user(
            username="oldadmin", password=PASSWORD,
            first_name="Олег", last_name="Админов",
        )

        response = self.post(old, last_name="Админович")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.fresh(old).username, "oldadmin")
        self.assertEqual(self.fresh(old).email, "")
        self.assertEqual(self.fresh(old).last_name, "Админович")

    def test_bad_names_are_rejected(self):
        for field, value in (
            ("last_name", ""), ("first_name", "И1ван"),
            ("patronymic", "<b>"), ("last_name", "я" * 101),
        ):
            response = self.post(self.user, **{field: value})

            self.assertEqual(response.status_code, 200, (field, value))

    def test_disable_and_enable_access(self):
        self.post(self.user, is_active="")

        self.assertFalse(self.fresh(self.user).is_active)
        self.client.logout()
        self.assertFalse(self.client.login(
            username=self.user.get_username(), password=PASSWORD
        ))

        self.client.force_login(self.admin)
        self.post(self.fresh(self.user), is_active="on")

        self.assertTrue(self.fresh(self.user).is_active)

    def test_disabled_row_is_marked(self):
        self.user.is_active = False
        self.user.save()

        html = self.client.get(reverse("users")).content.decode()

        self.assertIn("отключён", html)
        self.assertIn('class="is-off"', html)

    def test_admin_cannot_disable_self_or_superuser(self):
        boss = get_user_model().objects.create_superuser(
            "boss@gmail.com", "boss@gmail.com", PASSWORD
        )

        self.post(self.admin, is_active="")
        self.post(boss, is_active="")

        self.assertTrue(self.fresh(self.admin).is_active)
        self.assertTrue(self.fresh(boss).is_active)

    def test_non_admin_cannot_edit(self):
        self.client.force_login(self.user)

        response = self.post(self.teacher_user, last_name="Взлом")

        self.assertNotEqual(response.status_code, 200)
        self.assertNotEqual(self.fresh(self.teacher_user).last_name, "Взлом")

    def test_unknown_user_gives_message_not_error(self):
        response = self.client.post(reverse("users"), {
            "action": "edit_user", "user_id": 99999,
            "last_name": "А", "first_name": "Б", "username": "x@gmail.com",
        }, follow=True)

        self.assertContains(response, "Пользователь не найден")

    def test_email_settings_use_console_without_credentials(self):
        text = (Path(settings.BASE_DIR) / "config" / "settings.py").read_text(
            encoding="utf-8"
        )

        self.assertIn("EMAIL_HOST_PASSWORD", text)
        self.assertIn("console.EmailBackend", text)


class RegistrationTests(BaseTestCase):
    """Самостоятельная регистрация студента: анкета, код на почту, вход."""

    EMAIL = "newstudent77@gmail.com"

    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def data(self, **extra):
        data = {
            "last_name": "Сидоров",
            "first_name": "Пётр",
            "patronymic": "Игоревич",
            "username": self.EMAIL,
            "group": self.group.pk,
            "password": PASSWORD,
            "password2": PASSWORD,
        }
        data.update(extra)

        return data

    def start(self, **extra):
        return self.client.post(reverse("register"), self.data(**extra))

    def sent_code(self, index=-1):
        return re.search(r"\b(\d{6})\b", mail.outbox[index].body).group(1)

    def confirm(self, code, **extra):
        return self.client.post(
            reverse("register_confirm"), {"code": code, **extra}
        )

    def student(self):
        return get_user_model().objects.filter(username=self.EMAIL).first()

    # --- первый шаг ---

    def test_pages_open_for_anonymous(self):
        self.assertContains(
            self.client.get(reverse("register")), "Получить код"
        )

    def test_valid_form_sends_code_and_creates_no_account(self):
        response = self.start()

        self.assertRedirects(
            response, reverse("register_confirm"),
            fetch_redirect_response=False,
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.EMAIL])
        self.assertRegex(self.sent_code(), r"^\d{6}$")
        self.assertIsNone(self.student())

    def test_session_keeps_neither_code_nor_plain_password(self):
        self.start()

        draft = self.client.session["registration"]

        self.assertNotIn("code", draft)
        self.assertNotIn(PASSWORD, str(draft))
        self.assertNotEqual(draft["password_hash"], PASSWORD)
        self.assertNotEqual(draft["digest"], self.sent_code())

    def test_bad_forms_send_nothing(self):
        busy = get_user_model().objects.get(
            username="teacherivanov@gmail.com"
        )
        cases = (
            {"username": busy.username.upper()},
            {"username": "name@yahoo.com"},
            {"username": "bad"},
            {"password2": "Another-pass-777"},
            {"password": "12345678", "password2": "12345678"},
            {"password": "short", "password2": "short"},
            {"group": ""},
            {"group": 99999},
            {"last_name": ""},
            {"first_name": "П1"},
        )

        for extra in cases:
            response = self.start(**extra)

            self.assertEqual(response.status_code, 200, extra)

        self.assertEqual(mail.outbox, [])
        self.assertNotIn("registration", self.client.session)

    def test_mail_failure_keeps_form_and_creates_nothing(self):
        with mock.patch(
            "schedule.mail.send_mail", side_effect=OSError("нет сети")
        ):
            response = self.start()

        self.assertContains(response, "Не удалось отправить письмо")
        self.assertNotIn("registration", self.client.session)

    def test_too_many_attempts_for_one_address(self):
        statuses = [self.start().status_code for _ in range(6)]

        self.assertEqual(statuses[:5], [302] * 5)
        self.assertEqual(statuses[5], 429)
        self.assertEqual(len(mail.outbox), 5)

    def test_logged_in_user_is_sent_away(self):
        self.client.force_login(self.user)

        for name in ("register", "register_confirm"):
            self.assertEqual(
                self.client.get(reverse(name)).status_code, 302
            )

    # --- второй шаг ---

    def test_confirm_without_draft_goes_back(self):
        self.assertRedirects(
            self.client.get(reverse("register_confirm")),
            reverse("register"), fetch_redirect_response=False,
        )

    def test_right_code_creates_student_and_logs_in(self):
        self.start()

        response = self.confirm(self.sent_code())

        user = self.student()
        self.assertIsNotNone(user)
        self.assertRedirects(
            response,
            reverse("group_schedule", args=[self.group.pk]),
            fetch_redirect_response=False,
        )
        self.assertEqual(user_role(user), "student")
        self.assertEqual(own_group_id(user), self.group.pk)
        self.assertEqual(
            (user.last_name, user.first_name, user.profile.patronymic),
            ("Сидоров", "Пётр", "Игоревич"),
        )
        self.assertEqual(user.email, self.EMAIL)
        self.assertTrue(user.check_password(PASSWORD))
        self.assertEqual(
            self.client.session["_auth_user_id"], str(user.pk)
        )
        self.assertNotIn("registration", self.client.session)

    def test_code_with_spaces_is_accepted(self):
        self.start()
        code = self.sent_code()

        self.confirm(f" {code[:3]} {code[3:]} ")

        self.assertIsNotNone(self.student())

    def test_second_login_needs_only_email_and_password(self):
        self.start()
        self.confirm(self.sent_code())
        self.client.logout()
        mail.outbox.clear()

        response = self.client.post(reverse("login"), {
            "username": self.EMAIL, "password": PASSWORD,
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(mail.outbox, [])

    def test_wrong_code_is_counted_and_blocks_after_limit(self):
        self.start()
        right = self.sent_code()
        wrong = "000000" if right != "000000" else "111111"

        for _ in range(reg.MAX_CODE_ATTEMPTS - 1):
            self.assertContains(self.confirm(wrong), "Неверный код")

        last = self.confirm(wrong)

        self.assertRedirects(
            last, reverse("register"), fetch_redirect_response=False
        )
        self.assertNotIn("registration", self.client.session)
        self.assertIsNone(self.student())

        # Верный код после блокировки уже не подходит
        self.assertRedirects(
            self.confirm(right), reverse("register"),
            fetch_redirect_response=False,
        )
        self.assertIsNone(self.student())

    def test_expired_code_is_rejected(self):
        self.start()
        later = reg.now() + reg.CODE_LIFETIME + 1

        with mock.patch("schedule.registration.now", return_value=later):
            response = self.confirm(self.sent_code())

        self.assertRedirects(
            response, reverse("register"), fetch_redirect_response=False
        )
        self.assertIsNone(self.student())

    def test_resend_waits_then_replaces_code(self):
        self.start()
        first = self.sent_code()

        page = self.client.post(
            reverse("register_confirm"), {"action": "resend"}
        )
        self.assertContains(page, "чуть позже")
        self.assertEqual(len(mail.outbox), 1)

        later = reg.now() + reg.RESEND_COOLDOWN + 1

        with mock.patch("schedule.registration.now", return_value=later):
            response = self.client.post(
                reverse("register_confirm"), {"action": "resend"}
            )

            self.assertEqual(response.status_code, 302)
            self.assertEqual(len(mail.outbox), 2)
            second = self.sent_code()

            if first != second:
                self.assertContains(self.confirm(first), "Неверный код")

            self.confirm(second)

        self.assertIsNotNone(self.student())

    def test_resend_is_limited(self):
        self.start()
        moment = reg.now()

        for step in range(1, reg.MAX_SENDS + 2):
            moment += reg.RESEND_COOLDOWN + 1

            with mock.patch("schedule.registration.now", return_value=moment):
                self.client.post(
                    reverse("register_confirm"), {"action": "resend"}
                )

        self.assertEqual(len(mail.outbox), reg.MAX_SENDS)

    def test_cancel_clears_draft(self):
        self.start()

        response = self.client.post(
            reverse("register_confirm"), {"action": "cancel"}
        )

        self.assertRedirects(
            response, reverse("register"), fetch_redirect_response=False
        )
        self.assertNotIn("registration", self.client.session)

    def test_email_taken_meanwhile_is_not_overwritten(self):
        self.start()
        code = self.sent_code()
        other = get_user_model().objects.create_user(
            self.EMAIL, password="Other-pass-9876"
        )

        response = self.confirm(code)

        self.assertRedirects(
            response, reverse("login"), fetch_redirect_response=False
        )
        self.assertTrue(
            get_user_model().objects.get(pk=other.pk).check_password(
                "Other-pass-9876"
            )
        )

    def test_group_removed_meanwhile(self):
        extra = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        self.start(group=extra.pk)
        code = self.sent_code()
        extra.delete()

        response = self.confirm(code)

        self.assertRedirects(
            response, reverse("register"), fetch_redirect_response=False
        )
        self.assertIsNone(self.student())

    def test_registered_student_cannot_become_staff(self):
        self.start(is_staff="on", role="admin")
        self.confirm(self.sent_code())

        user = self.student()

        self.assertFalse(user.is_staff)
        self.assertEqual(user_role(user), "student")

    def test_old_pages_are_gone(self):
        # Шаблон старой страницы с кодом нигде не подключён
        # (сам файл code.html можно удалить: он не используется).
        root = Path(settings.BASE_DIR) / "schedule"
        sources = [
            *root.glob("*.py"), *(root / "views").glob("*.py"),
            *(root / "templates").glob("*.html"),
        ]

        for path in sources:
            if path.name.startswith("test"):
                continue

            self.assertNotIn(
                "code.html", path.read_text(encoding="utf-8"), path.name
            )


class PasswordResetTests(BaseTestCase):
    """Восстановление пароля только по почте: письмо, ссылка, новый пароль."""

    EMAIL = "resetme@gmail.com"
    NEW = "Brand-New-Pass-4321"

    def setUp(self):
        cache.clear()
        self.member = get_user_model().objects.create_user(
            self.EMAIL, email=self.EMAIL, password=PASSWORD,
            first_name="Пётр",
        )

    def tearDown(self):
        cache.clear()

    def ask(self, address=None):
        return self.client.post(
            reverse("password_reset"), {"email": self.EMAIL if address is None else address}
        )

    def link(self, index=0):
        match = re.search(
            r"http://testserver(/password-reset/\S+)", mail.outbox[index].body
        )

        return match.group(1)

    def open_link(self, url):
        return self.client.get(url, follow=True)

    def set_password(self, response, first, second=None):
        return self.client.post(response.redirect_chain[-1][0], {
            "new_password1": first,
            "new_password2": second or first,
        })

    def test_login_page_links_to_reset(self):
        self.assertContains(
            self.client.get(reverse("login")), reverse("password_reset")
        )

    def test_known_address_gets_one_letter_with_link(self):
        response = self.ask()

        self.assertRedirects(
            response, reverse("password_reset_done"),
            fetch_redirect_response=False,
        )
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.EMAIL])
        self.assertIn("один час", mail.outbox[0].body)
        self.assertTrue(self.link().startswith("/password-reset/"))

    def test_answer_is_the_same_for_unknown_address(self):
        known = self.ask()
        unknown = self.ask("nobodyhere@gmail.com")

        self.assertEqual(known["Location"], unknown["Location"])
        self.assertEqual(len(mail.outbox), 1)

    def test_address_spelling_does_not_matter(self):
        self.ask("  ResetMe@Gmail.com ")

        self.assertEqual(len(mail.outbox), 1)

    def test_not_gmail_is_rejected(self):
        for bad in ("someone@yahoo.com", "bad", ""):
            self.assertEqual(self.ask(bad).status_code, 200, bad)

        self.assertEqual(mail.outbox, [])

    def test_disabled_and_passwordless_users_get_nothing(self):
        self.member.is_active = False
        self.member.save()
        self.ask()

        self.member.is_active = True
        self.member.set_unusable_password()
        self.member.save()
        self.ask()

        self.assertEqual(mail.outbox, [])

    def test_requests_are_throttled_silently(self):
        for _ in range(5):
            self.assertEqual(self.ask().status_code, 302)

        self.assertEqual(len(mail.outbox), 3)

    def test_full_flow_sets_new_password_and_notifies(self):
        self.ask()

        page = self.open_link(self.link())
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Новый пароль")

        done = self.set_password(page, self.NEW)

        self.assertRedirects(
            done, reverse("password_reset_complete"),
            fetch_redirect_response=False,
        )
        self.assertIsNone(authenticate(username=self.EMAIL, password=PASSWORD))
        self.assertIsNotNone(
            authenticate(username=self.EMAIL, password=self.NEW)
        )
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(mail.outbox[1].to, [self.EMAIL])
        self.assertIn("пароль изменён", mail.outbox[1].subject)

    def test_link_works_once(self):
        self.ask()
        url = self.link()
        page = self.open_link(url)
        self.set_password(page, self.NEW)

        again = Client().get(url, follow=True)

        self.assertContains(again, "Ссылка не подходит")

    def test_bad_new_passwords_change_nothing(self):
        self.ask()
        page = self.open_link(self.link())

        for first, second in (
            (self.NEW, "Different-pass-77"), ("12345678", "12345678"),
            ("short", "short"),
        ):
            response = self.set_password(page, first, second)

            self.assertEqual(response.status_code, 200, first)

        self.assertIsNotNone(
            authenticate(username=self.EMAIL, password=PASSWORD)
        )
        self.assertEqual(len(mail.outbox), 1)

    def test_garbage_and_expired_links_are_refused(self):
        self.assertContains(
            self.client.get(
                "/password-reset/abc/def-ghi/", follow=True
            ),
            "Ссылка не подходит",
        )

        self.ask()
        url = self.link()

        with override_settings(PASSWORD_RESET_TIMEOUT=-1):
            self.assertContains(
                Client().get(url, follow=True), "Ссылка не подходит"
            )

    def test_old_sessions_are_closed_after_reset(self):
        other = Client()
        other.force_login(self.member)
        self.assertEqual(other.get(reverse("groups")).status_code, 200)

        self.ask()
        page = self.open_link(self.link())
        self.set_password(page, self.NEW)

        self.assertEqual(other.get(reverse("groups")).status_code, 302)

    def test_link_lifetime_is_one_hour(self):
        self.assertEqual(settings.PASSWORD_RESET_TIMEOUT, 60 * 60)


class RoomTests(BaseTestCase):
    """Кабинеты: у группы, особый у пары, конфликт в одной смене."""

    WEEK = "2026-10-19"

    def setUp(self):
        self.client.force_login(self.admin)
        self.edit_url = reverse("group_edit", args=[self.group.pk])
        self.second = Group.objects.create(
            group_tag=self.faculty,
            group_name="ПО-102", group_course=self.course, shift=self.shift,
        )

    def post_edit(self, **extra):
        data = {"cell_1_1": self.pair.pk}
        data.update(extra)

        return self.client.post(self.edit_url, data)

    def schedule_html(self, who=None):
        self.client.force_login(who or self.user)

        with fake_today(MONDAY):
            return self.client.get(
                reverse("group_schedule", args=[self.group.pk]),
                {"date": self.WEEK},
            ).content.decode()

    # --- модель и очистка ---

    def test_room_defaults_to_empty_and_limit_is_20(self):
        self.assertEqual(self.group.room, "")
        self.assertEqual(Day.objects.first().room, "")
        self.assertEqual(Group._meta.get_field("room").max_length, 20)
        self.assertEqual(Day._meta.get_field("room").max_length, 20)

    def test_clean_room(self):
        from .rooms import clean_room, room_key

        self.assertEqual(clean_room("  204   "), "204")
        self.assertEqual(clean_room(""), "")
        self.assertEqual(clean_room(None), "")
        self.assertEqual(clean_room("Спортзал №1"), "Спортзал №1")
        self.assertEqual(room_key(" 3А  "), room_key("3а"))

        for bad in ("я" * 21, "<b>", "204;DROP", "‮"):
            with self.assertRaises(ValidationError, msg=bad):
                clean_room(bad)

    # --- редактор расписания ---

    def test_editor_saves_group_room_and_special_room(self):
        response = self.post_edit(group_room="204", room_1_1="Спортзал")

        self.assertRedirects(response, self.edit_url + "?from=2000-01-01")
        self.group.refresh_from_db()
        self.assertEqual(self.group.room, "204")
        self.assertEqual(
            Day.objects.get(group=self.group, weekday_id=1, pair_number=1).room,
            "Спортзал",
        )

    def test_special_room_equal_to_group_room_is_not_an_exception(self):
        self.post_edit(group_room="204", room_1_1=" 204 ")

        self.assertEqual(
            Day.objects.get(group=self.group, weekday_id=1, pair_number=1).room,
            "",
        )

    def test_old_form_without_room_fields_keeps_rooms(self):
        self.group.room = "204"
        self.group.save()
        Day.objects.filter(group=self.group).update(room="Зал")

        self.post_edit()

        self.group.refresh_from_db()
        self.assertEqual(self.group.room, "204")
        self.assertEqual(Day.objects.get(group=self.group).room, "Зал")

    def test_empty_field_clears_rooms(self):
        self.group.room = "204"
        self.group.save()
        Day.objects.filter(group=self.group).update(room="Зал")

        self.post_edit(group_room="", room_1_1="")

        self.group.refresh_from_db()
        self.assertEqual(self.group.room, "")
        self.assertEqual(Day.objects.get(group=self.group).room, "")

    def test_same_room_in_same_shift_is_an_error(self):
        self.second.room = "204"
        self.second.save()

        response = self.post_edit(group_room=" 204 ")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "уже занят группой ПО-102")
        self.group.refresh_from_db()
        self.assertEqual(self.group.room, "")

    def test_same_room_in_other_shift_is_fine(self):
        other_shift = Shift.objects.create(shift_id=2)
        self.second.shift = other_shift
        self.second.room = "204"
        self.second.save()

        response = self.post_edit(group_room="204")

        self.assertRedirects(response, self.edit_url + "?from=2000-01-01")

    def test_bad_room_is_rejected_and_nothing_is_saved(self):
        response = self.post_edit(group_room="204", room_1_1="я" * 25)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "не больше 20")
        self.group.refresh_from_db()
        self.assertEqual(self.group.room, "")

    def test_editor_form_shows_rooms(self):
        self.group.room = "204"
        self.group.save()
        Day.objects.filter(group=self.group).update(room="Зал")

        response = self.client.get(self.edit_url)

        self.assertContains(response, 'name="group_room"')
        self.assertContains(response, 'value="204"')
        self.assertContains(response, 'name="room_1_1"')
        self.assertContains(response, 'value="Зал"')

    # --- Кузня ---

    def test_workshop_group_form_saves_room_and_checks_conflict(self):
        self.second.room = "301"
        self.second.save()

        base = {
            "action": "add_group", "group-group_course": 1,
            "group-shift": self.shift.pk,
            "group-group_tag": GroupTag.objects.create(
                code="ПО", tag_name="Программное"
            ).pk,
            "group-group_curator": "", "group-number": "03",
        }

        busy = self.client.post(reverse("workshop"), {
            **base, "group-room": "301",
        }, follow=True)

        self.assertContains(busy, "уже занят группой ПО-102")
        self.assertFalse(Group.objects.filter(group_name="ПО-103").exists())

        self.client.post(reverse("workshop"), {
            **base, "group-room": " 305 ",
        }, follow=True)

        self.assertEqual(Group.objects.get(group_name="ПО-103").room, "305")

    # --- показ ---

    def test_schedule_shows_group_room_and_special_room(self):
        self.group.room = "204"
        self.group.save()

        self.assertIn("каб. 204", self.schedule_html())

        Day.objects.filter(group=self.group).update(room="Спортзал")
        html = self.schedule_html()

        self.assertIn("Спортзал", html)
        self.assertNotIn("каб. 204", html)

    def test_schedule_without_room_has_no_badge(self):
        self.assertNotIn('class="pair-room"', self.schedule_html())

    def test_teacher_schedule_shows_group_room(self):
        self.group.room = "204"
        self.group.save()
        self.client.force_login(self.admin)

        with fake_today(MONDAY):
            html = self.client.get(
                reverse("teachers"),
                {"teacher": self.teacher.pk, "date": self.WEEK},
            ).content.decode()

        self.assertIn("каб. 204", html)

    def test_moved_in_lesson_uses_group_room(self):
        from .changes import describe_moved_in

        self.group.room = "204"
        change = ScheduleChange(group=self.group, pair=self.pair)
        change.calendar = Calendar(date=date(2026, 10, 19))
        change.old_pair_number = 1

        self.assertEqual(describe_moved_in(change)["room"], "204")

    def test_room_label_filter(self):
        from .templatetags.people import room_label

        self.assertEqual(room_label("204"), "каб. 204")
        self.assertEqual(room_label("Спортзал"), "Спортзал")
        self.assertEqual(room_label(""), "")


class DutyTests(BaseTestCase):
    """Дежурные: день недели и смена, без чётности; Кузня, группы, календарь."""

    WEEK = "2026-10-19"   # понедельник

    def setUp(self):
        self.client.force_login(self.admin)
        self.other = make_teacher("Петров П. П.", "teacherpetrov@gmail.com")

    def add(self, **extra):
        data = {
            "action": "add_duty",
            "duty-shift": self.shift.pk,
            "duty-weekday": 1,
            "duty-teacher": self.teacher.pk,
        }
        data.update(extra)

        return self.client.post(reverse("workshop"), data, follow=True)

    def duty(self, weekday=1, teacher=None):
        return Duty.objects.create(
            shift=self.shift, weekday=weekday, teacher=teacher or self.teacher
        )

    # --- Кузня ---

    def test_workshop_has_duty_card(self):
        response = self.client.get(reverse("workshop"))

        self.assertContains(response, "Дежурные")
        self.assertContains(response, "edit=duty")
        self.assertFalse(response.context["cards"]["duty"]["editing"])

    def test_add_duty(self):
        self.add()

        record = Duty.objects.get()
        self.assertEqual(
            (record.shift_id, record.weekday, record.teacher_id),
            (self.shift.pk, 1, self.teacher.pk),
        )

    def test_several_teachers_on_one_day_are_allowed(self):
        self.add()
        self.add(**{"duty-teacher": self.other.pk})

        self.assertEqual(Duty.objects.count(), 2)

    def test_same_duty_twice_is_rejected_with_clear_text(self):
        self.add()
        response = self.add()

        self.assertEqual(Duty.objects.count(), 1)
        self.assertContains(response, "уже дежурит в этот день")

    def test_bad_values_are_rejected(self):
        placeholder = Teacher.objects.create(teacher_name="Без учётки")

        for extra in (
            {"duty-weekday": 7}, {"duty-weekday": 0}, {"duty-weekday": "x"},
            {"duty-weekday": ""}, {"duty-shift": 99},
            {"duty-teacher": placeholder.pk}, {"duty-teacher": 99999},
        ):
            self.add(**extra)

        self.assertFalse(Duty.objects.exists())

    def test_only_staff_can_add(self):
        self.client.force_login(self.user)

        response = self.add()

        self.assertFalse(Duty.objects.exists())
        self.assertNotEqual(response.status_code, 200)

    def test_edit_and_delete(self):
        record = self.duty()
        url = reverse("workshop")
        fields = {"edit": "duty", "item": record.pk}

        listing = self.client.get(
            reverse("workshop"), {"edit": "duty"}
        ).context["cards"]["duty"]["items"]
        self.assertEqual(len(listing), 1)
        self.assertIn("Понедельник", listing[0]["label"])

        self.client.post(url, {
            "action": "update_item", **fields,
            "duty-shift": self.shift.pk, "duty-weekday": 3,
            "duty-teacher": self.other.pk,
        })
        record.refresh_from_db()
        self.assertEqual((record.weekday, record.teacher_id), (3, self.other.pk))

        response = self.client.post(url, {"action": "delete_item", **fields})
        self.assertContains(response, "Удалится только это дежурство")
        self.assertTrue(Duty.objects.exists())

        self.client.post(url, {"action": "delete_confirmed", **fields})
        self.assertFalse(Duty.objects.exists())

    def test_editing_without_change_is_not_a_duplicate(self):
        record = self.duty()

        self.client.post(reverse("workshop"), {
            "action": "update_item", "edit": "duty", "item": record.pk,
            "duty-shift": self.shift.pk, "duty-weekday": 1,
            "duty-teacher": self.teacher.pk,
        })

        self.assertEqual(Duty.objects.count(), 1)

    def test_teacher_removal_removes_duty(self):
        spare = Teacher.objects.create(teacher_name="Свободный С. С.")
        self.duty(teacher=spare)
        spare.delete()  # у преподавателя с парами удаление запрещено (PROTECT)

        self.assertFalse(Duty.objects.exists())

    # --- показ ---

    def groups_html(self, date_iso):
        self.client.force_login(self.user)

        with fake_today(MONDAY):
            return self.client.get(
                reverse("groups"), {"date": date_iso}
            ).content.decode()

    def test_groups_page_shows_duty_of_the_weekday(self):
        self.duty(weekday=1)
        self.duty(weekday=2, teacher=self.other)

        monday = self.groups_html(self.WEEK)
        tuesday = self.groups_html("2026-10-20")

        self.assertIn("Дежурные:", monday)
        self.assertIn("1 смена", monday)
        self.assertIn("Иванов", monday)
        self.assertNotIn("Петров", monday)
        self.assertIn("Петров", tuesday)

    def test_groups_page_has_no_duty_line_without_duty(self):
        self.assertNotIn("Дежурные:", self.groups_html(self.WEEK))

    def test_no_duty_on_sunday(self):
        self.duty(weekday=1)

        self.assertNotIn("Дежурные:", self.groups_html("2026-10-25"))

    def test_calendar_shows_table_and_day_tooltips(self):
        self.duty(weekday=1)
        self.client.force_login(self.user)

        with fake_today(MONDAY):
            html = self.client.get(
                reverse("calendar"), {"year": 2026, "month": 10}
            ).content.decode()

        self.assertIn("Дежурные преподаватели", html)
        self.assertIn("Понедельник", html)
        self.assertIn('title="Дежурные. 1 смена:', html)
        # Подсказку получают только понедельники (на экране их 5; праздничный
        # понедельник, если он случится, подсказку не получает)
        self.assertGreaterEqual(html.count('title="Дежурные. '), 4)
        self.assertLessEqual(html.count('title="Дежурные. '), 5)

    def test_calendar_without_duty_has_no_table(self):
        self.client.force_login(self.user)

        with fake_today(MONDAY):
            html = self.client.get(
                reverse("calendar"), {"year": 2026, "month": 10}
            ).content.decode()

        self.assertNotIn("Дежурные преподаватели", html)
        self.assertNotIn('title="Дежурные.', html)

    def test_duty_text_helper(self):
        from .duty import duty_for_weekday, duty_text

        self.duty(weekday=4)
        self.duty(weekday=4, teacher=self.other)

        text = duty_text(duty_for_weekday(4))

        self.assertTrue(text.startswith("1 смена: "))
        self.assertIn(self.other.teacher_name, text)
        self.assertEqual(duty_for_weekday(5), [])


class WeekBase(BaseTestCase):
    """Общее для проверок верхней и нижней недели.

    Семестр с 1 сентября: неделя 12 октября — верхняя, 19 октября — нижняя.
    В слоте «понедельник, пара 1» вместо обычной пары стоят две:
    «Математика» (верхняя) и «Физика» (нижняя).
    """

    UPPER_WEEK = date(2026, 10, 12)
    LOWER_WEEK = date(2026, 10, 19)

    def setUp(self):
        self.semester = Semester.objects.create(
            semester_number=1,
            start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 31),
        )
        self.physics = make_pair(self.group, self.teacher2(), "Физика")
        Day.objects.filter(group=self.group).delete()
        self.upper = self.put(self.pair, 1)
        self.lower = self.put(self.physics, 2)

    def teacher2(self):
        return make_teacher("Петров П. П.", "teacherpetrov@gmail.com")

    def put(self, pair, week, group=None, number=1, weekday=1):
        return Day.objects.create(
            group=group or self.group,
            pair=pair,
            pair_number=number,
            weekday=Weekday.objects.get(pk=weekday),
            week=week,
        )


class WeekKindTests(WeekBase):
    def test_no_semester_means_upper(self):
        from .weeks import WEEK_UPPER, week_kind

        Semester.objects.all().delete()

        self.assertEqual(week_kind(self.LOWER_WEEK), WEEK_UPPER)

    def test_first_week_is_upper_and_they_alternate(self):
        from .weeks import WEEK_LOWER, WEEK_UPPER, week_kind

        self.assertEqual(week_kind(date(2026, 9, 1)), WEEK_UPPER)
        self.assertEqual(week_kind(date(2026, 9, 6)), WEEK_UPPER)
        self.assertEqual(week_kind(date(2026, 9, 7)), WEEK_LOWER)
        self.assertEqual(week_kind(self.UPPER_WEEK), WEEK_UPPER)
        self.assertEqual(week_kind(self.LOWER_WEEK), WEEK_LOWER)

    def test_whole_week_has_one_kind(self):
        from .weeks import week_kind

        kinds = {
            week_kind(self.LOWER_WEEK + timedelta(days=offset))
            for offset in range(7)
        }

        self.assertEqual(len(kinds), 1)

    def test_swap_flips_the_weeks(self):
        from .weeks import WEEK_LOWER, WEEK_UPPER, week_kind

        self.semester.swap_weeks = True
        self.semester.save()

        self.assertEqual(week_kind(date(2026, 9, 1)), WEEK_LOWER)
        self.assertEqual(week_kind(self.LOWER_WEEK), WEEK_UPPER)

    def test_date_outside_semesters_uses_the_nearest_one(self):
        from .weeks import WEEK_LOWER, WEEK_UPPER, week_kind

        # Каникулы после семестра: счёт недель идёт дальше
        self.assertIn(
            week_kind(date(2027, 1, 20)), (WEEK_UPPER, WEEK_LOWER)
        )
        # До начала семестра — тоже от его первой недели
        self.assertEqual(week_kind(date(2026, 8, 25)), WEEK_LOWER)

    def test_compatible(self):
        from .weeks import compatible

        self.assertTrue(compatible(0, 0))
        self.assertTrue(compatible(0, 1))
        self.assertTrue(compatible(2, 0))
        self.assertTrue(compatible(1, 1))
        self.assertFalse(compatible(1, 2))

    def test_model_allows_both_weeks_but_not_duplicates(self):
        from django.db import IntegrityError, transaction

        self.assertEqual(Day.objects.filter(group=self.group).count(), 2)

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.put(self.physics, 2)

    def test_model_rejects_unknown_week(self):
        from django.db import IntegrityError, transaction

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.put(self.pair, 3, number=2)


class WeekScheduleTests(WeekBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user)

    def halves(self, html):
        """Половинки ячейки: [(текст, текущая неделя)]."""
        parts = re.split(r'class="pair-half(?=[ "])', html)[1:]

        return [
            (part.split("</article>")[0], part.startswith(" is-current"))
            for part in parts
        ]

    def group_page(self, week):
        with fake_today(week):
            return self.client.get(
                reverse("group_schedule", args=[self.group.pk]),
                {"date": week.isoformat()},
            ).content.decode()

    def test_both_halves_are_shown(self):
        html = self.group_page(self.LOWER_WEEK)

        self.assertIn("Математика", html)
        self.assertIn("Физика", html)
        self.assertEqual(len(self.halves(html)), 2)

    def test_current_week_half_is_highlighted(self):
        lower = self.halves(self.group_page(self.LOWER_WEEK))
        upper = self.halves(self.group_page(self.UPPER_WEEK))

        self.assertEqual([flag for _text, flag in lower].count(True), 1)
        current = [text for text, flag in lower if flag][0]
        self.assertIn("Физика", current)
        self.assertNotIn("Математика", current)

        current = [text for text, flag in upper if flag][0]
        self.assertIn("Математика", current)
        self.assertNotIn("Физика", current)

    def test_window_is_shown_as_window(self):
        self.upper.delete()

        html = self.group_page(self.UPPER_WEEK)
        halves = self.halves(html)

        self.assertEqual(len(halves), 2)
        self.assertIn("окно", halves[0][0])
        self.assertTrue(halves[0][1])
        self.assertIn("Физика", halves[1][0])

    def test_plain_cell_has_no_halves(self):
        self.upper.delete()
        self.lower.delete()
        self.put(self.pair, 0)

        html = self.group_page(self.LOWER_WEEK)

        self.assertNotIn('class="pair-half', html)
        self.assertIn("Математика", html)

    def test_overview_shows_both_halves(self):
        with fake_today(self.LOWER_WEEK):
            html = self.client.get(
                reverse("groups"), {"date": self.LOWER_WEEK.isoformat()}
            ).content.decode()

        self.assertIn("Математика", html)
        self.assertIn("Физика", html)
        self.assertEqual(len(self.halves(html)), 2)

    def test_pages_have_no_week_or_status_captions(self):
        # Отмена текущей половинки: цвет есть, подписи «Отмена» нет
        self.client.force_login(self.admin)

        with fake_today(self.LOWER_WEEK):
            self.client.post(
                reverse("group_change", args=[self.group.pk]),
                {"kind": "cancel", "date": self.LOWER_WEEK.isoformat(),
                 "number": 1},
            )

        self.assertEqual(ScheduleChange.objects.count(), 1)

        group_html = self.group_page(self.LOWER_WEEK)

        with fake_today(self.LOWER_WEEK):
            overview_html = self.client.get(
                reverse("groups"), {"date": self.LOWER_WEEK.isoformat()}
            ).content.decode()

        self.assertIn("is-cancel", group_html)

        for html in (group_html, overview_html):
            # подпись-расшифровка в легенде («сверху верхняя неделя…») есть
            # в pair_legend.html; здесь проверяем подписи на самих ячейках
            for caption in ("Отмена", "Замена", "Перенос", "Верхняя",
                            "Нижняя"):
                self.assertNotIn(caption, html)

            self.assertNotIn("status-badge", html)
            self.assertNotIn("week-tag", html)

    def test_room_has_its_own_column_and_legend_is_shown(self):
        Day.objects.filter(group=self.group, week=2).update(room="204")

        html = self.group_page(self.LOWER_WEEK)

        self.assertIn('class="pair-room-cell"', html)
        self.assertIn("каб. 204", html)
        self.assertEqual(html.count('class="pair-legend"'), 1)
        self.assertLess(html.index("Физика"), html.index('class="pair-legend"'))

        for caption in ("замена", "отмена", "перенос на этот день"):
            self.assertIn(caption, html)

    def test_edit_mode_has_actions_only_on_current_half(self):
        self.client.force_login(self.admin)

        with fake_today(self.LOWER_WEEK):
            html = self.client.get(
                reverse("group_schedule", args=[self.group.pk]),
                {"date": self.LOWER_WEEK.isoformat(), "edit": 1},
            ).content.decode()

        halves = self.halves(html)

        self.assertEqual(len(halves), 2)

        for text, current in halves:
            self.assertEqual("pair-actions" in text, current)

    def test_cancel_applies_to_current_week_pair(self):
        self.client.force_login(self.admin)

        with fake_today(self.LOWER_WEEK):
            response = self.client.post(
                reverse("group_change", args=[self.group.pk]),
                {"kind": "cancel", "date": self.LOWER_WEEK.isoformat(),
                 "number": 1},
            )

        self.assertEqual(response.status_code, 302)
        change = ScheduleChange.objects.get()
        self.assertEqual(change.pair_id, self.physics.pk)

    def test_teacher_sees_only_the_current_week(self):
        from .changes import teacher_lessons

        def lessons(teacher, day):
            records = list(Day.objects.filter(
                pair__teacher=teacher
            ).select_related("group", "group__shift", "pair", "pair__teacher"))

            return teacher_lessons(teacher.pk, [day], records, [])[day]

        monday_lower = self.LOWER_WEEK
        monday_upper = self.UPPER_WEEK

        self.assertEqual(lessons(self.teacher, monday_upper)[0]["subject"],
                         "Математика")
        self.assertEqual(lessons(self.teacher, monday_lower), [])
        self.assertEqual(lessons(self.physics.teacher, monday_lower)[0]
                         ["subject"], "Физика")
        self.assertEqual(lessons(self.physics.teacher, monday_upper), [])

    def test_teacher_conflict_ignores_other_week(self):
        from .changes import teacher_conflict

        # Математика стоит на верхней неделе: на нижней преподаватель свободен
        self.assertIsNone(
            teacher_conflict(self.teacher.pk, self.LOWER_WEEK, 1, [])
        )
        self.assertEqual(
            teacher_conflict(self.teacher.pk, self.UPPER_WEEK, 1, []),
            "А-01",
        )

    def test_pair_teacher_conflict_respects_weeks(self):
        from .workshop_edit import pair_teacher_conflict

        # Физика (нижняя) → преподаватель Математики (верхняя): не пересекаются
        self.assertEqual(
            pair_teacher_conflict(self.physics, self.teacher), ""
        )

        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        self.put(make_pair(other, self.teacher, "Химия"), 2, group=other)

        # А у Химии нижняя неделя: теперь пересечение есть
        self.assertIn(
            "Б-02", pair_teacher_conflict(self.physics, self.teacher)
        )


class WeekDiaryTests(WeekBase):
    def test_week_lessons_follow_the_week(self):
        from diary.lessons import week_lessons

        def subjects(monday):
            week = week_lessons(self.group.pk, monday)

            return [lesson["subject"] for lesson in week[0][1]]

        self.assertEqual(subjects(self.UPPER_WEEK), ["Математика"])
        self.assertEqual(subjects(self.LOWER_WEEK), ["Физика"])

    def test_teacher_day_lessons_follow_the_week(self):
        from diary.lessons import teacher_day_lessons

        self.assertEqual(
            [item["subject"] for item in
             teacher_day_lessons(self.teacher.pk, self.UPPER_WEEK)],
            ["Математика"],
        )
        self.assertEqual(
            teacher_day_lessons(self.teacher.pk, self.LOWER_WEEK), []
        )
        self.assertEqual(
            [item["subject"] for item in
             teacher_day_lessons(self.physics.teacher.pk, self.LOWER_WEEK)],
            ["Физика"],
        )

    def test_swap_moves_lessons_to_the_other_week(self):
        from diary.lessons import week_lessons

        self.semester.swap_weeks = True
        self.semester.save()

        week = week_lessons(self.group.pk, self.UPPER_WEEK)

        self.assertEqual([x["subject"] for x in week[0][1]], ["Физика"])


class WeekEditorTests(WeekBase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.admin)
        self.url = reverse("group_edit", args=[self.group.pk])

    def slot(self):
        return {
            day.week: day for day in Day.objects.filter(
                group=self.group, weekday_id=1, pair_number=1
            )
        }

    def post(self, **data):
        return self.client.post(self.url, data)

    def test_editor_shows_both_cells_of_a_split_slot(self):
        response = self.client.get(self.url)
        row = response.context["edit_days"][0]["rows"][0]

        self.assertTrue(row["split"])
        self.assertEqual(row["selected"], self.pair.pk)
        self.assertEqual(row["selected2"], self.physics.pk)
        self.assertContains(response, 'name="split_1_1"')
        self.assertContains(response, 'name="cell2_1_1"')
        self.assertContains(response, "нижняя неделя")

    def test_plain_slot_is_not_split(self):
        self.upper.delete()
        self.lower.delete()
        self.put(self.pair, 0)

        row = self.client.get(self.url).context["edit_days"][0]["rows"][0]

        self.assertFalse(row["split"])

    def test_split_a_plain_cell(self):
        self.upper.delete()
        self.lower.delete()
        self.put(self.pair, 0)

        response = self.post(
            cell_1_1=self.pair.pk, cell2_1_1=self.physics.pk, split_1_1="1"
        )

        self.assertEqual(response.status_code, 302)
        slot = self.slot()
        self.assertEqual(set(slot), {1, 2})
        self.assertEqual(slot[1].pair_id, self.pair.pk)
        self.assertEqual(slot[2].pair_id, self.physics.pk)

    def test_unsplit_returns_to_every_week(self):
        response = self.post(
            cell_1_1=self.pair.pk, cell2_1_1=self.physics.pk, split_1_1="0"
        )

        self.assertEqual(response.status_code, 302)
        slot = self.slot()
        self.assertEqual(set(slot), {0})
        self.assertEqual(slot[0].pair_id, self.pair.pk)

    def test_same_pair_in_both_halves_is_refused(self):
        response = self.post(
            cell_1_1=self.pair.pk, cell2_1_1=self.pair.pk, split_1_1="1"
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "должны отличаться")
        self.assertEqual(set(self.slot()), {1, 2})
        self.assertEqual(self.slot()[2].pair_id, self.physics.pk)

    def test_window_on_the_upper_week(self):
        response = self.post(
            cell_1_1="", cell2_1_1=self.physics.pk, split_1_1="1"
        )

        self.assertEqual(response.status_code, 302)
        slot = self.slot()
        self.assertEqual(set(slot), {2})

    def test_window_on_the_lower_week(self):
        response = self.post(
            cell_1_1=self.pair.pk, cell2_1_1="", split_1_1="1"
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(set(self.slot()), {1})
        row = self.client.get(self.url).context["edit_days"][0]["rows"][0]
        self.assertTrue(row["split"])
        self.assertIsNone(row["selected2"])

    def test_clearing_both_removes_the_slot(self):
        self.post(cell_1_1="", cell2_1_1="", split_1_1="1")

        self.assertEqual(self.slot(), {})

    def test_old_form_without_split_fields_keeps_the_lower_pair(self):
        response = self.post(cell_1_1=self.pair.pk)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.slot()[2].pair_id, self.physics.pk)

    def test_rooms_are_kept_per_week(self):
        self.post(
            cell_1_1=self.pair.pk, cell2_1_1=self.physics.pk, split_1_1="1",
            room_1_1="301", room2_1_1="302",
        )

        slot = self.slot()

        self.assertEqual(slot[1].room, "301")
        self.assertEqual(slot[2].room, "302")

    def test_error_keeps_what_was_typed(self):
        response = self.post(
            cell_1_1=self.pair.pk, cell2_1_1=self.pair.pk, split_1_1="1",
            room2_1_1="Лаб",
        )

        row = response.context["edit_days"][0]["rows"][0]

        self.assertTrue(row["split"])
        self.assertEqual(row["room2"], "Лаб")

    def test_teacher_warning_only_for_overlapping_weeks(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        pair = make_pair(other, self.teacher, "Алгебра")
        self.put(pair, 1, group=other)

        # Математика (того же преподавателя) на нижней неделе — не мешает,
        # на верхней — мешает
        response = self.post(
            cell_1_1=self.physics.pk, cell2_1_1=self.pair.pk, split_1_1="1"
        )
        warnings = [
            str(m) for m in get_messages(response.wsgi_request)
            if m.level == message_levels.WARNING
        ]
        self.assertEqual(warnings, [])

        response = self.post(
            cell_1_1=self.pair.pk, cell2_1_1=self.physics.pk, split_1_1="1"
        )
        warnings = [
            str(m) for m in get_messages(response.wsgi_request)
            if m.level == message_levels.WARNING
        ]
        self.assertEqual(len(warnings), 1)
        self.assertIn("Б-02", warnings[0])

    def second_split(self):
        """Форма: первая ячейка дня остаётся разделённой, вторая — тоже."""
        return self.post(
            cell_1_1=self.pair.pk, cell2_1_1=self.physics.pk, split_1_1="1",
            cell_1_2=self.pair.pk, cell2_1_2=self.physics.pk, split_1_2="1",
        )

    def test_second_split_cell_in_a_day_is_refused(self):
        response = self.second_split()

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "только одна ячейка")
        self.assertFalse(
            Day.objects.filter(group=self.group, pair_number=2).exists()
        )

    def test_split_in_another_day_is_allowed(self):
        response = self.post(
            cell_1_1=self.pair.pk, cell2_1_1=self.physics.pk, split_1_1="1",
            cell_2_1=self.pair.pk, cell2_2_1=self.physics.pk, split_2_1="1",
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            Day.objects.filter(group=self.group, weekday_id=2).count(), 2
        )

    def test_moving_the_split_to_another_pair_is_allowed(self):
        response = self.post(
            cell_1_1=self.pair.pk, split_1_1="0",
            cell_1_2=self.pair.pk, cell2_1_2=self.physics.pk, split_1_2="1",
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(set(self.slot()), {0})
        self.assertEqual(
            {d.week for d in Day.objects.filter(
                group=self.group, weekday_id=1, pair_number=2)},
            {1, 2},
        )

    def test_old_data_with_two_split_cells_still_saves(self):
        self.put(self.pair, 1, number=2)
        self.put(self.physics, 2, number=2)

        response = self.second_split()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            Day.objects.filter(group=self.group, weekday_id=1).count(), 4
        )

    def test_switching_modes_does_not_hit_the_unique_constraint(self):
        for _ in range(2):
            self.post(
                cell_1_1=self.pair.pk, split_1_1="0"
            )
            self.assertEqual(set(self.slot()), {0})
            self.post(
                cell_1_1=self.pair.pk, cell2_1_1=self.physics.pk,
                split_1_1="1",
            )
            self.assertEqual(set(self.slot()), {1, 2})


class SemesterSwapTests(BaseTestCase):
    def setUp(self):
        self.client.force_login(self.admin)

    def test_checkbox_is_on_the_card_and_saved(self):
        response = self.client.get(reverse("workshop"))

        self.assertContains(response, 'name="semester-swap_weeks"')
        self.assertContains(response, "Первая неделя — нижняя")

        data = semester_data(1, "2026-09-01", "2026-12-31")
        data["semester-swap_weeks"] = "on"
        self.client.post(
            reverse("workshop"), {"action": "add_semester", **data}
        )

        self.assertTrue(Semester.objects.get().swap_weeks)

    def test_default_is_upper_first(self):
        self.client.post(reverse("workshop"), {
            "action": "add_semester",
            **semester_data(1, "2026-09-01", "2026-12-31"),
        })

        self.assertFalse(Semester.objects.get().swap_weeks)

    def test_label_mentions_swap(self):
        from .workshop_edit import item_label

        semester = Semester.objects.create(
            semester_number=2, start_date=date(2027, 2, 1),
            end_date=date(2027, 6, 30), swap_weeks=True,
        )

        self.assertIn("нижняя", item_label("semester", semester))


class WeekCsvTests(WeekBase):
    HEAD = "Группа;День недели;Номер пары;Предмет;Преподаватель"

    def load(self, text, **kw):
        from .csv_io import import_csv

        return import_csv("schedule", text.encode("utf-8"), **kw)

    def test_export_has_week_and_room_columns(self):
        from .csv_io import build_csv

        text = build_csv("schedule").decode("utf-8-sig")
        lines = text.strip().splitlines()

        self.assertTrue(lines[0].endswith(";Неделя;Кабинет"))
        self.assertIn(";верхняя;", text)
        self.assertIn(";нижняя;", text)

    def test_round_trip_changes_nothing(self):
        from .csv_io import build_csv

        report = self.load(build_csv("schedule").decode("utf-8-sig"))

        self.assertEqual(report["errors"], [])
        self.assertEqual(report["unchanged"], 2)
        self.assertEqual(Day.objects.filter(group=self.group).count(), 2)

    def test_old_file_without_columns_means_every_week(self):
        Day.objects.filter(group=self.group).delete()

        report = self.load(
            self.HEAD + "\nА-01;Понедельник;1;Математика;Иванов И. И.\n"
        )

        self.assertEqual(report["errors"], [])
        self.assertEqual(report["created"], 1)
        self.assertEqual(Day.objects.get(group=self.group).week, 0)

    def test_old_file_keeps_rooms(self):
        Day.objects.filter(group=self.group).update(room="Лаб")

        report = self.load(
            self.HEAD + ";Неделя\nА-01;Понедельник;1;Математика;"
            "Иванов И. И.;верхняя\n"
        )

        self.assertEqual(report["errors"], [])
        self.assertEqual(
            Day.objects.get(group=self.group, week=1).room, "Лаб"
        )

    def test_weeks_and_rooms_are_loaded(self):
        Day.objects.filter(group=self.group).delete()

        report = self.load(
            self.HEAD + ";Неделя;Кабинет\n"
            "А-01;Понедельник;1;Математика;Иванов И. И.;верхняя;301\n"
            "А-01;Понедельник;1;Физика;Петров П. П.;нижняя;302\n"
        )

        self.assertEqual(report["errors"], [])
        self.assertEqual(report["created"], 2)
        days = {d.week: d for d in Day.objects.filter(group=self.group)}
        self.assertEqual(days[1].room, "301")
        self.assertEqual(days[2].room, "302")

    def test_unknown_week_is_an_error(self):
        report = self.load(
            self.HEAD + ";Неделя\n"
            "А-01;Понедельник;1;Математика;Иванов И. И.;третья\n"
        )

        self.assertEqual(len(report["errors"]), 1)
        self.assertIn("Неделя", report["errors"][0])

    def test_mixing_every_week_with_halves_is_an_error(self):
        report = self.load(
            self.HEAD + "\nА-01;Понедельник;1;Математика;Иванов И. И.\n"
        )

        self.assertEqual(len(report["errors"]), 1)
        self.assertIn("другого вида недели", report["errors"][0])
        self.assertEqual(Day.objects.filter(group=self.group).count(), 2)

    def test_same_pair_on_both_weeks_is_an_error(self):
        report = self.load(
            self.HEAD + ";Неделя\n"
            "А-01;Понедельник;1;Физика;Петров П. П.;верхняя\n"
        )

        self.assertEqual(len(report["errors"]), 1)
        self.assertIn("одна и та же пара", report["errors"][0])

    def test_duplicate_row_with_same_week_is_an_error(self):
        report = self.load(
            self.HEAD + ";Неделя\n"
            "А-01;Понедельник;1;Математика;Иванов И. И.;верхняя\n"
            "А-01;Понедельник;1;Математика;Иванов И. И.;верхняя\n"
        )

        self.assertEqual(len(report["errors"]), 1)
        self.assertIn("повторяет", report["errors"][0])

    def test_second_split_cell_in_a_day_is_an_error(self):
        report = self.load(
            self.HEAD + ";Неделя\n"
            "А-01;Понедельник;2;Математика;Иванов И. И.;верхняя\n"
        )

        self.assertEqual(len(report["errors"]), 1)
        self.assertIn("только одна ячейка", report["errors"][0])
        self.assertFalse(
            Day.objects.filter(group=self.group, pair_number=2).exists()
        )

    def test_both_halves_of_one_new_split_cell_are_fine(self):
        report = self.load(
            self.HEAD + ";Неделя\n"
            "А-01;Вторник;1;Математика;Иванов И. И.;верхняя\n"
            "А-01;Вторник;1;Физика;Петров П. П.;нижняя\n"
        )

        self.assertEqual(report["errors"], [])
        self.assertEqual(report["created"], 2)

    def test_split_in_another_day_is_fine(self):
        report = self.load(
            self.HEAD + ";Неделя\n"
            "А-01;Вторник;2;Математика;Иванов И. И.;верхняя\n"
        )

        self.assertEqual(report["errors"], [])

    def test_old_data_with_two_split_cells_still_round_trips(self):
        from .csv_io import build_csv

        self.put(self.pair, 1, number=2)
        self.put(self.physics, 2, number=2)

        report = self.load(build_csv("schedule").decode("utf-8-sig"))

        self.assertEqual(report["errors"], [])
        self.assertEqual(report["unchanged"], 4)

    def test_room_same_as_group_room_is_not_an_exception(self):
        self.group.room = "204"
        self.group.save()

        self.load(
            self.HEAD + ";Неделя;Кабинет\n"
            "А-01;Понедельник;1;Математика;Иванов И. И.;верхняя;204\n"
        )

        self.assertEqual(
            Day.objects.get(group=self.group, week=1).room, ""
        )

    def test_dry_run_changes_nothing(self):
        Day.objects.filter(group=self.group, week=2).delete()

        report = self.load(
            self.HEAD + ";Неделя\n"
            "А-01;Понедельник;1;Физика;Петров П. П.;нижняя\n",
            dry_run=True,
        )

        self.assertEqual(report["created"], 1)
        self.assertEqual(Day.objects.filter(group=self.group).count(), 1)

    def test_teacher_warning_ignores_other_weeks(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        make_pair(other, self.teacher, "Математика")

        # Нижняя неделя Б-02 и верхняя А-01 друг другу не мешают
        report = self.load(
            self.HEAD + ";Неделя\n"
            "Б-02;Понедельник;1;Математика;Иванов И. И.;нижняя\n"
        )

        self.assertEqual(report["errors"], [])
        self.assertEqual(report["warnings"], [])

    def test_teacher_warning_for_overlapping_weeks(self):
        other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        make_pair(other, self.teacher, "Математика")

        report = self.load(
            self.HEAD + ";Неделя\n"
            "Б-02;Понедельник;1;Математика;Иванов И. И.;каждая\n"
        )

        self.assertEqual(report["errors"], [])
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("Б-02", report["warnings"][0])


class ReferenceTests(BaseTestCase):
    """Справочник: сырые таблицы справочных данных."""

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("reference")

    def rows(self, tab, user=None):
        if user is not None:
            self.client.force_login(user)

        response = self.client.get(self.url, {"tab": tab})

        self.assertEqual(response.status_code, 200)

        return response, response.context["rows"]

    def texts(self, row):
        return [cell["text"] for cell in row["cells"]]

    def student(self, name="stud1"):
        from .models import ROLE_STUDENT

        user = get_user_model().objects.create_user(name, password=PASSWORD)
        Profile.objects.create(
            user=user, role=ROLE_STUDENT, group=self.group
        )

        return user

    # --- доступ ---

    def test_anonymous_is_redirected_to_login(self):
        self.client.logout()
        response = self.client.get(self.url)

        self.assertRedirects(
            response, f"{reverse('login')}?next={self.url}"
        )

    def test_every_role_can_open_every_tab(self):
        from .reference import TABS

        for user in (self.user, self.admin, self.teacher_user()):
            self.client.force_login(user)

            for key, label in TABS:
                response = self.client.get(self.url, {"tab": key})

                self.assertEqual(response.status_code, 200, (user, key))
                self.assertContains(response, "СПРАВОЧНИК")
                self.assertContains(response, label)

    def teacher_user(self):
        return Profile.objects.get(teacher=self.teacher).user

    def test_default_and_unknown_tab_show_groups(self):
        response = self.client.get(self.url)
        self.assertEqual(response.context["tab"], "groups")

        response = self.client.get(self.url, {"tab": "что-то"})
        self.assertEqual(response.context["tab"], "groups")

        response = self.client.get(self.url, {"tab": "<script>"})
        self.assertEqual(response.context["tab"], "groups")
        self.assertNotContains(response, "<script>alert")

    def test_menu_link_and_zone(self):
        response = self.client.get(self.url)

        self.assertContains(response, f'href="{self.url}"')
        self.assertContains(response, "Справочник")
        self.assertEqual(response.context["nav_zone"], "common")
        self.assertEqual(response.context["nav_current"], "reference")

    # --- без личных данных ---

    def test_no_personal_data_in_any_tab(self):
        from .reference import TABS

        self.student()
        Duty.objects.create(shift=self.shift, weekday=1, teacher=self.teacher)
        self.client.force_login(self.admin)

        for key, _label in TABS:
            html = self.client.get(self.url, {"tab": key}).content.decode()

            self.assertNotIn("teacherivanov@gmail.com", html, key)
            self.assertNotIn("stud1", html, key)

    # --- группы ---

    def test_groups_tab(self):
        self.student("stud1")
        self.student("stud2")
        self.group.room = "204"
        self.group.group_curator = self.teacher
        self.group.save()

        _response, rows = self.rows("groups")

        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(
            self.texts(row),
            ["А-01", "1", "1", "Иванов И. И.", "ТТ — Тестовый факультет", "204",
             "2", "1"],
        )
        self.assertEqual(
            row["cells"][0]["url"],
            reverse("group_card", kwargs={"group_id": self.group.pk}),
        )
        self.assertEqual(
            row["cells"][3]["url"],
            reverse("teacher_card", kwargs={"teacher_id": self.teacher.pk}),
        )

    def test_groups_are_sorted_by_name(self):
        Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        Group.objects.create(
            group_tag=self.faculty,
            group_name="А-00", group_course=self.course, shift=self.shift
        )

        _response, rows = self.rows("groups")

        self.assertEqual(
            [self.texts(row)[0] for row in rows], ["А-00", "А-01", "Б-02"]
        )

    def test_numbers_carry_numeric_sort_values(self):
        for _ in range(11):
            self.student("s%d" % _)

        _response, rows = self.rows("groups")
        cell = rows[0]["cells"][6]

        self.assertEqual(cell["text"], "11")
        self.assertEqual(cell["sort"], 11)

    def test_group_tag_is_shown(self):
        tag = GroupTag.objects.create(code=tag_code("ИС"), tag_name="ИС", tag_color="#336699")
        self.group.group_tag = tag
        self.group.save()

        _response, rows = self.rows("groups")

        self.assertEqual(self.texts(rows[0])[4], f"{tag.code} — ИС")

    # --- преподаватели ---

    def test_teachers_tab(self):
        self.group.group_curator = self.teacher
        self.group.save()
        Duty.objects.create(shift=self.shift, weekday=1, teacher=self.teacher)
        Duty.objects.create(shift=self.shift, weekday=3, teacher=self.teacher)
        other = make_teacher("Петров П. П.", "teacherpetrov@gmail.com")

        _response, rows = self.rows("teachers")

        self.assertEqual(
            [self.texts(row)[0] for row in rows],
            ["Иванов И. И.", "Петров П. П."],
        )
        self.assertEqual(
            self.texts(rows[0]), ["Иванов И. И.", "", "А-01", "1", "Пн, Ср"]
        )
        self.assertEqual(self.texts(rows[1])[3], "0")
        self.assertEqual(other.teacher_name, "Петров П. П.")

    # --- предметы ---

    def test_subjects_tab(self):
        Pair.objects.filter(pk=self.pair.pk).update(
            description="Алгебра и начала анализа " * 10
        )
        second = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )
        PairGroup.objects.create(pair=self.pair, group=second)

        _response, rows = self.rows("subjects")

        self.assertEqual(len(rows), 1)
        values = self.texts(rows[0])
        self.assertEqual(values[0], "Математика")
        self.assertEqual(values[1], "Иванов И. И.")
        self.assertEqual(values[2], "ТТ, 1 курс")
        self.assertEqual(values[3], "А-01, Б-02")
        self.assertTrue(values[4].endswith("…"))
        self.assertLessEqual(len(values[4]), 81)
        # Полный текст — в подсказке
        self.assertGreater(len(rows[0]["cells"][4]["title"]), 80)

    # --- кабинеты ---

    def test_rooms_tab_merges_spellings_and_counts_special(self):
        self.group.room = "204"
        self.group.save()
        Day.objects.filter(group=self.group).update(room=" 204 ")
        Day.objects.create(
            group=self.group, pair=self.pair, pair_number=2,
            weekday=Weekday.objects.get(pk=1), room="Спортзал",
        )

        _response, rows = self.rows("rooms")

        by_room = {self.texts(row)[0]: self.texts(row) for row in rows}

        self.assertEqual(set(by_room), {"204", "Спортзал"})
        self.assertEqual(by_room["204"][1], "А-01")
        self.assertEqual(by_room["204"][3], "1")
        self.assertEqual(by_room["Спортзал"][1], "")
        self.assertEqual(by_room["Спортзал"][2], "А-01")
        self.assertEqual(by_room["Спортзал"][4], "1")

    def test_rooms_are_in_natural_order(self):
        for number, name in enumerate(("10", "9", "2а", "Актовый"), start=2):
            Group.objects.create(
                group_tag=self.faculty,
                group_name=f"Г-{number}", group_course=self.course,
                shift=self.shift, room=name,
            )

        _response, rows = self.rows("rooms")

        self.assertEqual(
            [self.texts(row)[0] for row in rows],
            ["2а", "9", "10", "Актовый"],
        )

    def test_rooms_tab_is_empty_without_rooms(self):
        response, rows = self.rows("rooms")

        self.assertEqual(rows, [])
        self.assertContains(response, "пока пусто")

    # --- дежурные ---

    def test_duty_tab(self):
        Duty.objects.create(shift=self.shift, weekday=3, teacher=self.teacher)
        Duty.objects.create(shift=self.shift, weekday=1, teacher=self.teacher)

        _response, rows = self.rows("duty")

        self.assertEqual(
            [self.texts(row)[:2] for row in rows],
            [["Понедельник", "1"], ["Среда", "1"]],
        )
        self.assertEqual(rows[0]["cells"][0]["sort"], 1)
        self.assertEqual(rows[0]["cells"][2]["text"], "Иванов И. И.")

    # --- ссылки «Изменить» только у администратора ---

    def test_edit_links_only_for_admin(self):
        Duty.objects.create(shift=self.shift, weekday=1, teacher=self.teacher)

        for tab, key in (
            ("groups", "group"), ("subjects", "pair"), ("duty", "duty"),
        ):
            response, rows = self.rows(tab, user=self.admin)

            self.assertTrue(response.context["can_edit"], tab)
            self.assertContains(response, "Изменить")
            self.assertIn(f"edit={key}", rows[0]["edit_url"])
            self.assertIn("item=", rows[0]["edit_url"])

            response, rows = self.rows(tab, user=self.user)

            self.assertFalse(response.context["can_edit"], tab)
            self.assertNotContains(response, "Изменить")
            self.assertEqual(rows[0]["edit_url"], "")

    def test_edit_link_opens_the_workshop_card(self):
        _response, rows = self.rows("groups", user=self.admin)

        response = self.client.get(rows[0]["edit_url"])

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "А-01")

    def test_teachers_and_rooms_have_no_edit_column(self):
        self.group.room = "204"
        self.group.save()

        for tab in ("teachers", "rooms"):
            response, _rows = self.rows(tab, user=self.admin)

            self.assertFalse(response.context["can_edit"], tab)

    # --- разметка и скрипт ---

    def test_page_is_wired_for_search_and_sorting(self):
        response = self.client.get(self.url)

        self.assertContains(response, "data-filter")
        self.assertContains(response, "data-filter-input")
        self.assertContains(response, "data-sortable")
        self.assertContains(response, 'data-sort="number"')
        self.assertContains(response, 'data-sort-value="')
        # Поиск идёт по тексту ячеек, а не по кнопке «Изменить»
        self.client.force_login(self.admin)
        response = self.client.get(self.url)
        values = re.findall(
            r'data-filter-text="([^"]*)"', response.content.decode()
        )

        self.assertEqual(values, ["А-01 1 1 ТТ — Тестовый факультет 0 1"])

    def test_script_has_sorting(self):
        path = Path(settings.BASE_DIR) / "schedule" / "static" / "filter.js"
        text = path.read_text(encoding="utf-8")

        self.assertIn("table[data-sortable]", text)
        self.assertIn("data-sort-value", text)
        self.assertIn("data-filter-count", text)

    def test_html_is_escaped(self):
        Group.objects.create(
            group_tag=self.faculty,
            group_name="<b>x</b>", group_course=self.course,
            shift=self.shift,
        )

        response = self.client.get(self.url)

        self.assertNotContains(response, "<b>x</b>")
        self.assertContains(response, "&lt;b&gt;x&lt;/b&gt;")

    def test_query_count_does_not_grow_with_rows(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                for tab in ("groups", "teachers", "subjects", "rooms"):
                    self.client.get(self.url, {"tab": tab})

            return len(queries)

        before = count()

        for number in range(10):
            group = Group.objects.create(
                group_tag=self.faculty,
                group_name=f"Н-{number}", group_course=self.course,
                shift=self.shift, room=str(300 + number),
                group_curator=self.teacher,
            )
            PairGroup.objects.create(pair=self.pair, group=group)
            Day.objects.create(
                group=group, pair=self.pair, pair_number=1,
                weekday=Weekday.objects.get(pk=2), room="Лаб",
            )

        self.assertLessEqual(count(), before + 2)


class CsvFormulaTests(BaseTestCase):
    """Значения, похожие на формулы, не должны выполняться в Excel."""

    def test_csv_safe(self):
        from .csv_io import csv_safe

        for text in ("=1+1", "+7", "-x", "@a", "\tx", "\rx"):
            self.assertEqual(csv_safe(text), "'" + text)

        for text in ("Математика", "", "a=b", "it's", "'уже", "1-2"):
            self.assertEqual(csv_safe(text), text)

        self.assertEqual(csv_safe(3), 3)
        self.assertIsNone(csv_safe(None))

    def test_csv_unsafe_reverses_only_what_the_export_added(self):
        from .csv_io import csv_safe, csv_unsafe

        for text in ("=1+1", "+7", "-x", "@a"):
            self.assertEqual(csv_unsafe(csv_safe(text)), text)

        for text in ("'abc", "it's", "'", "Математика", "'1"):
            self.assertEqual(csv_unsafe(text), text)

    def test_export_escapes_formulas(self):
        from .csv_io import build_csv

        Teacher.objects.create(teacher_name='=HYPERLINK("http://x","y")')
        Teacher.objects.create(teacher_name="@SUM(1)")

        text = build_csv("teachers").decode("utf-8-sig")
        first_cells = [
            line.split(";")[0].lstrip('"') for line in text.splitlines()[1:]
        ]

        self.assertFalse(
            [cell for cell in first_cells if cell[:1] in "=+-@"], first_cells
        )
        self.assertIn("'=HYPERLINK", text)
        self.assertIn("'@SUM(1)", text)

    def test_export_then_import_keeps_the_name(self):
        from .csv_io import _read_rows, build_csv

        Teacher.objects.create(teacher_name="=Иванов")

        text = build_csv("teachers").decode("utf-8-sig")
        rows = _read_rows(text, ["ФИО", "Тег"])
        names = [data["ФИО"] for _line, data in rows]

        self.assertIn("=Иванов", names)

    def test_diary_export_goes_through_the_same_guard(self):
        from .csv_io import build_csv

        pair = make_pair(self.group, self.teacher, "-Алгебра")

        from diary.models import Mark

        student = get_user_model().objects.create_user(
            "stud@gmail.com", password=PASSWORD
        )
        Mark.objects.create(
            student=student, pair=pair, lesson_date=MONDAY, pair_number=1,
            kind="score", score=80, teacher=self.teacher,
        )

        text = build_csv("diary").decode("utf-8-sig")

        self.assertIn("'-Алгебра", text)


class EnvSettingsTests(TestCase):
    def test_env_bool(self):
        from config.env import env_bool

        self.assertTrue(env_bool({}, "X", True))
        self.assertFalse(env_bool({}, "X", False))

        for word in ("1", "true", "YES", " on "):
            self.assertTrue(env_bool({"X": word}, "X", False), word)

        for word in ("0", "false", "No", "off", ""):
            self.assertFalse(env_bool({"X": word}, "X", True), word)

    def test_env_bool_rejects_a_typo(self):
        from config.env import env_bool

        with self.assertRaises(ValueError):
            env_bool({"X": "flase"}, "X", True)

    def test_env_list(self):
        from config.env import env_list

        self.assertEqual(env_list({}, "H"), [])
        self.assertEqual(
            env_list({"H": "a.kz, b.kz,, c.kz "}, "H"), ["a.kz", "b.kz", "c.kz"]
        )

    def load_settings(self, **env):
        """Настройки в чистом процессе (без «test» в argv): (код, вывод)."""
        import os
        import subprocess
        import sys

        clean = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("DJANGO_", "DB_"))
        }
        clean.update(env)
        code = (
            "import sys; sys.path.insert(0, %r);"
            "import config.settings as s;"
            "print(s.DEBUG, s.SESSION_COOKIE_SECURE, s.CSRF_COOKIE_SECURE,"
            " s.ALLOWED_HOSTS, s.DATABASES['default']['NAME'],"
            " s.SECRET_KEY[:6])" % str(settings.BASE_DIR)
        )
        result = subprocess.run(
            [sys.executable, "-c", code], env=clean, capture_output=True,
            text=True, cwd=str(settings.BASE_DIR),
        )

        return result.returncode, result.stdout.strip(), result.stderr

    def test_defaults_are_the_development_mode(self):
        code, out, _err = self.load_settings()

        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("True False False []"))
        self.assertIn("schedule_db", out)

    def test_production_needs_its_own_secret_key(self):
        code, _out, err = self.load_settings(DJANGO_DEBUG="0")

        self.assertNotEqual(code, 0)
        self.assertIn("DJANGO_SECRET_KEY", err)

    def test_production_needs_allowed_hosts(self):
        code, _out, err = self.load_settings(
            DJANGO_DEBUG="0", DJANGO_SECRET_KEY="x" * 50
        )

        self.assertNotEqual(code, 0)
        self.assertIn("DJANGO_ALLOWED_HOSTS", err)

    def test_production_is_secure_by_default(self):
        code, out, _err = self.load_settings(
            DJANGO_DEBUG="0", DJANGO_SECRET_KEY="secret-" + "x" * 40,
            DJANGO_ALLOWED_HOSTS="site.kz,www.site.kz", DB_NAME="prod_db",
        )

        self.assertEqual(code, 0, _err)
        self.assertEqual(
            out, "False True True ['site.kz', 'www.site.kz'] prod_db secret"
        )

    def test_https_can_be_switched_off_explicitly(self):
        code, out, _err = self.load_settings(
            DJANGO_DEBUG="0", DJANGO_SECRET_KEY="secret-" + "x" * 40,
            DJANGO_ALLOWED_HOSTS="site.kz", DJANGO_HTTPS="0",
        )

        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("False False False"))

    def test_typo_in_debug_is_an_error(self):
        code, _out, err = self.load_settings(DJANGO_DEBUG="flase")

        self.assertNotEqual(code, 0)
        self.assertIn("DJANGO_DEBUG", err)

    def test_readme_documents_the_variables(self):
        text = (Path(settings.BASE_DIR) / "README.md").read_text(
            encoding="utf-8"
        )

        for word in (
            "DJANGO_DEBUG", "DJANGO_SECRET_KEY", "DJANGO_ALLOWED_HOSTS",
            "DB_PASSWORD", "EMAIL_HOST_PASSWORD", "manage.py test",
            "manage.py migrate",
        ):
            self.assertIn(word, text)


class LoginHardeningTests(TestCase):
    """Подбор пароля с разных адресов и перебор почт с одного адреса."""

    EMAIL = "ivanpetrov77@gmail.com"

    def setUp(self):
        cache.clear()
        get_user_model().objects.create_user(self.EMAIL, password=PASSWORD)

    def tearDown(self):
        cache.clear()

    def login(self, email, password, ip):
        return self.client.post(
            reverse("login"), {"username": email, "password": password},
            REMOTE_ADDR=ip,
        )

    def test_limits_for_email_and_address_are_higher_than_for_the_pair(self):
        from .forms import (
            MAX_FAILED_LOGINS,
            MAX_FAILED_PER_EMAIL,
            MAX_FAILED_PER_IP,
        )

        self.assertGreater(MAX_FAILED_PER_EMAIL, MAX_FAILED_LOGINS)
        self.assertGreater(MAX_FAILED_PER_IP, MAX_FAILED_PER_EMAIL)

    def test_one_email_from_many_addresses_gets_locked(self):
        with mock.patch("schedule.forms.MAX_FAILED_PER_EMAIL", 3):
            for number in range(3):
                self.login(self.EMAIL, "wrong-password", f"10.0.0.{number}")

            # Четвёртый адрес с верным паролем: вход закрыт
            response = self.login(self.EMAIL, PASSWORD, "10.0.0.99")

        self.assertContains(response, "Слишком много неудачных попыток")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_one_address_with_many_emails_gets_locked(self):
        with mock.patch("schedule.forms.MAX_FAILED_PER_IP", 3):
            for number in range(3):
                self.login(f"nobody{number}@gmail.com", "x", "10.0.0.5")

            response = self.login(self.EMAIL, PASSWORD, "10.0.0.5")

            self.assertContains(response, "Слишком много неудачных попыток")

            # С другого адреса тот же человек входит спокойно
            response = self.login(self.EMAIL, PASSWORD, "10.0.0.6")

        self.assertEqual(response.status_code, 302)

    def test_successful_login_clears_the_email_counter(self):
        with mock.patch("schedule.forms.MAX_FAILED_PER_EMAIL", 3):
            self.login(self.EMAIL, "wrong-password", "10.0.1.1")
            self.login(self.EMAIL, "wrong-password", "10.0.1.2")
            self.assertEqual(
                self.login(self.EMAIL, PASSWORD, "10.0.1.3").status_code, 302
            )
            self.client.logout()

            self.login(self.EMAIL, "wrong-password", "10.0.1.4")
            self.login(self.EMAIL, "wrong-password", "10.0.1.5")
            response = self.login(self.EMAIL, PASSWORD, "10.0.1.6")

        self.assertEqual(response.status_code, 302)

    def test_pair_limit_still_works(self):
        from .forms import MAX_FAILED_LOGINS

        for _ in range(MAX_FAILED_LOGINS):
            self.login(self.EMAIL, "wrong-password", "10.0.2.1")

        response = self.login(self.EMAIL, PASSWORD, "10.0.2.1")

        self.assertContains(response, "Слишком много неудачных попыток")


class SubmitGuardTests(BaseTestCase):
    def test_script_is_loaded_on_every_page_with_the_menu(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("groups"))

        self.assertContains(response, "submit.js")

    def test_script_guards_post_forms(self):
        path = Path(settings.BASE_DIR) / "schedule" / "static" / "submit.js"
        text = path.read_text(encoding="utf-8")

        self.assertIn("data-submitting", text)
        self.assertIn("data-allow-resubmit", text)
        self.assertIn("pageshow", text)
        # Разблокировка через несколько секунд: скачивание не должно
        # оставить кнопки отключёнными навсегда
        self.assertIn("LOCK_MS", text)
