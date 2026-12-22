import re
from datetime import date
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from schedule.models import (
    Course,
    Group,
    GroupTag,
    Pair,
    PairGroup,
    Shift,
    Teacher,
)
from schedule.tests import tag_code


def make_pair(group, teacher, name):
    """Пара, привязанная к группе."""
    pair = Pair.objects.create(
        teacher=teacher, pair_name=name,
        faculty=group.group_tag, course=group.group_course,
    )
    PairGroup.objects.create(pair=pair, group=group)

    return pair

from .models import (
    MARK_ABSENT,
    MARK_ILL,
    MARK_SCORE,
    Mark,
)

PASSWORD = "Str0ng-pass-12345"
LESSON = date(2026, 10, 19)


class DiaryBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        course = Course.objects.create(course_id=1)
        shift = Shift.objects.create(shift_id=1)
        cls.faculty = GroupTag.objects.create(
            code="ТТ", tag_name="Тестовый факультет"
        )
        cls.group = Group.objects.create(
            group_tag=cls.faculty,
            group_name="А-01", group_course=course, shift=shift
        )
        cls.teacher = Teacher.objects.create(teacher_name="Иванов И. И.")
        cls.pair = make_pair(cls.group, cls.teacher, "Математика"
        )
        cls.student = get_user_model().objects.create_user(
            "student", password=PASSWORD
        )

    def mark(self, **fields):
        data = {
            "student": self.student,
            "pair": self.pair,
            "lesson_date": LESSON,
            "pair_number": 1,
            "kind": MARK_SCORE,
            "score": 85,
        }
        data.update(fields)

        return Mark.objects.create(**data)

    def rejected(self, **fields):
        try:
            with transaction.atomic():
                self.mark(**fields)
        except IntegrityError:
            return True

        return False


class MarkModelTests(DiaryBase):
    def test_score_label(self):
        self.assertEqual(self.mark().label, "85")
        self.assertEqual(self.mark(pair_number=2, score=0).label, "0")

    def test_absent_and_ill_labels(self):
        absent = self.mark(kind=MARK_ABSENT, score=None)
        ill = self.mark(kind=MARK_ILL, score=None, pair_number=2)

        self.assertEqual(absent.label, "Н")
        self.assertEqual(ill.label, "Б")

    def test_one_record_per_student_and_lesson(self):
        self.mark()

        self.assertTrue(self.rejected(score=90))

    def test_same_pair_may_stand_twice_in_a_day(self):
        self.mark(pair_number=1)
        self.mark(pair_number=2)

        self.assertEqual(Mark.objects.count(), 2)

    def test_other_student_or_date_is_a_different_record(self):
        other = get_user_model().objects.create_user("other", password=PASSWORD)
        self.mark()
        self.mark(student=other)
        self.mark(lesson_date=date(2026, 10, 20))

        self.assertEqual(Mark.objects.count(), 3)

    def test_database_rejects_score_out_of_range(self):
        self.assertTrue(self.rejected(score=101))
        self.assertTrue(self.rejected(score=-1))
        self.assertFalse(self.rejected(score=100, pair_number=2))
        self.assertFalse(self.rejected(score=0, pair_number=3))

    def test_database_rejects_score_without_points(self):
        self.assertTrue(self.rejected(score=None))

    def test_database_rejects_absent_with_points(self):
        self.assertTrue(self.rejected(kind=MARK_ABSENT, score=10))
        self.assertTrue(self.rejected(kind=MARK_ILL, score=0))

    def test_database_rejects_bad_pair_number(self):
        self.assertTrue(self.rejected(pair_number=0))
        self.assertTrue(self.rejected(pair_number=7))

    def test_clean_accepts_valid_records(self):
        Mark(
            student=self.student, pair=self.pair, lesson_date=LESSON,
            pair_number=1, kind=MARK_SCORE, score=50,
        ).clean()
        Mark(
            student=self.student, pair=self.pair, lesson_date=LESSON,
            pair_number=1, kind=MARK_ABSENT, score=None,
        ).clean()

    def test_clean_rejects_invalid_records(self):
        bad = (
            {"kind": MARK_SCORE, "score": None},
            {"kind": MARK_SCORE, "score": 101},
            {"kind": MARK_ABSENT, "score": 5},
            {"kind": "unknown", "score": None},
            {"kind": MARK_SCORE, "score": 5, "pair_number": 9},
        )

        for fields in bad:
            with self.subTest(fields=fields):
                data = {"pair_number": 1, **fields}

                with self.assertRaises(ValidationError):
                    Mark(
                        student=self.student, pair=self.pair,
                        lesson_date=LESSON, **data,
                    ).clean()

    def test_deleting_student_or_pair_removes_marks(self):
        self.mark()
        self.student.delete()
        self.assertEqual(Mark.objects.count(), 0)

        other = get_user_model().objects.create_user("other", password=PASSWORD)
        self.mark(student=other)
        self.pair.delete()
        self.assertEqual(Mark.objects.count(), 0)

    def test_deleting_a_substitute_teacher_keeps_the_mark(self):
        substitute = Teacher.objects.create(teacher_name="Замена З. З.")
        mark = self.mark(teacher=substitute)

        substitute.delete()
        mark.refresh_from_db()

        self.assertIsNone(mark.teacher_id)
        self.assertEqual(mark.score, 85)

    def test_related_names(self):
        mark = self.mark()

        self.assertEqual(list(self.student.diary_marks.all()), [mark])
        self.assertEqual(list(self.pair.diary_marks.all()), [mark])


class DiaryHookupTests(DiaryBase):
    def test_app_is_installed_and_routed(self):
        self.assertIn("diary", settings.INSTALLED_APPS)
        self.assertEqual(reverse("diary_home"), "/diary/")

    def test_diary_tables_come_from_migrations(self):
        # У дневника есть собственные миграции, отключать их для тестов не надо
        folder = Path(settings.BASE_DIR) / "diary" / "migrations"

        self.assertTrue(any(folder.glob("0*.py")))

    def test_home_needs_login(self):
        response = self.client.get(reverse("diary_home"))

        self.assertRedirects(
            response, f"{reverse('login')}?next={reverse('diary_home')}"
        )

    def test_home_opens_for_logged_in_user(self):
        self.client.force_login(self.student)

        response = self.client.get(reverse("diary_home"))

        self.assertEqual(response.status_code, 200)
        # Студенту — его дневник; выбор группы — преподавателю (diary/index.html)
        self.assertTemplateUsed(response, "diary/student.html")
        self.assertContains(response, "<h1>ДНЕВНИК</h1>", count=1)

    def test_model_is_in_admin(self):
        from django.contrib import admin

        self.assertIn(Mark, admin.site._registry)


# ---------------------------------------------------------------------------
# Раунд 8: таблица группы с вводом оценок, главная страница раздела
# ---------------------------------------------------------------------------

from unittest import mock

from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext

from schedule.dates import week_start
from schedule.models import (
    ROLE_STUDENT,
    ROLE_TEACHER,
    Calendar,
    Day,
    Profile,
    ScheduleChange,
    Weekday,
)

from .lessons import (
    can_grade,
    teacher_day_lessons,
    teaches_in_group,
    week_lessons,
)
from .views import parse_mark

TUESDAY = date(2026, 10, 20)
SUNDAY = date(2026, 10, 18)
AFTER = date(2026, 10, 26)  # «сегодня» после всех занятий в тестах
WEEK = "?date=2026-10-19"  # неделя с занятием: нужна, когда «сегодня» уже позже


def today_is(value):
    return mock.patch("django.utils.timezone.localdate", return_value=value)


def make_teacher_user(name, email):
    user = get_user_model().objects.create_user(
        email, email=email, password=PASSWORD
    )
    teacher = Teacher.objects.create(teacher_name=name)
    Profile.objects.create(user=user, role=ROLE_TEACHER, teacher=teacher)

    return user, teacher


def make_student(username, last_name, first_name, group):
    user = get_user_model().objects.create_user(
        username, last_name=last_name, first_name=first_name,
        password=PASSWORD,
    )
    Profile.objects.create(user=user, role=ROLE_STUDENT, group=group)

    return user


class LessonBase(DiaryBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        for number in range(1, 7):
            Weekday.objects.create(
                weekday_id=number, weekday_name=f"День {number}"
            )

        Day.objects.create(
            group=cls.group, pair=cls.pair, pair_number=1,
            weekday=Weekday.objects.get(pk=1),
        )

        cls.teacher_user = get_user_model().objects.create_user(
            "ivanov@gmail.com", password=PASSWORD
        )
        Profile.objects.create(
            user=cls.teacher_user, role=ROLE_TEACHER, teacher=cls.teacher
        )
        cls.other_user, cls.other_teacher = make_teacher_user(
            "Петров П. П.", "petrov@gmail.com"
        )
        cls.admin = get_user_model().objects.create_user(
            "boss", password=PASSWORD, is_staff=True
        )

        cls.anna = make_student("anna", "Яблокова", "Анна", cls.group)
        cls.boris = make_student("boris", "Борисов", "Борис", cls.group)
        cls.vera = make_student("vera", "Ветрова", "Вера", cls.group)

        other_group = Group.objects.create(
            group_tag=cls.faculty,
            group_name="Б-02", group_course=cls.group.group_course,
            shift=cls.group.shift,
        )
        cls.stranger = make_student("stranger", "Чужой", "Иван", other_group)

    def marks(self):
        return {
            mark.student_id: mark
            for mark in Mark.objects.filter(pair=self.pair)
        }

    def change(self, kind, day=LESSON, pair=None, number=1, **fields):
        calendar, _ = Calendar.objects.get_or_create(
            date=day, defaults={"weekday": day.isoweekday()}
        )

        return ScheduleChange.objects.create(
            calendar=calendar, group=fields.pop("group", self.group),
            pair=pair or self.pair,
            old_pair_number=number, change_type=kind, **fields
        )

    def lesson(self, day=LESSON, number=1, group=None):
        """Проведённое занятие группы в слоте (день, номер) или None."""
        group = group or self.group

        for current, lessons in week_lessons(group.pk, week_start(day)):
            if current != day:
                continue

            for lesson in lessons:
                if lesson["number"] == number:
                    return lesson

        return None


class ParseMarkTests(TestCase):
    def test_scores(self):
        for text, score in (("0", 0), ("85", 85), (" 100 ", 100), ("007", 7)):
            with self.subTest(text=text):
                self.assertEqual(parse_mark(text), (MARK_SCORE, score))

    def test_absent_and_ill_in_any_case_and_layout(self):
        for text in ("н", "Н", "H", "n", "н."):
            with self.subTest(text=text):
                self.assertEqual(parse_mark(text), (MARK_ABSENT, None))

        for text in ("б", "Б", "b", "B"):
            with self.subTest(text=text):
                self.assertEqual(parse_mark(text), (MARK_ILL, None))

    def test_empty_means_no_record(self):
        self.assertIsNone(parse_mark(""))
        self.assertIsNone(parse_mark("   "))
        self.assertIsNone(parse_mark(None))

    def test_bad_values_are_rejected(self):
        for text in ("101", "-1", "85.5", "abc", "н5", "٣", "1 0", "²"):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    parse_mark(text)


class LessonLookupTests(LessonBase):
    def test_regular_lesson_is_found(self):
        lesson = self.lesson()

        self.assertEqual(lesson["subject"], "Математика")
        self.assertEqual(lesson["teacher_id"], self.teacher.pk)
        self.assertEqual(lesson["group_id"], self.group.pk)

    def test_wrong_slot_is_not_found(self):
        self.assertIsNone(self.lesson(number=2))
        self.assertIsNone(self.lesson(day=TUESDAY))

    def test_cancelled_lesson_is_not_found(self):
        self.change("CANCEL")

        self.assertIsNone(self.lesson())

    def test_moved_lesson_exists_only_in_the_new_slot(self):
        tuesday = Calendar.objects.create(date=TUESDAY, weekday=2)
        self.change("MOVE", new_calendar=tuesday, new_pair_number=3)

        self.assertIsNone(self.lesson())

        lesson = self.lesson(day=TUESDAY, number=3)

        self.assertEqual(lesson["teacher_id"], self.teacher.pk)
        self.assertEqual(lesson["status"], "moved-to")

    def test_holiday_is_not_a_lesson_day(self):
        Calendar.objects.create(
            date=LESSON, weekday=1, is_holiday=True, holiday_name="Праздник"
        )

        self.assertIsNone(self.lesson())

    def test_replacement_teacher_conducts_the_lesson(self):
        self.change("REPLACE", new_teacher=self.other_teacher)

        lesson = self.lesson()

        self.assertEqual(lesson["teacher_id"], self.other_teacher.pk)
        self.assertEqual(lesson["status"], "replace")

    def test_replacement_of_only_the_subject_keeps_the_teacher(self):
        self.change("REPLACE", new_pair_name="Физика")

        lesson = self.lesson()

        self.assertEqual(lesson["subject"], "Физика")
        self.assertEqual(lesson["teacher_id"], self.teacher.pk)

    def test_can_grade_rules(self):
        lesson = self.lesson()

        self.assertTrue(can_grade(self.teacher_user, lesson))
        self.assertTrue(can_grade(self.admin, lesson))
        self.assertFalse(can_grade(self.other_user, lesson))
        self.assertFalse(can_grade(self.anna, lesson))

    def test_substitute_may_grade_and_the_replaced_teacher_may_not(self):
        self.change("REPLACE", new_teacher=self.other_teacher)
        lesson = self.lesson()

        self.assertTrue(can_grade(self.other_user, lesson))
        self.assertFalse(can_grade(self.teacher_user, lesson))

    def test_teaches_in_group(self):
        self.assertTrue(teaches_in_group(self.teacher.pk, self.group.pk))
        self.assertFalse(teaches_in_group(self.other_teacher.pk, self.group.pk))
        self.assertFalse(teaches_in_group(None, self.group.pk))

    def test_substitute_teaches_in_group(self):
        self.change("REPLACE", new_teacher=self.other_teacher)

        self.assertTrue(teaches_in_group(self.other_teacher.pk, self.group.pk))


class TeacherDayTests(LessonBase):
    def test_teacher_sees_own_lessons_only(self):
        mine = teacher_day_lessons(self.teacher.pk, LESSON)

        self.assertEqual([item["number"] for item in mine], [1])
        self.assertEqual(teacher_day_lessons(self.other_teacher.pk, LESSON), [])

    def test_other_day_and_sunday_are_empty(self):
        self.assertEqual(teacher_day_lessons(self.teacher.pk, TUESDAY), [])
        self.assertEqual(teacher_day_lessons(self.teacher.pk, SUNDAY), [])

    def test_cancelled_lesson_is_hidden(self):
        self.change("CANCEL")

        self.assertEqual(teacher_day_lessons(self.teacher.pk, LESSON), [])

    def test_replacement_moves_the_lesson_to_the_substitute(self):
        self.change("REPLACE", new_teacher=self.other_teacher)

        self.assertEqual(teacher_day_lessons(self.teacher.pk, LESSON), [])
        self.assertEqual(
            len(teacher_day_lessons(self.other_teacher.pk, LESSON)), 1
        )

    def test_moved_lesson_shows_on_the_new_day(self):
        tuesday = Calendar.objects.create(date=TUESDAY, weekday=2)
        self.change("MOVE", new_calendar=tuesday, new_pair_number=2)

        self.assertEqual(teacher_day_lessons(self.teacher.pk, LESSON), [])

        moved = teacher_day_lessons(self.teacher.pk, TUESDAY)

        self.assertEqual([item["number"] for item in moved], [2])

    def test_progress_counts_students_and_marks(self):
        self.mark(student=self.anna)
        self.mark(student=self.boris, kind=MARK_ABSENT, score=None)

        lesson = teacher_day_lessons(self.teacher.pk, LESSON)[0]

        self.assertEqual(lesson["students"], 3)
        self.assertEqual(lesson["marked"], 2)

    def test_lessons_are_sorted_by_pair_number(self):
        second = make_pair(self.group, self.teacher, "Физика"
        )
        Day.objects.create(
            group=self.group, pair=second, pair_number=3,
            weekday=Weekday.objects.get(pk=1),
        )

        numbers = [
            item["number"]
            for item in teacher_day_lessons(self.teacher.pk, LESSON)
        ]

        self.assertEqual(numbers, [1, 3])

    def test_week_lessons_cover_monday_to_saturday(self):
        week = week_lessons(self.group.pk, LESSON)

        self.assertEqual(len(week), 6)
        self.assertEqual(week[0][0], LESSON)
        self.assertEqual(len(week[0][1]), 1)
        self.assertTrue(all(not lessons for _, lessons in week[1:]))


class GroupBase(LessonBase):
    def url_group(self, group=None, query=""):
        return reverse(
            "diary_group", kwargs={"group_id": (group or self.group).pk}
        ) + query

    def open_group(self, user, query=WEEK, today=LESSON):
        self.client.force_login(user)

        with today_is(today):
            return self.client.get(self.url_group(query=query))

    def field(self, student, pair=None, day=LESSON, number=1):
        return f"m_{student.pk}_{(pair or self.pair).pk}_{day.isoformat()}_{number}"

    def save(self, user, values, query=WEEK, today=AFTER, **slot):
        """POST таблицы: values — {студент: текст ячейки}."""
        self.client.force_login(user)
        data = {self.field(student, **slot): text
                for student, text in values.items()}

        with today_is(today):
            return self.client.post(self.url_group(query=query), data)


class GroupDiaryAccessTests(GroupBase):
    def test_anonymous_goes_to_login(self):
        response = self.client.get(self.url_group(query=WEEK))

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_admin_curator_and_teacher_of_the_group_may_open(self):
        self.group.group_curator = self.other_teacher
        self.group.save()

        for user in (self.admin, self.other_user, self.teacher_user):
            with self.subTest(user=user.username):
                response = self.open_group(user)

                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, "diary/group.html")

    def test_students_and_outsiders_are_refused(self):
        stranger_teacher, _ = make_teacher_user("Сидоров С. С.", "s@gmail.com")

        for user in (self.anna, self.stranger, stranger_teacher):
            with self.subTest(user=user.username):
                self.assertEqual(self.open_group(user).status_code, 403)

    def test_substitute_may_open(self):
        self.change("REPLACE", new_teacher=self.other_teacher)

        self.assertEqual(self.open_group(self.other_user).status_code, 200)

    def test_unknown_group_gives_404(self):
        self.client.force_login(self.admin)

        self.assertEqual(
            self.client.get(
                reverse("diary_group", kwargs={"group_id": 999})
            ).status_code,
            404,
        )

    def test_lesson_journal_page_is_gone(self):
        from django.urls import NoReverseMatch

        with self.assertRaises(NoReverseMatch):
            reverse("diary_lesson", kwargs={
                "pair_id": 1, "day": "2026-10-19", "number": 1,
            })


class GroupDiaryPageTests(GroupBase):
    def test_header_has_name_link_and_schedule_button(self):
        response = self.open_group(self.admin)
        page = response.content.decode()
        card = reverse("group_card", kwargs={"group_id": self.group.pk})
        schedule = reverse(
            "group_schedule", kwargs={"group_id": self.group.pk}
        ) + "?date=2026-10-19"

        # подпись «Дневник группы» над крупным названием-ссылкой на профиль
        self.assertLess(page.index("Дневник группы"), page.index("<h1>"))
        self.assertRegex(
            page,
            r'<h1><a class="page-head-link"\s+href="%s"\s+'
            r'title="Профиль группы">%s</a></h1>'
            % (re.escape(card), re.escape(self.group.group_name)),
        )
        # кнопки «Профиль группы» больше нет; к расписанию ведёт переключатель
        self.assertNotContains(response, f'href="{card}">Профиль группы</a>')
        self.assertContains(
            response,
            f'<a class="mode-switch-item" href="{schedule}">Расписание</a>',
        )
        self.assertNotContains(response, "Расписание группы</a>")

    def test_header_shows_course_and_shift_pills(self):
        response = self.open_group(self.admin)

        self.assertContains(response, 'class="group-pill"')

    def test_schedule_button_keeps_the_viewed_week(self):
        response = self.open_group(self.admin, "?date=2026-10-27")

        self.assertContains(response, "?date=2026-10-26\">Расписание</a>")

    def test_students_are_alphabetical_and_only_of_this_group(self):
        response = self.open_group(self.admin)

        self.assertEqual(
            [row["name"] for row in response.context["rows"]],
            ["Борисов Борис", "Ветрова Вера", "Яблокова Анна"],
        )
        self.assertNotContains(response, "Чужой")

    def test_every_mark_column_is_declared_with_the_same_class(self):
        second = make_pair(self.group, self.teacher, "Физика"
        )
        Day.objects.create(
            group=self.group, pair=second, pair_number=2,
            weekday=Weekday.objects.get(pk=2),
        )

        response = self.open_group(self.admin)

        self.assertContains(response, 'class="diary-col-mark"', count=2)
        self.assertContains(response, 'class="diary-col-student"', count=1)
        self.assertEqual(
            response.context["table_width"],
            STUDENT_COLUMN_WIDTH + MARK_COLUMN_WIDTH * 2,
        )

    def test_marks_are_shown_in_student_rows(self):
        self.mark(student=self.anna, score=88)
        self.mark(student=self.boris, kind=MARK_ABSENT, score=None)
        self.mark(student=self.vera, kind=MARK_ILL, score=None)

        response = self.open_group(self.admin)
        rows = {row["name"]: row["values"] for row in response.context["rows"]}

        self.assertEqual(rows["Яблокова Анна"][0]["text"], "88")
        self.assertEqual(rows["Борисов Борис"][0]["text"], "Н")
        self.assertEqual(rows["Ветрова Вера"][0]["text"], "Б")
        self.assertContains(response, "mark-absent")
        self.assertContains(response, "mark-ill")

    def test_cells_are_inputs_for_the_lesson_teacher_and_admin(self):
        for user in (self.teacher_user, self.admin):
            with self.subTest(user=user.username):
                response = self.open_group(user, today=AFTER)

                self.assertContains(response, 'name="m_', count=3)
                self.assertContains(response, 'data-diary-col="', count=3)
                self.assertTrue(response.context["can_edit"])

    def test_inputs_are_prefilled(self):
        self.mark(student=self.anna, score=77)

        response = self.open_group(self.teacher_user)

        self.assertContains(response, 'value="77"')

    def test_curator_only_looks(self):
        self.group.group_curator = self.other_teacher
        self.group.save()
        self.mark(student=self.anna, score=77)

        response = self.open_group(self.other_user)

        self.assertNotContains(response, 'name="m_')
        self.assertNotContains(response, "Сохранить")
        self.assertContains(response, "только смотрите")
        self.assertEqual(
            response.context["rows"][2]["values"][0]["text"], "77"
        )

    def test_future_days_have_no_inputs(self):
        response = self.open_group(self.teacher_user, today=SUNDAY,
                                   query="?date=2026-10-19")

        self.assertNotContains(response, 'name="m_')
        self.assertFalse(response.context["can_edit"])
        # Кнопки сохранения оценок нет (у заметки к предмету своя кнопка)
        self.assertNotContains(
            response, 'class="user-filter-button" type="submit">Сохранить'
        )

    def test_today_is_open_for_marks(self):
        response = self.open_group(self.teacher_user, today=LESSON)

        self.assertTrue(response.context["can_edit"])

    def test_teacher_who_is_not_curator_sees_only_own_columns(self):
        second = make_pair(self.group, self.other_teacher, "Физика"
        )
        Day.objects.create(
            group=self.group, pair=second, pair_number=2,
            weekday=Weekday.objects.get(pk=1),
        )
        self.mark(student=self.anna, pair=second, pair_number=2, score=55)

        mine = self.open_group(self.teacher_user)
        admin = self.open_group(self.admin)

        self.assertEqual(len(mine.context["rows"][0]["values"]), 1)
        self.assertNotContains(mine, "Физика")
        self.assertEqual(len(admin.context["rows"][0]["values"]), 2)
        self.assertContains(admin, "Физика")

    def test_curator_sees_all_columns_but_edits_only_own(self):
        second = make_pair(self.group, self.other_teacher, "Физика"
        )
        Day.objects.create(
            group=self.group, pair=second, pair_number=2,
            weekday=Weekday.objects.get(pk=1),
        )
        self.group.group_curator = self.teacher
        self.group.save()

        response = self.open_group(self.teacher_user, today=AFTER)

        self.assertEqual(len(response.context["rows"][0]["values"]), 2)
        self.assertContains(response, 'name="m_', count=3)  # только Математика

    def test_week_is_chosen_by_date_and_marks_stay_in_their_week(self):
        self.mark(student=self.anna, score=88)

        this_week = self.open_group(self.admin, "?date=2026-10-22")
        next_week = self.open_group(self.admin, "?date=2026-10-27")

        def anna_cells(response):
            rows = {
                row["name"]: row["values"] for row in response.context["rows"]
            }

            return [cell["text"] for cell in rows["Яблокова Анна"]]

        # Занятие по понедельникам повторяется каждую неделю, поэтому
        # столбец есть и на следующей неделе, но оценка осталась на своей.
        self.assertEqual(anna_cells(this_week), ["88"])
        self.assertEqual(anna_cells(next_week), [""])

    def test_week_without_any_lessons_says_so(self):
        # Праздник в понедельник: занятий на неделе нет совсем
        Calendar.objects.create(
            date=date(2026, 10, 26), weekday=1, is_holiday=True,
            holiday_name="Праздник",
        )

        response = self.open_group(self.admin, "?date=2026-10-27")

        self.assertFalse(response.context["has_lessons"])
        self.assertContains(response, "нет занятий")

    def test_week_navigation_links(self):
        response = self.open_group(self.admin)

        self.assertEqual(response.context["prev_week_iso"], "2026-10-12")
        self.assertEqual(response.context["next_week_iso"], "2026-10-26")
        self.assertTrue(response.context["is_current_week"])

    def test_cancelled_lesson_has_no_column(self):
        self.change("CANCEL")

        response = self.open_group(self.admin)

        self.assertFalse(response.context["has_lessons"])

    def test_group_without_students_says_so(self):
        empty = Group.objects.create(
            group_tag=self.faculty,
            group_name="В-03", group_course=self.group.group_course,
            shift=self.group.shift,
        )
        self.client.force_login(self.admin)

        response = self.client.get(self.url_group(empty, WEEK))

        self.assertContains(response, "нет студентов")

    def test_page_has_form_csrf_and_one_save_button(self):
        response = self.open_group(self.teacher_user, today=AFTER)
        form = response.content.decode().split("data-diary-form")[1]

        self.assertIn("csrfmiddlewaretoken", form.split("</form>")[0])
        # Одна кнопка оценок; ещё одна «Сохранить» — у заметки к предмету
        self.assertContains(
            response,
            'class="user-filter-button" type="submit">Сохранить', count=1,
        )

    def test_diary_script_is_loaded_with_the_base_script(self):
        response = self.open_group(self.admin)

        self.assertContains(response, "diary/diary.js")
        self.assertContains(response, "filter.js")

    def test_query_count_does_not_grow_with_students(self):
        self.client.force_login(self.admin)

        with today_is(LESSON):
            self.client.get(self.url_group(query=WEEK))  # прогрев

            with CaptureQueriesContext(connection) as small:
                self.client.get(self.url_group(query=WEEK))

            for index in range(8):
                student = make_student(
                    f"extra{index}", f"Новый{index}", "Студент", self.group
                )
                self.mark(student=student, score=50 + index)

            with CaptureQueriesContext(connection) as large:
                self.client.get(self.url_group(query=WEEK))

        self.assertEqual(len(large), len(small))


class DiaryScriptTests(TestCase):
    """diary.js лежит на месте и описывает нужные клавиши."""

    def source(self):
        path = Path(settings.BASE_DIR) / "diary" / "static" / "diary" / "diary.js"

        return path.read_text(encoding="utf-8")

    def test_script_handles_enter_and_arrows(self):
        source = self.source()

        for word in ("Enter", "ArrowDown", "ArrowUp", "data-diary-form",
                     "data-diary-col"):
            with self.subTest(word=word):
                self.assertIn(word, source)


class GroupSaveTests(GroupBase):
    def test_scores_absent_and_ill_are_saved(self):
        response = self.save(self.teacher_user, {
            self.anna: "85", self.boris: "н", self.vera: "Б",
        })

        self.assertRedirects(
            response, self.url_group(query=WEEK),
            fetch_redirect_response=False,
        )

        marks = self.marks()

        self.assertEqual(
            (marks[self.anna.pk].kind, marks[self.anna.pk].score),
            (MARK_SCORE, 85),
        )
        self.assertEqual(
            (marks[self.boris.pk].kind, marks[self.boris.pk].score),
            (MARK_ABSENT, None),
        )
        self.assertEqual(
            (marks[self.vera.pk].kind, marks[self.vera.pk].score),
            (MARK_ILL, None),
        )

    def test_redirect_keeps_the_viewed_week(self):
        response = self.save(
            self.teacher_user, {self.anna: "70"}, query="?date=2026-10-21"
        )

        self.assertRedirects(
            response, self.url_group(query="?date=2026-10-21"),
            fetch_redirect_response=False,
        )

    def test_mark_remembers_the_slot_and_the_teacher(self):
        self.save(self.teacher_user, {self.anna: "70"})

        mark = Mark.objects.get()

        self.assertEqual(mark.pair_id, self.pair.pk)
        self.assertEqual(mark.lesson_date, LESSON)
        self.assertEqual(mark.pair_number, 1)
        self.assertEqual(mark.teacher_id, self.teacher.pk)

    def test_substitute_is_recorded_as_the_author(self):
        self.change("REPLACE", new_teacher=self.other_teacher)

        self.save(self.other_user, {self.anna: "70"})

        self.assertEqual(Mark.objects.get().teacher_id, self.other_teacher.pk)

    def test_admin_may_grade_and_has_no_teacher_in_the_record(self):
        self.save(self.admin, {self.anna: "70"})

        self.assertIsNone(Mark.objects.get().teacher_id)

    def test_change_replaces_the_record_instead_of_adding_one(self):
        self.save(self.teacher_user, {self.anna: "70"})
        first = Mark.objects.get()

        self.save(self.teacher_user, {self.anna: "н"})

        self.assertEqual(Mark.objects.count(), 1)

        first.refresh_from_db()

        self.assertEqual(first.kind, MARK_ABSENT)
        self.assertIsNone(first.score)

        self.save(self.teacher_user, {self.anna: "95"})
        first.refresh_from_db()

        self.assertEqual((first.kind, first.score), (MARK_SCORE, 95))

    def test_empty_cell_deletes_the_record(self):
        self.mark(student=self.anna)

        self.save(self.teacher_user, {self.anna: ""})

        self.assertEqual(Mark.objects.count(), 0)

    def test_untouched_record_is_not_rewritten(self):
        mark = self.mark(student=self.anna, score=60)
        stamp = Mark.objects.filter(pk=mark.pk).values_list(
            "updated_at", flat=True
        ).get()

        response = self.save(self.teacher_user, {self.anna: "60"})
        messages = [str(m) for m in get_messages(response.wsgi_request)]

        self.assertEqual(
            Mark.objects.filter(pk=mark.pk).values_list(
                "updated_at", flat=True).get(),
            stamp,
        )
        self.assertEqual(messages, ["Изменений нет."])

    def test_saved_count_is_reported(self):
        response = self.save(
            self.teacher_user, {self.anna: "10", self.boris: "20"}
        )

        messages = [str(m) for m in get_messages(response.wsgi_request)]

        self.assertEqual(messages, ["Сохранено записей: 2."])

    def test_one_bad_value_saves_nothing_and_keeps_input(self):
        response = self.save(self.teacher_user, {
            self.anna: "90", self.boris: "101", self.vera: "abc",
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Mark.objects.count(), 0)

        cells = {
            row["name"]: row["values"][0] for row in response.context["rows"]
        }

        self.assertEqual(cells["Яблокова Анна"]["text"], "90")
        self.assertEqual(cells["Яблокова Анна"]["error"], "")
        self.assertEqual(cells["Борисов Борис"]["text"], "101")
        self.assertNotEqual(cells["Борисов Борис"]["error"], "")
        self.assertNotEqual(cells["Ветрова Вера"]["error"], "")
        self.assertContains(response, "is-invalid", count=2)

    def test_bad_value_does_not_touch_existing_marks(self):
        self.mark(student=self.anna, score=50)

        self.save(self.teacher_user, {self.anna: "80", self.boris: "xx"})

        self.assertEqual(Mark.objects.get().score, 50)

    def test_missing_field_leaves_the_record_alone(self):
        self.mark(student=self.anna, score=50)

        self.save(self.teacher_user, {self.boris: "30"})

        self.assertEqual(self.marks()[self.anna.pk].score, 50)
        self.assertEqual(Mark.objects.count(), 2)

    def test_student_of_another_group_cannot_be_graded(self):
        self.save(self.teacher_user, {self.stranger: "90"})

        self.assertEqual(Mark.objects.count(), 0)

    def test_other_teacher_cannot_save(self):
        response = self.save(self.other_user, {self.anna: "90"})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Mark.objects.count(), 0)

    def test_curator_cannot_save(self):
        self.group.group_curator = self.other_teacher
        self.group.save()

        response = self.save(self.other_user, {self.anna: "90"})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Mark.objects.count(), 0)

    def test_student_cannot_save_own_mark(self):
        response = self.save(self.anna, {self.anna: "100"})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Mark.objects.count(), 0)

    def test_cancelled_lesson_cannot_be_graded(self):
        self.change("CANCEL")

        response = self.save(self.teacher_user, {self.anna: "90"})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Mark.objects.count(), 0)

    def test_future_day_cannot_be_graded(self):
        response = self.save(
            self.teacher_user, {self.anna: "90"}, today=SUNDAY,
            query="?date=2026-10-19",
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Mark.objects.count(), 0)

    def test_field_for_a_foreign_lesson_is_ignored(self):
        second = make_pair(self.group, self.other_teacher, "Физика"
        )
        Day.objects.create(
            group=self.group, pair=second, pair_number=2,
            weekday=Weekday.objects.get(pk=1),
        )

        self.client.force_login(self.teacher_user)

        with today_is(AFTER):
            self.client.post(self.url_group(query=WEEK), {
                self.field(self.anna, pair=second, number=2): "90",
                self.field(self.boris): "70",
            })

        self.assertEqual(
            list(Mark.objects.values_list("pair_id", "score")),
            [(self.pair.pk, 70)],
        )

    def test_get_does_not_change_anything(self):
        self.open_group(self.teacher_user, today=AFTER)

        self.assertEqual(Mark.objects.count(), 0)


class GroupConcurrentSaveTests(GroupBase):
    """Устаревшая страница не затирает оценки, поставленные за это время."""

    def put(self, student, score=70):
        return Mark.objects.create(
            student=student, pair=self.pair, lesson_date=LESSON,
            pair_number=1, kind=MARK_SCORE, score=score,
            teacher=self.teacher,
        )

    def post(self, cells, user=None, today=AFTER):
        """cells: {студент: (введённый текст, что было при открытии)}."""
        self.client.force_login(user or self.teacher_user)
        data = {}

        for student, (text, original) in cells.items():
            field = self.field(student)
            data[field] = text

            if original is not None:
                data["o_" + field] = original

        with today_is(today):
            return self.client.post(self.url_group(query=WEEK), data)

    def cell(self, response, student):
        for row in response.context["rows"]:
            if row["user"].pk == student.pk:
                return row["values"][0]

        self.fail("нет строки студента")

    def test_page_sends_the_original_values(self):
        self.put(self.anna, 70)

        response = self.open_group(self.teacher_user, today=AFTER)
        anna = self.cell(response, self.anna)

        self.assertEqual(anna["original"], "70")
        self.assertContains(
            response,
            f'name="o_{self.field(self.anna)}"',
        )
        self.assertContains(response, 'value="70"')

    def test_untouched_cell_does_not_wipe_a_newer_mark(self):
        # Страницу открыли, когда у Анны оценки не было; потом её поставили
        self.put(self.anna, 70)

        response = self.post({
            self.anna: ("", ""),
            self.boris: ("80", ""),
        })

        self.assertEqual(response.status_code, 302)
        marks = self.marks()
        self.assertEqual(marks[self.anna.pk].score, 70)
        self.assertEqual(marks[self.boris.pk].score, 80)

    def test_nothing_changed_means_nothing_saved(self):
        self.put(self.anna, 70)

        response = self.post({
            self.anna: ("70", "70"), self.boris: ("", ""),
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Mark.objects.count(), 1)
        self.assertIn(
            "Изменений нет",
            [str(m) for m in get_messages(response.wsgi_request)][0],
        )

    def test_conflicting_edit_is_refused_and_nothing_is_saved(self):
        self.put(self.anna, 70)

        response = self.post({
            self.anna: ("90", ""),
            self.boris: ("80", ""),
        })

        self.assertEqual(response.status_code, 200)
        anna = self.cell(response, self.anna)

        self.assertIn("оценку изменили", anna["error"])
        self.assertIn("70", anna["error"])
        # Введённое остаётся, а исходное обновлено до текущего
        self.assertEqual(anna["text"], "90")
        self.assertEqual(anna["original"], "70")
        self.assertEqual(self.marks()[self.anna.pk].score, 70)
        self.assertNotIn(self.boris.pk, self.marks())

    def test_retry_after_conflict_saves(self):
        self.put(self.anna, 70)
        self.post({self.anna: ("90", "")})

        response = self.post({self.anna: ("90", "70")})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.marks()[self.anna.pk].score, 90)

    def test_same_value_as_the_newer_mark_is_not_a_conflict(self):
        self.put(self.anna, 70)

        response = self.post({self.anna: ("70", "")})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.marks()[self.anna.pk].score, 70)

    def test_edit_and_clear_with_a_fresh_original(self):
        self.put(self.anna, 70)
        self.put(self.boris, 60)

        response = self.post({
            self.anna: ("95", "70"), self.boris: ("", "60"),
        })

        self.assertEqual(response.status_code, 302)
        marks = self.marks()
        self.assertEqual(marks[self.anna.pk].score, 95)
        self.assertNotIn(self.boris.pk, marks)

    def test_original_is_compared_without_spaces(self):
        self.put(self.anna, 70)

        response = self.post({self.anna: (" 70 ", "70")})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.marks()[self.anna.pk].score, 70)

    def test_form_without_originals_still_works(self):
        response = self.post({self.anna: ("55", None)})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.marks()[self.anna.pk].score, 55)

    def test_invalid_value_is_still_reported(self):
        response = self.post({self.anna: ("сто", "")})

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.cell(response, self.anna)["error"])
        self.assertEqual(Mark.objects.count(), 0)

    def test_simultaneous_insert_gives_a_message_not_a_500(self):
        with mock.patch(
            "diary.views._save_marks", side_effect=IntegrityError("dup")
        ):
            response = self.post({self.anna: ("70", "")})

        self.assertEqual(response.status_code, 302)
        messages = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertTrue(any("одновременно" in m for m in messages))

    def test_real_duplicate_is_caught(self):
        """Вторая запись той же ячейки (гонка) ловится ограничением базы."""
        self.put(self.anna, 70)

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.put(self.anna, 71)


class DiaryHomeTests(LessonBase):
    def home(self, user, today=LESSON, query=""):
        self.client.force_login(user)

        with today_is(today):
            return self.client.get(reverse("diary_home") + query)

    def test_teacher_sees_todays_lessons_with_links_and_progress(self):
        self.mark(student=self.anna)

        response = self.home(self.teacher_user)
        link = reverse("diary_group", kwargs={"group_id": self.group.pk})

        self.assertContains(response, "Мои занятия")
        self.assertContains(response, f'href="{link}?date=2026-10-19"')
        self.assertContains(response, "записей 1 из 3")

    def test_teacher_can_choose_another_day(self):
        response = self.home(self.teacher_user, query="?date=2026-10-20")

        self.assertContains(response, "нет занятий")
        self.assertNotContains(response, "записей")

    def test_bad_date_falls_back_to_today(self):
        response = self.home(self.teacher_user, query="?date=oops")

        self.assertContains(response, "записей")

    def test_future_day_is_marked_as_not_yet_held(self):
        response = self.home(
            self.teacher_user, today=SUNDAY, query="?date=2026-10-19"
        )

        self.assertContains(response, "ещё не было")

    def test_curator_gets_a_link_to_the_group_diary(self):
        self.group.group_curator = self.teacher
        self.group.save()

        response = self.home(self.teacher_user)

        self.assertContains(response, "Мои группы")

    def test_teacher_without_groups_gets_a_hint_instead_of_tiles(self):
        response = self.home(self.other_user)

        self.assertContains(response, "не закреплено ни одной группы")
        self.assertEqual(response.context["groups"], [])
        self.assertNotContains(response, "data-diary-choice")

    def test_admin_sees_all_groups(self):
        response = self.home(self.admin)

        self.assertContains(response, "А-01")
        self.assertContains(response, "Б-02")
        self.assertContains(
            response, reverse("diary_group", kwargs={"group_id": self.group.pk})
        )
        self.assertNotContains(response, "Мои занятия")

    def test_student_gets_own_diary_page(self):
        response = self.home(self.anna)

        self.assertTemplateUsed(response, "diary/student.html")
        self.assertNotContains(response, "Мои занятия")
        self.assertNotContains(response, "Группы</h2>")


# ---------------------------------------------------------------------------
# Раунд 16: оценки студента живут в «Дневнике», а не в расписании
# ---------------------------------------------------------------------------

from schedule.changes import resolve_group_day

from .student_marks import student_week, week_marks


class StudentDiaryBase(LessonBase):
    def page(self, user, query=WEEK):
        self.client.force_login(user)

        with today_is(AFTER):
            return self.client.get(reverse("diary_home") + query)

    def lessons(self, response, day=0):
        return response.context["days"][day]["lessons"]


class StudentDiaryTests(StudentDiaryBase):
    def test_student_sees_own_score_next_to_the_lesson(self):
        self.mark(student=self.anna, score=85)

        response = self.page(self.anna)

        self.assertTemplateUsed(response, "diary/student.html")
        self.assertEqual(self.lessons(response)[0]["mark"]["text"], "85")
        self.assertContains(response, 'class="student-mark mark-score"')
        self.assertContains(response, ">85</span>")
        self.assertContains(response, "Математика")

    def test_absent_and_ill_are_shown_as_letters(self):
        self.mark(student=self.anna, kind=MARK_ABSENT, score=None)
        self.mark(student=self.anna, kind=MARK_ILL, score=None,
                  lesson_date=TUESDAY)
        Day.objects.create(
            group=self.group, pair=self.pair, pair_number=1,
            weekday=Weekday.objects.get(pk=2),
        )

        response = self.page(self.anna)

        self.assertEqual(self.lessons(response, 0)[0]["mark"]["text"], "Н")
        self.assertEqual(self.lessons(response, 1)[0]["mark"]["text"], "Б")
        self.assertContains(response, "student-mark mark-absent")
        self.assertContains(response, "student-mark mark-ill")

    def test_lesson_without_mark_has_an_empty_cell(self):
        response = self.page(self.anna)

        self.assertIsNone(self.lessons(response)[0]["mark"])
        self.assertContains(response, 'class="student-mark"></span>')

    def test_zero_is_a_real_score(self):
        self.mark(student=self.anna, score=0)

        response = self.page(self.anna)

        self.assertEqual(self.lessons(response)[0]["mark"]["text"], "0")

    def test_other_students_marks_are_not_shown(self):
        self.mark(student=self.boris, score=90)

        response = self.page(self.anna)

        self.assertIsNone(self.lessons(response)[0]["mark"])
        self.assertNotContains(response, "mark-score")

    def test_only_days_with_lessons_are_listed(self):
        response = self.page(self.anna)

        self.assertEqual(len(response.context["days"]), 1)
        self.assertContains(response, "Понедельник, 19 октября 2026")

    def test_week_without_lessons(self):
        # Расписание повторяется каждую неделю, поэтому «пустая неделя» —
        # это группа вообще без пар
        Day.objects.all().delete()
        response = self.page(self.anna, query="?date=2026-10-17")

        self.assertEqual(response.context["days"], [])
        self.assertContains(response, "На этой неделе занятий нет.")

    def test_cancelled_lesson_is_not_listed_and_its_mark_is_hidden(self):
        self.mark(student=self.anna, score=85)
        self.change("CANCEL")

        response = self.page(self.anna)

        self.assertEqual(response.context["days"], [])
        self.assertNotContains(response, "mark-score")
        self.assertEqual(response.context["summary"]["scores"], 0)

    def test_moved_lesson_shows_the_mark_of_the_new_slot_only(self):
        tuesday = Calendar.objects.create(date=TUESDAY, weekday=2)
        self.change("MOVE", new_calendar=tuesday, new_pair_number=3)
        self.mark(student=self.anna, score=85)  # старый слот: пара 1, пн
        self.mark(student=self.anna, score=60, lesson_date=TUESDAY,
                  pair_number=3)

        response = self.page(self.anna)

        self.assertEqual(len(response.context["days"]), 1)
        lesson = self.lessons(response)[0]
        self.assertEqual(lesson["number"], 3)
        self.assertEqual(lesson["mark"]["text"], "60")

    def test_replaced_lesson_keeps_its_mark(self):
        self.mark(student=self.anna, score=75)
        self.change("REPLACE", new_teacher=self.other_teacher)

        response = self.page(self.anna)

        self.assertEqual(self.lessons(response)[0]["mark"]["text"], "75")
        self.assertContains(response, "Замена")

    def test_marks_stay_in_their_week(self):
        self.mark(student=self.anna, score=88, lesson_date=AFTER)

        this_week = self.page(self.anna)
        next_week = self.page(self.anna, query="?date=2026-10-26")

        self.assertIsNone(self.lessons(this_week)[0]["mark"])
        self.assertEqual(self.lessons(next_week)[0]["mark"]["text"], "88")

    def test_mark_has_a_tooltip(self):
        self.mark(student=self.anna, kind=MARK_ILL, score=None)

        response = self.page(self.anna)

        self.assertContains(response, 'title="Болел"')

    def test_week_navigation_and_schedule_button(self):
        response = self.page(self.anna)
        schedule = reverse(
            "group_schedule", kwargs={"group_id": self.group.pk}
        )

        self.assertContains(response, "?date=2026-10-12")
        self.assertContains(response, "?date=2026-10-26")
        self.assertContains(response, f'href="{schedule}?date=2026-10-19">Расписание')
        self.assertEqual(response.context["week_label"], "19 окт — 24 окт")

    def test_student_without_group(self):
        loner = get_user_model().objects.create_user("loner", password=PASSWORD)
        Profile.objects.create(user=loner, role=ROLE_STUDENT)

        response = self.page(loner)

        self.assertContains(response, "Вы пока не состоите в группе")
        self.assertEqual(response.context["days"], [])

    def test_query_count_does_not_grow_with_marks(self):
        self.client.force_login(self.anna)
        url = reverse("diary_home") + WEEK

        with today_is(AFTER):
            self.client.get(url)  # прогрев

            with CaptureQueriesContext(connection) as small:
                self.client.get(url)

            for number in range(2, 5):
                Day.objects.create(
                    group=self.group, pair=self.pair, pair_number=number,
                    weekday=Weekday.objects.get(pk=1),
                )
                self.mark(student=self.anna, pair_number=number,
                          score=50 + number)

            with CaptureQueriesContext(connection) as large:
                self.client.get(url)

        self.assertEqual(len(large), len(small))


class StudentSummaryTests(StudentDiaryBase):
    def setUp(self):
        for number in range(2, 5):
            Day.objects.create(
                group=self.group, pair=self.pair, pair_number=number,
                weekday=Weekday.objects.get(pk=1),
            )

    def test_average_counts_only_scores(self):
        self.mark(student=self.anna, pair_number=1, score=80)
        self.mark(student=self.anna, pair_number=2, score=91)
        self.mark(student=self.anna, pair_number=3, kind=MARK_ABSENT,
                  score=None)
        self.mark(student=self.anna, pair_number=4, kind=MARK_ILL, score=None)

        summary = self.page(self.anna).context["summary"]

        self.assertEqual(
            {key: summary[key] for key in ("average", "scores", "absent", "ill")},
            {"average": 85.5, "scores": 2, "absent": 1, "ill": 1},
        )

    def test_no_scores_no_average(self):
        summary = self.page(self.anna).context["summary"]

        self.assertIsNone(summary["average"])
        self.assertContains(self.page(self.anna), "Средний балл за неделю")

    def test_zero_counts_in_the_average(self):
        self.mark(student=self.anna, pair_number=1, score=0)
        self.mark(student=self.anna, pair_number=2, score=100)

        self.assertEqual(self.page(self.anna).context["summary"]["average"], 50.0)


class ScheduleHasNoMarksTests(StudentDiaryBase):
    """В расписании студента оценок больше нет, они только в дневнике."""

    def schedule(self, user, query=WEEK):
        self.client.force_login(user)
        url = reverse(
            "group_schedule", kwargs={"group_id": self.group.pk}
        ) + query

        with today_is(AFTER):
            return self.client.get(url)

    def test_student_schedule_has_no_marks_column(self):
        self.mark(student=self.anna, score=85)

        response = self.schedule(self.anna)

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "pair-mark")
        self.assertNotContains(response, "has-marks")
        self.assertNotContains(response, "ваши оценки")
        self.assertNotIn("show_marks", response.context)

    def test_style_sheet_has_no_marks_rules_for_schedule(self):
        css = (Path(__file__).resolve().parent.parent
               / "schedule" / "static" / "style.css").read_text(encoding="utf-8")

        self.assertNotIn(".pair-mark", css)
        self.assertNotIn(".pair.has-marks", css)
        self.assertIn(".student-mark", css)

    def test_main_page_still_offers_both_choices(self):
        self.client.force_login(self.anna)

        response = self.client.get(reverse("home"))

        self.assertContains(response, reverse("diary_home"))


class WeekMarksHelperTests(LessonBase):
    def test_week_marks_are_keyed_by_slot_and_limited_to_the_student(self):
        self.mark(student=self.anna, score=85)
        self.mark(student=self.boris, score=10)
        self.mark(student=self.anna, score=40, lesson_date=AFTER)

        marks = week_marks(self.anna, LESSON, date(2026, 10, 24))

        self.assertEqual(list(marks), [(self.pair.pk, LESSON, 1)])
        self.assertEqual(marks[(self.pair.pk, LESSON, 1)]["text"], "85")
        self.assertEqual(marks[(self.pair.pk, LESSON, 1)]["kind"], MARK_SCORE)
        self.assertEqual(marks[(self.pair.pk, LESSON, 1)]["score"], 85)

    def test_student_week_collects_days_lessons_and_summary(self):
        self.mark(student=self.anna, score=70)

        days, summary = student_week(self.anna, self.group.pk, LESSON)

        self.assertEqual([item["day"] for item in days], [LESSON])
        self.assertEqual(days[0]["lessons"][0]["subject"], "Математика")
        self.assertEqual(summary["average"], 70.0)


class ScheduleLessonPairIdTests(LessonBase):
    def slots(self, day):
        from schedule.changes import group_days_by_number, load_changes
        from schedule.weeks import week_kind

        return resolve_group_day(
            self.group.pk, day,
            group_days_by_number(
                self.group.pk, day.isoweekday(), week_kind(day)
            ),
            load_changes(day, day),
        )

    def test_regular_lesson_knows_its_pair(self):
        self.assertEqual(self.slots(LESSON)[1]["pair_id"], self.pair.pk)

    def test_moved_in_lesson_knows_its_pair(self):
        tuesday = Calendar.objects.create(date=TUESDAY, weekday=2)
        self.change("MOVE", new_calendar=tuesday, new_pair_number=4)

        self.assertEqual(self.slots(TUESDAY)[4]["pair_id"], self.pair.pk)

    def test_empty_slot_stays_empty(self):
        self.assertIsNone(self.slots(LESSON)[2])


# ---------------------------------------------------------------------------
# Раунд 21: выбор группы с поиском и единый «тонкий» вид дневника
# ---------------------------------------------------------------------------

from .views import MARK_COLUMN_WIDTH, STUDENT_COLUMN_WIDTH

STYLE = Path(__file__).resolve().parent.parent / "schedule/static/style.css"


class GroupChoiceTests(LessonBase):
    def home(self, user, q=None):
        self.client.force_login(user)

        with today_is(LESSON):
            return self.client.get(
                reverse("diary_home"), {"q": q} if q is not None else {}
            )

    def names(self, response):
        return [group.group_name for group in response.context["groups"]]

    def test_teacher_sees_only_groups_where_he_teaches(self):
        response = self.home(self.teacher_user)

        self.assertEqual(self.names(response), ["А-01"])
        self.assertContains(response, 'class="diary-group-tile"')
        self.assertContains(
            response,
            reverse("diary_group", kwargs={"group_id": self.group.pk}),
        )

    def test_replacement_teacher_gets_the_group_too(self):
        self.change("REPLACE", new_teacher=self.other_teacher)

        response = self.home(self.other_user)

        self.assertEqual(self.names(response), ["А-01"])

    def test_curated_group_is_listed_even_without_pairs(self):
        other = Group.objects.get(group_name="Б-02")
        other.group_curator = self.teacher
        other.save()

        response = self.home(self.teacher_user)

        self.assertEqual(self.names(response), ["А-01", "Б-02"])

    def test_admin_sees_all_groups_in_alphabetical_order(self):
        response = self.home(self.admin)

        self.assertEqual(self.names(response), ["А-01", "Б-02"])

    def test_search_by_name_ignores_case_and_extra_spaces(self):
        response = self.home(self.admin, "  б-0")

        self.assertEqual(self.names(response), ["Б-02"])
        self.assertContains(response, 'value="б-0"')
        self.assertContains(response, "Сбросить")

    def test_search_by_tag_name(self):
        tag = GroupTag.objects.create(code=tag_code("Программисты"), tag_name="Программисты")
        self.group.group_tag = tag
        self.group.save()

        response = self.home(self.admin, "программ")

        self.assertEqual(self.names(response), ["А-01"])

    def test_nothing_found_message(self):
        response = self.home(self.admin, "ъъъ")

        self.assertContains(response, "групп не нашлось")
        self.assertEqual(response.context["groups"], [])

    def test_search_stays_inside_teachers_own_groups(self):
        response = self.home(self.teacher_user, "Б-02")

        self.assertEqual(self.names(response), [])

    def test_tile_has_only_name_and_tag(self):
        tag = GroupTag.objects.create(code=tag_code("Программирование"), tag_name="Программирование")
        self.group.group_tag = tag
        self.group.group_curator = self.teacher
        self.group.save()

        response = self.home(self.admin)

        self.assertContains(response, '<span class="diary-group-name">А-01</span>', html=True)
        self.assertContains(response, "Программирование")
        self.assertContains(response, "tag-chip")
        self.assertNotContains(response, "group-pills")
        self.assertNotContains(response, "студ.")
        self.assertNotContains(response, "куратор не назначен")

    def test_page_has_no_separate_student_picker(self):
        response = self.home(self.admin)

        self.assertNotContains(response, "Выберите студента")
        self.assertNotContains(response, "/diary/student/")

    def test_student_does_not_get_the_group_list(self):
        response = self.home(self.anna)

        self.assertNotContains(response, "diary-group-tile")
        self.assertNotContains(response, "diary-choice-search")


class ThinDiaryDesignTests(TestCase):
    def css(self):
        return STYLE.read_text(encoding="utf-8")

    def test_column_widths_in_css_match_the_view(self):
        css = self.css()

        self.assertIn(
            ".diary-col-student {\n    width: %dpx;" % STUDENT_COLUMN_WIDTH,
            css,
        )
        self.assertIn(
            ".diary-col-mark {\n    width: %dpx;" % MARK_COLUMN_WIDTH, css
        )

    def test_student_column_is_thinner_than_before(self):
        self.assertLess(STUDENT_COLUMN_WIDTH, 220)
        self.assertLess(MARK_COLUMN_WIDTH, 104)

    def test_cells_are_thin(self):
        css = self.css()

        self.assertIn("    height: 32px;\n    padding: 0;\n    border: 1px", css)
        self.assertNotIn("    height: 44px;\n    padding: 0;", css)

    def test_student_diary_uses_the_same_borders_as_the_group_table(self):
        css = self.css()
        block = css[css.index("Раунд 21"):]

        self.assertIn(".student-mark {", block)
        self.assertIn("border: 1px solid var(--line);", block)


# ---------------------------------------------------------------------------
# Раунд 23: журнал (оценки нескольких групп за период, только просмотр)
# ---------------------------------------------------------------------------

from schedule.models import Semester

from .journal import average, format_average
from .journal_views import GROUP_COLUMN_WIDTH, STAT_COLUMN_WIDTH

DIARY_STATIC = Path(__file__).resolve().parent / "static/diary"


class JournalBase(LessonBase):
    def journal(self, user, params=None, today=LESSON):
        self.client.force_login(user)

        with today_is(today):
            return self.client.get(reverse("diary_journal"), params or {})

    def week_params(self, *groups, **extra):
        groups = groups or (self.group,)

        return {
            "f": "1", "week": "1", "date": "2026-10-19",
            "group": [group.pk for group in groups], **extra,
        }

    @property
    def other_group(self):
        return Group.objects.get(group_name="Б-02")

    def add_lesson(self, teacher, name, weekday=2, group=None, number=1):
        pair = make_pair(group or self.group, teacher, name)
        Day.objects.create(
            group=group or self.group, pair=pair, pair_number=number,
            weekday=Weekday.objects.get(pk=weekday),
        )

        return pair

    def semester(self, number=1, start=date(2026, 9, 1), end=date(2026, 12, 31)):
        return Semester.objects.create(
            semester_number=number, start_date=start, end_date=end
        )

    def names(self, response):
        return [row["name"] for row in response.context["rows"]]


class JournalAccessTests(JournalBase):
    def test_login_required(self):
        response = self.client.get(reverse("diary_journal"))

        self.assertRedirects(
            response, f"{reverse('login')}?next={reverse('diary_journal')}"
        )

    def test_student_has_no_journal(self):
        self.assertEqual(self.journal(self.anna).status_code, 403)

    def test_admin_and_teacher_open_it(self):
        self.assertEqual(self.journal(self.admin).status_code, 200)
        self.assertEqual(self.journal(self.teacher_user).status_code, 200)

    def test_admin_chooses_from_all_groups_teacher_from_his_own(self):
        names = lambda r: [g.group_name for g in r.context["groups"]]

        self.assertEqual(names(self.journal(self.admin)), ["А-01", "Б-02"])
        self.assertEqual(names(self.journal(self.teacher_user)), ["А-01"])

    def test_foreign_group_in_address_is_ignored(self):
        response = self.journal(
            self.teacher_user, self.week_params(self.other_group)
        )

        self.assertEqual(response.context["chosen"], [])
        self.assertEqual(response.context["rows"], [])
        self.assertNotContains(response, "Чужой")

    def test_bad_parameters_do_not_break_the_page(self):
        response = self.journal(self.admin, {
            "f": "1", "group": ["x", "-1", "99999999999"], "course": "9",
            "semester": "0", "date": "oops",
        })

        self.assertEqual(response.status_code, 200)

    def test_home_pages_link_to_the_journal(self):
        link = reverse("diary_journal")

        for user in (self.admin, self.teacher_user):
            self.client.force_login(user)

            with today_is(LESSON):
                self.assertContains(
                    self.client.get(reverse("diary_home")), f'href="{link}"'
                )

        self.client.force_login(self.anna)

        with today_is(LESSON):
            self.assertNotContains(
                self.client.get(reverse("diary_home")), f'href="{link}"'
            )

    def test_group_diary_links_to_group_journal(self):
        self.client.force_login(self.admin)

        with today_is(LESSON):
            response = self.client.get(
                reverse("diary_group", kwargs={"group_id": self.group.pk})
            )

        self.assertContains(response, "Журнал группы")
        self.assertContains(response, f"group={self.group.pk}")


class JournalTableTests(JournalBase):
    def test_default_is_current_week_and_asks_for_a_group(self):
        response = self.journal(self.admin)

        self.assertTrue(response.context["filters"].week)
        self.assertTrue(response.context["week_mode"])
        self.assertContains(response, "Выберите одну или несколько групп")
        self.assertFalse(response.context["has_filters"])

    def test_week_table_has_students_columns_and_marks(self):
        self.mark(student=self.anna, score=85)
        self.mark(student=self.boris, kind=MARK_ABSENT, score=None)
        self.mark(student=self.vera, kind=MARK_ILL, score=None)

        response = self.journal(self.admin, self.week_params())
        rows = {row["name"].split()[0]: row for row in response.context["rows"]}

        self.assertEqual(len(response.context["columns"]), 1)
        self.assertEqual(self.names(response)[0].split()[0], "Борисов")
        self.assertEqual(
            [row["name"].split()[0] for row in response.context["rows"]],
            ["Борисов", "Ветрова", "Яблокова"],
        )
        self.assertEqual(rows["Яблокова"]["cells"][0]["text"], "85")
        self.assertEqual(rows["Борисов"]["cells"][0]["kind"], MARK_ABSENT)
        self.assertEqual(rows["Ветрова"]["cells"][0]["kind"], MARK_ILL)
        # В «оценках» только баллы: Н и Б не считаются
        self.assertEqual(response.context["scores_count"], 1)
        self.assertEqual(response.context["average"], "85,0")
        self.assertContains(response, 'class="journal-flag is-absent"')
        self.assertContains(response, 'class="journal-flag is-ill"')

    def test_journal_is_read_only(self):
        response = self.journal(self.admin, self.week_params())

        self.assertNotContains(response, 'class="diary-input')

        self.client.force_login(self.admin)
        self.assertEqual(
            self.client.post(reverse("diary_journal"), {}).status_code, 200
        )
        self.assertEqual(Mark.objects.count(), 0)

    def test_empty_cell_when_no_mark(self):
        response = self.journal(self.admin, self.week_params())

        self.assertEqual(
            [row["cells"][0]["text"] for row in response.context["rows"]],
            ["", "", ""],
        )

    def test_marks_of_other_days_and_lessons_are_not_shown(self):
        self.mark(student=self.anna, lesson_date=TUESDAY)
        self.mark(student=self.anna, lesson_date=date(2026, 10, 12))

        response = self.journal(self.admin, self.week_params())

        self.assertEqual(response.context["scores_count"], 0)
        self.assertEqual(response.context["average"], "—")

    def test_cancelled_lesson_has_no_column(self):
        self.change("CANCEL")

        response = self.journal(self.admin, self.week_params())

        self.assertEqual(response.context["columns"], [])
        self.assertContains(response, "За выбранный период занятий нет")

    def test_group_without_students(self):
        Profile.objects.filter(group=self.group).delete()

        response = self.journal(self.admin, self.week_params())

        self.assertContains(response, "пока нет студентов")

    def test_week_navigation(self):
        response = self.journal(self.admin, self.week_params())

        self.assertIn("date=2026-10-12", response.context["prev_url"])
        self.assertIn("date=2026-10-26", response.context["next_url"])
        self.assertIn(f"group={self.group.pk}", response.context["next_url"])
        self.assertIn("week=1", response.context["prev_url"])
        self.assertTrue(response.context["is_current_week"])

    def test_other_week_offers_today_link(self):
        response = self.journal(self.admin, self.week_params(date="2026-10-12"))

        self.assertFalse(response.context["is_current_week"])
        self.assertContains(response, "Сегодня</a>")
        self.assertIn("date=2026-10-19", response.context["today_url"])

    def test_lesson_header_links_to_the_group_diary_of_that_week(self):
        response = self.journal(self.admin, self.week_params())
        link = reverse("diary_group", kwargs={"group_id": self.group.pk})

        self.assertContains(response, f'href="{link}?date=2026-10-19"')

    def test_groups_alternate_stripes(self):
        response = self.journal(
            self.admin, self.week_params(self.group, self.other_group)
        )
        rows = response.context["rows"]

        self.assertEqual(
            [(row["group"], row["stripe"]) for row in rows],
            [("А-01", "a")] * 3 + [("Б-02", "b")],
        )
        self.assertContains(response, "journal-stripe-a", count=3)
        self.assertContains(response, "journal-stripe-b", count=1)

    def test_group_without_that_lesson_gets_none_cells(self):
        response = self.journal(
            self.admin, self.week_params(self.group, self.other_group)
        )
        stranger = response.context["rows"][-1]

        self.assertTrue(stranger["cells"][0]["none"])
        self.assertContains(response, "is-none")

    def test_pair_shared_by_two_groups_is_one_column(self):
        PairGroup.objects.create(pair=self.pair, group=self.other_group)
        Day.objects.create(
            group=self.other_group, pair=self.pair, pair_number=1,
            weekday=Weekday.objects.get(pk=1),
        )
        self.mark(student=self.stranger, score=70)

        response = self.journal(
            self.admin, self.week_params(self.group, self.other_group)
        )
        stranger = response.context["rows"][-1]

        self.assertEqual(len(response.context["columns"]), 1)
        self.assertEqual(stranger["cells"][0]["text"], "70")
        self.assertFalse(stranger["cells"][0]["none"])

    def test_mark_is_taken_per_student_not_per_group(self):
        PairGroup.objects.create(pair=self.pair, group=self.other_group)
        Day.objects.create(
            group=self.other_group, pair=self.pair, pair_number=1,
            weekday=Weekday.objects.get(pk=1),
        )
        self.mark(student=self.anna, score=90)

        response = self.journal(
            self.admin, self.week_params(self.group, self.other_group)
        )
        by_name = {r["name"].split()[0]: r for r in response.context["rows"]}

        self.assertEqual(by_name["Яблокова"]["cells"][0]["text"], "90")
        self.assertEqual(by_name["Чужой"]["cells"][0]["text"], "")


class JournalSubjectTests(JournalBase):
    def setUp(self):
        self.physics = self.add_lesson(self.teacher, "Физика")

    def test_subject_options_do_not_depend_on_chosen_groups(self):
        none = self.journal(self.admin, {"f": "1", "week": "1"})
        some = self.journal(self.admin, self.week_params())

        for response in (none, some):
            self.assertEqual(
                response.context["subject_options"], ["Математика", "Физика"]
            )
            self.assertContains(response, 'name="subject"', count=2)

    def test_subject_filter_narrows_columns(self):
        all_columns = self.journal(self.admin, self.week_params())
        physics = self.journal(
            self.admin, self.week_params(subject="Физика")
        )

        self.assertEqual(len(all_columns.context["columns"]), 2)
        self.assertEqual(
            [c["subject"] for c in physics.context["columns"]], ["Физика"]
        )
        self.assertEqual(physics.context["subjects"], ["Физика"])

    def test_several_subjects(self):
        response = self.journal(
            self.admin, self.week_params(subject=["Физика", "Математика"])
        )

        self.assertEqual(len(response.context["columns"]), 2)

    def test_unknown_subject_is_ignored_not_empty(self):
        response = self.journal(self.admin, self.week_params(subject="Химия"))

        self.assertEqual(response.context["subjects"], [])
        self.assertEqual(len(response.context["columns"]), 2)

    def test_columns_are_ordered_by_date_and_number(self):
        response = self.journal(self.admin, self.week_params())

        self.assertEqual(
            [(c["day"], c["subject"]) for c in response.context["columns"]],
            [(LESSON, "Математика"), (TUESDAY, "Физика")],
        )
        self.assertEqual(
            [h["count"] for h in response.context["day_heads"]], [1, 1]
        )


class JournalTeacherScopeTests(JournalBase):
    def setUp(self):
        self.foreign = self.add_lesson(self.other_teacher, "Химия")

    def columns(self, response):
        return [c["subject"] for c in response.context["columns"]]

    def test_teacher_sees_only_own_subjects(self):
        response = self.journal(self.teacher_user, self.week_params())

        self.assertEqual(self.columns(response), ["Математика"])
        self.assertEqual(response.context["subject_options"], ["Математика"])

    def test_other_teacher_sees_his_own(self):
        response = self.journal(self.other_user, self.week_params())

        self.assertEqual(self.columns(response), ["Химия"])

    def test_curator_sees_all_subjects_of_the_group(self):
        self.group.group_curator = self.teacher
        self.group.save()

        response = self.journal(self.teacher_user, self.week_params())

        self.assertEqual(self.columns(response), ["Математика", "Химия"])

    def test_admin_sees_everything(self):
        response = self.journal(self.admin, self.week_params())

        self.assertEqual(self.columns(response), ["Математика", "Химия"])

    def test_replacement_goes_to_the_replacing_teacher(self):
        self.change("REPLACE", new_teacher=self.other_teacher)

        mine = self.journal(self.teacher_user, self.week_params())
        theirs = self.journal(self.other_user, self.week_params())

        self.assertEqual(self.columns(mine), [])
        self.assertEqual(self.columns(theirs), ["Математика", "Химия"])


class JournalPeriodTests(JournalBase):
    def params(self, **extra):
        return {"f": "1", "group": [self.group.pk], **extra}

    def count(self, response):
        return len(response.context["columns"])

    def test_semester_shows_lessons_up_to_today(self):
        self.semester()

        # Понедельники 7, 14, 21, 28 сентября, 5, 12, 19 октября
        self.assertEqual(
            self.count(self.journal(self.admin, self.params(semester=1))), 7
        )
        self.assertEqual(
            self.count(
                self.journal(self.admin, self.params(semester=1), today=AFTER)
            ),
            8,
        )

    def test_holiday_has_no_column(self):
        self.semester()
        Calendar.objects.update_or_create(
            date=date(2026, 10, 12),
            defaults={"weekday": 1, "is_holiday": True},
        )

        response = self.journal(self.admin, self.params(semester=1))

        self.assertEqual(self.count(response), 6)

    def test_course_means_its_two_semesters(self):
        self.semester(1)
        self.semester(2, date(2027, 1, 11), date(2027, 5, 31))

        # «Сегодня» внутри 2 семестра: к занятиям 1 семестра добавляются
        # понедельники 11, 18, 25 января; между семестрами занятий нет
        response = self.journal(
            self.admin, self.params(course=1), today=date(2027, 1, 26)
        )
        days = [c["day"] for c in response.context["columns"]]

        self.assertIn(date(2026, 10, 19), days)
        self.assertIn(date(2027, 1, 25), days)
        self.assertIn(date(2026, 12, 28), days)
        self.assertNotIn(date(2027, 1, 4), days)  # каникулы между семестрами

    def test_missing_semester_is_reported(self):
        self.semester(1)

        response = self.journal(self.admin, self.params(course=1))

        self.assertEqual(self.count(response), 7)
        self.assertTrue(
            any("Не заданы даты семестров: 2" in n
                for n in response.context["notes"])
        )
        self.assertContains(response, "Не заданы даты семестров: 2")

    def test_course_and_semester_are_exclusive(self):
        self.semester(1)

        response = self.journal(
            self.admin, self.params(course=1, semester=2)
        )

        self.assertEqual(response.context["filters"].semesters, [])
        self.assertEqual(response.context["filters"].courses, [1])
        self.assertIn(
            "Курс и семестр одновременно выбрать нельзя: использован курс.",
            response.context["notes"],
        )

    def test_without_choice_current_semester_is_used(self):
        self.semester()

        response = self.journal(self.admin, self.params())

        self.assertFalse(response.context["week_mode"])
        self.assertEqual(self.count(response), 7)

    def test_without_semesters_falls_back_to_current_week(self):
        response = self.journal(self.admin, self.params())

        self.assertTrue(response.context["week_mode"])
        self.assertTrue(
            any("Семестры не заданы" in n for n in response.context["notes"])
        )
        self.assertEqual(self.count(response), 1)

    def test_future_semester_has_no_lessons_yet(self):
        self.semester(1, date(2027, 9, 1), date(2027, 12, 31))

        response = self.journal(self.admin, self.params(semester=1))

        self.assertEqual(self.count(response), 0)
        self.assertContains(response, "За выбранный период занятий нет")

    def test_week_mode_overrides_course_and_semester(self):
        self.semester()

        response = self.journal(
            self.admin,
            self.week_params(semester=1),
        )

        self.assertEqual(self.count(response), 1)

    def test_semester_view_has_no_week_navigation(self):
        self.semester()

        response = self.journal(self.admin, self.params(semester=1))

        self.assertNotContains(response, "← Неделя")
        self.assertContains(response, "1 сем.")

    def test_query_count_does_not_grow_with_days(self):
        self.semester()
        self.add_lesson(self.teacher, "Физика")
        self.add_lesson(self.teacher, "Химия", weekday=3, group=self.other_group)

        self.client.force_login(self.admin)
        params = self.params(semester=1)
        params["group"] = [self.group.pk, self.other_group.pk]

        with today_is(AFTER):
            self.client.get(reverse("diary_journal"), params)

            with CaptureQueriesContext(connection) as short:
                self.client.get(reverse("diary_journal"), params)

        with today_is(date(2026, 12, 20)):
            with CaptureQueriesContext(connection) as long:
                self.client.get(reverse("diary_journal"), params)

        self.assertLess(len(long), 30)
        self.assertEqual(len(long), len(short))


class JournalAveragesTests(JournalBase):
    """Режим «только средние»: студенты × предметы и общий балл."""

    def setUp(self):
        self.physics = self.add_lesson(self.teacher, "Физика")

    def avg_params(self, **extra):
        return self.week_params(avg="1", **extra)

    def avg(self, user=None, params=None, today=LESSON):
        response = self.journal(user or self.admin, params or self.avg_params(),
                                today=today)

        return response, response.context["avg"]

    def row(self, avg, name):
        return next(r for r in avg["rows"] if r["name"].startswith(name))

    def texts(self, row):
        return [cell["text"] for cell in row["cells"]]

    def marks_for_anna(self):
        self.mark(student=self.anna, score=80)
        self.mark(student=self.anna, score=100, pair_number=2)
        self.mark(student=self.anna, pair=self.physics, lesson_date=TUESDAY,
                  score=70)
        self.mark(student=self.boris, kind=MARK_ABSENT, score=None)

    def test_averages_per_subject_and_overall(self):
        self.marks_for_anna()

        response, avg = self.avg()
        anna = self.row(avg, "Яблокова")
        boris = self.row(avg, "Борисов")

        self.assertTrue(response.context["averages_mode"])
        self.assertEqual(response.context["auto_averages"], "")
        self.assertEqual(avg["subjects"], ["Математика", "Физика"])
        self.assertEqual(self.texts(anna), ["90,0", "70,0"])
        # Общий — среднее всех баллов, а не среднее средних
        self.assertEqual(anna["overall"], "83,3")
        self.assertEqual(anna["scores"], 3)
        # «Н» в среднее не входит
        self.assertEqual(self.texts(boris), ["—", "—"])
        self.assertEqual(boris["overall"], "—")
        self.assertEqual(len(avg["rows"]), 3)

    def test_group_and_total_rows(self):
        self.marks_for_anna()
        self.mark(student=self.vera, score=60)

        _response, avg = self.avg()
        group = avg["groups"][0]

        self.assertEqual(group["students"], 3)
        self.assertEqual(group["scores"], 4)
        self.assertEqual([c["text"] for c in group["cells"]], ["80,0", "70,0"])
        self.assertEqual(group["overall"], "77,5")
        self.assertEqual(avg["total"]["overall"], "77,5")
        self.assertEqual(avg["total"]["scores"], 4)

    def test_same_numbers_as_the_full_table(self):
        # Только оценки за настоящие занятия: так обе таблицы совпадают
        self.mark(student=self.anna, score=80)
        self.mark(student=self.anna, pair=self.physics, lesson_date=TUESDAY,
                  score=70)
        self.mark(student=self.boris, kind=MARK_ABSENT, score=None)

        full = self.journal(self.admin, self.week_params())
        _response, avg = self.avg()

        self.assertEqual(full.context["average"], avg["total"]["overall"])
        self.assertEqual(full.context["scores_count"], avg["total"]["scores"])
        self.assertEqual(
            {r["name"]: r["average"] for r in full.context["rows"]},
            {r["name"]: r["overall"] for r in avg["rows"]},
        )

    def test_no_lessons_are_resolved_in_averages_mode(self):
        with mock.patch("diary.journal._lessons_of") as lessons:
            self.avg()

        lessons.assert_not_called()

    def test_marks_outside_the_period_are_ignored(self):
        self.mark(student=self.anna, score=90)
        self.mark(student=self.anna, score=10, lesson_date=date(2026, 10, 12))

        _response, avg = self.avg()

        self.assertEqual(self.row(avg, "Яблокова")["overall"], "90,0")

    def test_semester_period_includes_earlier_weeks(self):
        self.semester()
        self.mark(student=self.anna, score=90)
        self.mark(student=self.anna, score=10, lesson_date=date(2026, 10, 12))

        _response, avg = self.avg(
            params={"f": "1", "group": [self.group.pk], "semester": 1,
                    "avg": "1"}
        )

        self.assertEqual(self.row(avg, "Яблокова")["overall"], "50,0")

    def test_teacher_sees_only_his_own_lessons(self):
        chemistry = self.add_lesson(
            self.other_teacher, "Химия", number=2
        )
        self.mark(student=self.anna, score=80)
        self.mark(student=self.anna, pair=chemistry, lesson_date=TUESDAY,
                  score=60)

        _r, mine = self.avg(self.teacher_user)
        _r, theirs = self.avg(self.other_user)

        self.assertEqual(mine["subjects"], ["Математика"])
        self.assertEqual(self.row(mine, "Яблокова")["overall"], "80,0")
        self.assertEqual(theirs["subjects"], ["Химия"])
        self.assertEqual(self.row(theirs, "Яблокова")["overall"], "60,0")

    def test_curator_and_admin_see_all_marks_of_the_group(self):
        chemistry = self.add_lesson(
            self.other_teacher, "Химия", number=2
        )
        self.mark(student=self.anna, score=80)
        self.mark(student=self.anna, pair=chemistry, lesson_date=TUESDAY,
                  score=60)
        self.group.group_curator = self.teacher
        self.group.save()

        for user in (self.teacher_user, self.admin):
            with self.subTest(user=user.username):
                _r, avg = self.avg(user)

                self.assertEqual(avg["subjects"], ["Математика", "Химия"])
                self.assertEqual(self.row(avg, "Яблокова")["overall"], "70,0")

    def test_mark_set_by_the_teacher_is_his_even_in_a_foreign_pair(self):
        chemistry = self.add_lesson(
            self.other_teacher, "Химия", number=2
        )
        self.mark(student=self.anna, pair=chemistry, lesson_date=TUESDAY,
                  score=60, teacher=self.teacher)

        _r, avg = self.avg(self.teacher_user)

        self.assertEqual(avg["subjects"], ["Химия"])

    def test_subject_filter(self):
        self.marks_for_anna()

        _r, avg = self.avg(params=self.avg_params(subject="Физика"))

        self.assertEqual(avg["subjects"], ["Физика"])
        self.assertEqual(self.row(avg, "Яблокова")["overall"], "70,0")

    def test_chosen_subject_without_scores_is_still_a_column(self):
        _r, avg = self.avg(params=self.avg_params(subject="Физика"))

        self.assertEqual(avg["subjects"], ["Физика"])
        self.assertEqual(self.texts(self.row(avg, "Яблокова")), ["—"])

    def test_page_shows_the_table_and_keeps_the_mode_in_links(self):
        self.marks_for_anna()

        response = self.journal(self.admin, self.avg_params())
        html = response.content.decode()

        self.assertContains(response, "journal-avg-grid")
        self.assertContains(response, "Общий")
        self.assertContains(response, "Все выбранные", count=0)
        self.assertRegex(html, r'name="avg" value="1"[^>]* checked')
        self.assertIn("avg=1", response.context["prev_url"])
        self.assertIn("avg=1", response.context["next_url"])

    def test_full_table_does_not_keep_the_mode(self):
        response = self.journal(self.admin, self.week_params())

        self.assertFalse(response.context["averages_mode"])
        self.assertNotIn("avg=1", response.context["prev_url"])
        self.assertNotContains(response, "journal-avg-grid")

    def test_many_groups_have_a_total_row(self):
        self.mark(student=self.anna, score=80)
        self.mark(student=self.stranger, score=60)

        response = self.journal(
            self.admin, self.avg_params(group=[self.group.pk, self.other_group.pk])
        )

        self.assertContains(response, "Все выбранные")
        self.assertEqual(response.context["avg"]["total"]["overall"], "70,0")

    def test_period_too_big_for_the_table_switches_to_averages(self):
        self.mark(student=self.anna, score=80)

        with mock.patch("diary.journal.GRID_MAX_DAY_GROUPS", 3):
            response = self.journal(self.admin, self.week_params())

        self.assertTrue(response.context["averages_mode"])
        self.assertEqual(response.context["auto_averages"], "period")
        self.assertEqual(response.context["columns"], [])
        self.assertContains(response, "показаны средние оценки")
        self.assertEqual(response.context["avg"]["total"]["overall"], "80,0")

    def test_table_too_big_switches_to_averages(self):
        with mock.patch("diary.journal.GRID_MAX_CELLS", 2):
            response = self.journal(self.admin, self.week_params())

        self.assertTrue(response.context["averages_mode"])
        self.assertEqual(response.context["auto_averages"], "size")
        self.assertContains(response, "слишком большой")

    def test_normal_selection_stays_a_full_table(self):
        response = self.journal(self.admin, self.week_params())

        self.assertFalse(response.context["averages_mode"])
        self.assertEqual(response.context["auto_averages"], "")
        self.assertTrue(response.context["has_columns"])

    def test_long_period_is_not_cut_silently(self):
        from django.http import QueryDict

        from .journal import Filters, resolve_period

        self.semester(1, date(2025, 9, 1), date(2026, 12, 31))
        today = date(2026, 10, 19)
        days, _label, _week, _notes = resolve_period(
            Filters(QueryDict("f=1&semester=1"), today), today
        )

        self.assertEqual(len(days), (today - date(2025, 9, 1)).days + 1)
        self.assertGreater(len(days), 400)

    def test_too_many_students_leave_only_group_totals(self):
        self.mark(student=self.anna, score=80)

        with mock.patch("diary.averages.MAX_STUDENT_ROWS", 2):
            response, avg = self.avg()

        self.assertTrue(avg["rows_hidden"])
        self.assertEqual(avg["rows"], [])
        self.assertEqual(avg["groups"][0]["overall"], "80,0")
        self.assertContains(response, "Студентов слишком много")

    def test_without_students_the_page_says_so(self):
        Profile.objects.filter(group=self.group).delete()

        response = self.journal(self.admin, self.avg_params())

        self.assertContains(response, "пока нет студентов")

    def test_without_marks_everything_is_dashes(self):
        _r, avg = self.avg()

        self.assertEqual(avg["total"]["overall"], "—")
        self.assertEqual(avg["total"]["scores"], 0)
        self.assertEqual(self.row(avg, "Яблокова")["overall"], "—")

    def test_scores_are_read_with_one_query(self):
        self.marks_for_anna()

        with CaptureQueriesContext(connection) as queries:
            self.avg()

        marks = [q for q in queries if "DiaryMark" in q["sql"]]

        # Один запрос на баллы и один на зачёты (раунд 66), сколько бы
        # студентов и предметов ни было
        self.assertEqual(len(marks), 2)

    def test_group_totals_in_averages_mode(self):
        self.mark(student=self.anna, score=80)

        response = self.journal(
            self.admin, {"f": "1", "week": "1", "date": "2026-10-19",
                         "avg": "1", "group": "all"},
        )

        self.assertEqual(response.status_code, 200)

        stats = {s["group"].group_name: s for s in response.context["group_stats"]}

        self.assertIsNone(stats["А-01"]["lessons"])
        self.assertEqual(stats["А-01"]["scores"], 1)
        self.assertEqual(stats["А-01"]["average"], "80,0")
        self.assertContains(response, "—")


class JournalFilterBarTests(JournalBase):
    """Панель фильтров: умолчания, «все», запоминание выбора, предметы."""

    COOKIE = "raspisite_journal"

    def test_bar_has_three_popovers_and_a_submit_button(self):
        html = self.journal(self.admin, self.week_params()).content.decode()

        self.assertEqual(html.count("data-pop>"), 3)
        for title in ("Группы", "Семестр / курс", "Предметы", "Показать"):
            self.assertIn(title, html)

        self.assertIn('data-journal-week', html)
        self.assertIn('data-journal-all="semester"', html)
        self.assertIn('data-journal-all="course"', html)

    def test_closed_buttons_do_not_show_the_selection(self):
        html = self.journal(self.admin, self.week_params()).content.decode()
        buttons = re.findall(r'<summary class="jf-button">(.*?)</summary>', html)

        self.assertEqual(buttons, ["Группы", "Семестр / курс", "Предметы"])

    def test_week_is_the_first_chip_of_the_period_list(self):
        html = self.journal(self.admin, self.week_params()).content.decode()
        period = html.split("Семестр / курс")[1]

        self.assertLess(period.index("Неделя"), period.index("Семестры"))
        self.assertLess(period.index("Семестры"), period.index("Курсы"))

    def test_toggle_is_in_the_header_and_blue_when_on(self):
        off = self.journal(self.admin, self.week_params()).content.decode()
        on = self.journal(self.admin, self.week_params(avg="1")).content.decode()

        self.assertIn('class="journal-toggle"', off)
        self.assertIn('class="journal-toggle is-on"', on)
        self.assertIn('for="jf-avg"', on)
        self.assertIn('id="jf-avg"', on)

    def test_group_all_means_every_available_group(self):
        response = self.journal(
            self.admin, {"f": "1", "week": "1", "group": "all"}
        )

        self.assertTrue(response.context["filters"].groups_all)
        self.assertEqual(
            [g.group_name for g in response.context["chosen"]], ["А-01", "Б-02"]
        )
        self.assertIn('value="all" data-all', response.content.decode())

    def test_group_all_for_a_teacher_is_limited_to_his_groups(self):
        response = self.journal(
            self.teacher_user, {"f": "1", "week": "1", "group": "all"}
        )

        self.assertEqual(
            [g.group_name for g in response.context["chosen"]], ["А-01"]
        )

    def test_group_all_wins_over_listed_groups_and_is_kept_in_links(self):
        response = self.journal(
            self.admin,
            {"f": "1", "week": "1", "group": ["all", self.group.pk]},
        )

        self.assertEqual(response.context["filters"].groups, [])
        self.assertIn("group=all", response.context["next_url"])

    def test_teacher_without_choice_gets_his_curated_groups(self):
        self.group.group_curator = self.teacher
        self.group.save()

        response = self.journal(self.teacher_user)

        self.assertEqual(
            [g.group_name for g in response.context["chosen"]], ["А-01"]
        )
        self.assertTrue(response.context["defaulted"])
        self.assertContains(response, "Показаны ваши группы")

    def test_teacher_without_curated_groups_gets_all_of_his(self):
        response = self.journal(self.teacher_user)

        self.assertEqual(
            [g.group_name for g in response.context["chosen"]], ["А-01"]
        )
        self.assertTrue(response.context["defaulted"])

    def test_admin_has_no_default_group(self):
        response = self.journal(self.admin)

        self.assertEqual(response.context["chosen"], [])
        self.assertFalse(response.context["defaulted"])

    def test_explicit_choice_beats_the_default(self):
        response = self.journal(self.teacher_user, {"f": "1", "week": "1"})

        self.assertEqual(response.context["chosen"], [])
        self.assertFalse(response.context["defaulted"])

    def test_submitted_form_is_remembered_in_a_cookie(self):
        response = self.journal(
            self.admin, self.week_params(avg="1", subject="Физика")
        )

        cookie = response.cookies[self.COOKIE]

        self.assertEqual(cookie["samesite"], "Lax")
        self.assertGreater(int(cookie["max-age"]), 24 * 3600)

        from urllib.parse import unquote

        text = unquote(cookie.value)

        self.assertTrue(text.startswith(f"{self.admin.pk}:"))
        self.assertIn(f"group={self.group.pk}", text)
        self.assertIn("avg=1", text)
        # Дата в cookie не хранится: журнал открывается на текущей неделе
        self.assertNotIn("date=", text)

    def test_plain_open_does_not_write_the_cookie(self):
        self.assertNotIn(self.COOKIE, self.journal(self.admin).cookies)

    def test_remembered_choice_is_used_when_nothing_is_chosen(self):
        self.journal(self.admin, self.week_params(self.other_group, avg="1"))

        with today_is(LESSON):
            response = self.client.get(reverse("diary_journal"))

        self.assertTrue(response.context["filters"].restored)
        self.assertTrue(response.context["averages_mode"])
        self.assertEqual(
            [g.group_name for g in response.context["chosen"]], ["Б-02"]
        )
        self.assertTrue(response.context["has_filters"])

    def test_address_beats_the_remembered_choice(self):
        self.journal(self.admin, self.week_params(self.other_group))

        with today_is(LESSON):
            response = self.client.get(
                reverse("diary_journal"), self.week_params(self.group)
            )

        self.assertFalse(response.context["filters"].restored)
        self.assertEqual(
            [g.group_name for g in response.context["chosen"]], ["А-01"]
        )

    def test_remembered_choice_of_another_person_is_ignored(self):
        self.journal(self.admin, self.week_params(self.other_group))
        self.client.cookies[self.COOKIE] = self.client.cookies[self.COOKIE].value
        self.client.force_login(self.teacher_user)

        with today_is(LESSON):
            response = self.client.get(reverse("diary_journal"))

        self.assertFalse(response.context["filters"].restored)

    def test_foreign_groups_in_the_cookie_are_dropped(self):
        self.journal(self.admin, self.week_params(self.other_group))
        value = self.client.cookies[self.COOKIE].value
        # Тот же человек теряет доступ: преподаватель с чужой кукой
        from urllib.parse import quote, unquote

        text = unquote(value).replace(f"{self.admin.pk}:", f"{self.teacher_user.pk}:")
        self.client.force_login(self.teacher_user)
        self.client.cookies[self.COOKIE] = quote(text, safe="")

        with today_is(LESSON):
            response = self.client.get(reverse("diary_journal"))

        self.assertEqual(response.context["chosen"], [])

    def test_broken_cookie_is_ignored(self):
        self.client.force_login(self.admin)

        for junk in ("", "abc", "99999:", "%FF%FE", ":::"):
            with self.subTest(value=junk):
                self.client.cookies[self.COOKIE] = junk

                with today_is(LESSON):
                    response = self.client.get(reverse("diary_journal"))

                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context["filters"].restored)

    def test_reset_forgets_the_choice(self):
        self.journal(self.admin, self.week_params())

        response = self.client.get(reverse("diary_journal"), {"reset": "1"})

        self.assertRedirects(
            response, reverse("diary_journal"), fetch_redirect_response=False
        )
        self.assertEqual(response.cookies[self.COOKIE]["max-age"], 0)

    def test_reset_link_appears_only_with_a_choice(self):
        plain = self.journal(self.admin)
        chosen = self.journal(self.admin, self.week_params())

        self.assertNotContains(plain, "jf-reset")
        self.assertContains(chosen, "jf-reset")
        self.assertIn("reset=1", chosen.context["reset_url"])

    def test_oversized_choice_drops_subjects_from_the_cookie(self):
        from urllib.parse import unquote

        names = [f"Предмет {i} " + "я" * 40 for i in range(80)]
        response = self.journal(
            self.admin, self.week_params(subject=names, avg="1")
        )
        text = unquote(response.cookies[self.COOKIE].value)

        self.assertNotIn("subject=", text)
        self.assertIn("avg=1", text)
        self.assertLess(len(response.cookies[self.COOKIE].value), 4000)

    def test_old_general_address_remembers_the_choice_it_leads_to(self):
        from urllib.parse import unquote

        self.client.force_login(self.admin)

        with today_is(LESSON):
            response = self.client.get(
                reverse("diary_journal_general"), follow=True
            )

        self.assertIn(self.COOKIE, response.cookies)
        self.assertIn("group=all", unquote(response.cookies[self.COOKIE].value))

    def test_subjects_for_a_teacher_are_his_own_plus_curated_groups(self):
        self.add_lesson(self.other_teacher, "Химия")
        self.add_lesson(self.other_teacher, "Биология", group=self.other_group)

        mine = self.journal(self.teacher_user, self.week_params())

        self.assertEqual(mine.context["subject_options"], ["Математика"])

        self.group.group_curator = self.teacher
        self.group.save()

        curator = self.journal(self.teacher_user, self.week_params())

        # Кураторская группа: все её предметы; чужая группа — не его
        self.assertEqual(
            curator.context["subject_options"], ["Математика", "Химия"]
        )

    def test_subject_of_another_group_still_filters(self):
        self.add_lesson(self.other_teacher, "Биология", group=self.other_group)

        response = self.journal(
            self.admin, self.week_params(subject="Биология")
        )

        self.assertEqual(response.context["subjects"], ["Биология"])
        self.assertEqual(response.context["columns"], [])

    def test_replacement_subject_is_offered_to_the_replacing_teacher(self):
        chemistry = self.add_lesson(self.other_teacher, "Химия")
        self.change(
            "REPLACE", day=TUESDAY, pair=chemistry, new_teacher=self.teacher
        )

        response = self.journal(self.teacher_user, self.week_params())

        self.assertIn("Химия", response.context["subject_options"])

    def test_script_has_search_all_and_picked_panel(self):
        script = (DIARY_STATIC / "journal.js").read_text(encoding="utf-8")

        for marker in ("data-pop-search", "data-all", "data-picked",
                       "data-journal-avg", "data-journal-week",
                       "Escape", "data-journal-all"):
            self.assertIn(marker, script)

    def test_css_has_two_rows_on_the_phone_and_blue_toggle(self):
        css = STYLE.read_text(encoding="utf-8")

        self.assertIn(".journal-toggle.is-on {", css)
        self.assertIn("border-color: var(--accent);\n    background: var(--accent);", css)
        self.assertIn("grid-template-columns: 1fr 1fr;", css)
        self.assertIn(".jf [hidden]", css)


class JournalExportTests(JournalBase):
    """CSV по текущим настройкам, разделители групп, серая таблица."""

    def setUp(self):
        self.physics = self.add_lesson(self.teacher, "Физика")

    def export(self, user, params=None, today=LESSON):
        self.client.force_login(user)

        with today_is(today):
            return self.client.get(
                reverse("diary_journal_export"),
                self.week_params() if params is None else params,
            )

    def table(self, response):
        import csv
        import io

        text = response.content.decode("utf-8-sig")

        return list(csv.reader(io.StringIO(text), delimiter=";"))

    def test_file_headers_and_encoding(self):
        response = self.export(self.admin)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn(
            'filename="raspisite_journal_2026-10-19.csv"',
            response["Content-Disposition"],
        )
        self.assertTrue(response.content.startswith("\ufeff".encode("utf-8")))
        self.assertIn(b"\r\n", response.content)

    def test_full_table(self):
        self.mark(student=self.anna, score=80)
        self.mark(student=self.boris, kind=MARK_ABSENT, score=None)
        self.mark(student=self.anna, pair=self.physics, lesson_date=TUESDAY,
                  score=70)

        rows = self.table(self.export(self.admin))
        head, body = rows[0], rows[1:]

        self.assertEqual(head[:4], ["Студент", "Группа", "Оценок", "Средний"])
        self.assertEqual(
            head[4:],
            ["19.10.2026 · 1 пара · Математика",
             "20.10.2026 · 1 пара · Физика"],
        )
        self.assertEqual(len(body), 3)

        by_name = {row[0]: row for row in body}

        self.assertEqual(
            by_name["Яблокова Анна"][1:], ["А-01", "2", "75,0", "80", "70"]
        )
        self.assertEqual(
            by_name["Борисов Борис"][1:], ["А-01", "0", "—", "Н", ""]
        )
        self.assertEqual(
            by_name["Ветрова Вера"][1:], ["А-01", "0", "—", "", ""]
        )
        self.assertTrue(all(len(row) == len(head) for row in rows))

    def test_same_rows_as_the_page(self):
        self.mark(student=self.anna, score=80)

        page = self.journal(self.admin, self.week_params())
        rows = self.table(self.export(self.admin))

        self.assertEqual(
            [row[0] for row in rows[1:]], self.names(page)
        )

    def test_cell_of_a_group_without_the_lesson_is_empty(self):
        self.add_lesson(self.teacher, "Химия", group=self.other_group,
                        weekday=3)

        rows = self.table(
            self.export(self.admin, self.week_params(self.group, self.other_group))
        )
        head = rows[0]
        index = next(i for i, h in enumerate(head) if h.endswith("Химия"))

        for row in rows[1:]:
            self.assertEqual(row[index], "")

    def test_averages_mode_with_group_rows(self):
        self.mark(student=self.anna, score=80)
        self.mark(student=self.anna, pair=self.physics, lesson_date=TUESDAY,
                  score=70)
        self.mark(student=self.stranger, score=60)

        rows = self.table(
            self.export(
                self.admin,
                self.week_params(self.group, self.other_group, avg="1"),
            )
        )

        self.assertEqual(rows[0][0:2], ["Студент", "Группа"])
        self.assertEqual(rows[0][2:], ["Математика", "Физика", "Общий"])
        self.assertEqual(rows[-3][0], "Итого: А-01")
        self.assertEqual(rows[-2][0], "Итого: Б-02")
        self.assertEqual(rows[-1][0], "Все выбранные")
        self.assertEqual(rows[-3][2:], ["80,0", "70,0", "75,0"])
        self.assertEqual(rows[-1][-1], "70,0")

    def test_big_selection_exports_averages_too(self):
        self.mark(student=self.anna, score=80)

        with mock.patch("diary.journal.GRID_MAX_DAY_GROUPS", 3):
            rows = self.table(self.export(self.admin))

        self.assertIn("Общий", rows[0])
        self.assertNotIn("Оценок", rows[0])

    def test_teacher_gets_only_what_he_sees(self):
        chemistry = self.add_lesson(self.other_teacher, "Химия", weekday=3)
        self.mark(student=self.anna, pair=chemistry, lesson_date=date(2026, 10, 21),
                  score=60)

        rows = self.table(self.export(self.teacher_user))

        self.assertFalse(any("Химия" in cell for cell in rows[0]))
        self.assertTrue(any("Математика" in cell for cell in rows[0]))

    def test_formula_like_names_are_escaped(self):
        self.anna.last_name = "=HYPERLINK(1)"
        self.anna.save()

        rows = self.table(self.export(self.admin))

        self.assertTrue(
            any(row[0].startswith("'=HYPERLINK") for row in rows[1:])
        )
        self.assertFalse(any(row[0].startswith("=") for row in rows))

    def test_nothing_chosen_goes_back_to_the_journal(self):
        response = self.export(self.admin, {"f": "1", "week": "1"})

        self.assertRedirects(
            response, reverse("diary_journal"), fetch_redirect_response=False
        )

    def test_students_and_guests_are_refused(self):
        self.assertEqual(self.export(self.anna).status_code, 403)

        self.client.logout()
        response = self.client.get(reverse("diary_journal_export"))

        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])

    def test_foreign_group_is_ignored(self):
        response = self.export(
            self.teacher_user, self.week_params(self.other_group)
        )

        self.assertRedirects(
            response, reverse("diary_journal"), fetch_redirect_response=False
        )

    def test_export_button_carries_the_current_settings(self):
        response = self.journal(self.admin, self.week_params(avg="1"))
        url = response.context["export_url"]

        self.assertTrue(url.startswith(reverse("diary_journal_export") + "?"))
        self.assertIn(f"group={self.group.pk}", url)
        self.assertIn("avg=1", url)
        self.assertIn("date=2026-10-19", url)
        self.assertContains(response, "экспорт по текущим настройкам")
        self.assertContains(response, 'class="date-nav-link journal-export"')

    def test_no_export_button_without_groups(self):
        none = self.journal(self.admin, {"f": "1", "week": "1"})

        self.assertEqual(none.context["export_url"], "")
        self.assertNotContains(none, "экспорт по текущим настройкам")

    def test_button_url_gives_the_same_file_as_the_page_shows(self):
        self.mark(student=self.anna, score=80)

        page = self.journal(self.admin, self.week_params())
        self.client.force_login(self.admin)

        with today_is(LESSON):
            file = self.client.get(page.context["export_url"])

        self.assertEqual(
            [row[0] for row in self.table(file)[1:]], self.names(page)
        )

    # ----- строки-разделители групп -----

    def divider_page(self, **extra):
        return self.journal(
            self.admin,
            self.week_params(self.group, self.other_group, **extra),
        )

    def test_dividers_between_groups_in_the_full_table(self):
        self.mark(student=self.anna, score=80)

        response = self.divider_page()

        self.assertContains(response, 'class="journal-divider"', count=2)
        self.assertContains(response, "занятий: ", count=2)

        flagged = [r["group"] for r in response.context["rows"] if r.get("divider")]

        self.assertEqual(flagged, ["А-01", "Б-02"])

    def test_no_divider_for_a_single_group(self):
        response = self.journal(self.admin, self.week_params())

        self.assertNotContains(response, 'class="journal-divider"')

    def test_dividers_in_averages_carry_group_subtotals(self):
        self.mark(student=self.anna, score=80)
        self.mark(student=self.stranger, score=60)

        response = self.divider_page(avg="1")
        html = response.content.decode()

        self.assertEqual(html.count('class="journal-divider"'), 2)
        # Итоги групп — в разделителях; внизу только «Все выбранные»
        footer = html.split("<tfoot>")[1]

        self.assertIn("Все выбранные", footer)
        self.assertNotIn("А-01", footer)

    def test_single_group_averages_keep_the_group_row_at_the_bottom(self):
        response = self.journal(self.admin, self.week_params(avg="1"))
        footer = response.content.decode().split("<tfoot>")[1]

        self.assertIn("А-01", footer)
        self.assertNotContains(response, 'class="journal-divider"')

    def test_hidden_student_rows_keep_group_rows_at_the_bottom(self):
        with mock.patch("diary.averages.MAX_STUDENT_ROWS", 1):
            response = self.divider_page(avg="1")

        footer = response.content.decode().split("<tfoot>")[1]

        self.assertNotContains(response, 'class="journal-divider"')
        self.assertIn("А-01", footer)
        self.assertIn("Б-02", footer)
        self.assertIn("Все выбранные", footer)

    def test_css_has_gray_table_and_dividers(self):
        css = STYLE.read_text(encoding="utf-8")
        block = css[css.index("Раунд 42"):]

        for selector in (".journal-grid tr.journal-divider th",
                         ".journal-divider-title", "position: sticky;",
                         "background: var(--stat-th);",
                         "background: var(--divider-td);"):
            self.assertIn(selector, block)


class WhiteBackgroundStyleTests(TestCase):
    """Раунды 44 и 48: фон страницы, таблицы без щелей, крупные предметы."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        css = STYLE.read_text(encoding="utf-8")
        cls.head = css[:css.index("Раунд 44")]
        cls.tail = css[css.index("Раунд 44"):]

    def rule(self, selector, text):
        """Тело первого правила, которое начинается с этого селектора."""
        start = text.index("\n" + selector + " {")
        end = text.index("}", start)

        return text[start:end]

    def test_page_uses_the_palette_background(self):
        body = self.rule("body", self.head.replace("html,\nbody", "html"))

        self.assertIn("background: var(--page-bg);", body)
        self.assertNotIn("#f3f4f6", body)

    def test_group_tile_is_white(self):
        tile = self.rule(".diary-group-tile", self.head)

        self.assertIn("background: var(--surface);", tile)
        self.assertNotIn("#f3f4f6", tile)

    def test_cards_keep_a_border_on_white(self):
        self.assertIn(
            "border: 1px solid var(--line-card);", self.rule(".day-card", self.tail)
        )

    def test_diary_tables_have_separate_borders(self):
        grid = self.rule(".diary-grid", self.tail)

        self.assertIn("border-collapse: separate;", grid)
        self.assertIn("border-spacing: 0;", grid)

        cells = self.tail[self.tail.index(".diary-grid th,"):]
        cells = cells[:cells.index("}")]

        self.assertIn("border-right: 1px solid var(--line);", cells)
        self.assertIn("border-bottom: 1px solid var(--line);", cells)

    def test_subject_names_are_bigger(self):
        self.assertIn("font-size: 16px;", self.rule(".pair-name", self.tail))
        self.assertIn(
            "font-size: 13px;", self.rule(".diary-lesson-head", self.tail)
        )


class JournalDesignTests(TestCase):
    def css(self):
        return STYLE.read_text(encoding="utf-8")

    def test_absent_is_red_and_ill_is_blue_squares(self):
        css = self.css()

        self.assertIn(".journal-flag.is-absent {\n    background: var(--danger);", css)
        self.assertIn(".journal-flag.is-ill {\n    background: var(--info);", css)
        self.assertIn("width: 20px;\n    height: 20px;", css)

    def test_groups_are_told_apart_by_gray_and_white_stripes(self):
        css = self.css()

        self.assertIn(
            ".journal-grid tr.journal-stripe-a td,\n"
            ".journal-grid tr.journal-stripe-a th {\n    background: var(--surface);",
            css,
        )
        self.assertIn(
            ".journal-grid tr.journal-stripe-b td,\n"
            ".journal-grid tr.journal-stripe-b th {\n    background: var(--stripe-b-th);",
            css,
        )

    def test_group_column_width_and_offset_match_the_view(self):
        css = self.css()

        self.assertIn(
            ".journal-col-group {\n    width: %dpx;" % GROUP_COLUMN_WIDTH, css
        )
        self.assertIn(
            "position: sticky;\n    left: %dpx;" % STUDENT_COLUMN_WIDTH, css
        )

    def test_script_keeps_course_and_semester_exclusive(self):
        script = (DIARY_STATIC / "journal.js").read_text(encoding="utf-8")

        self.assertIn("data-journal-course", script)
        self.assertIn("data-journal-semester", script)


# ---------------------------------------------------------------------------
# Раунд 24: статистика (средний балл и число оценок) и общий журнал
# ---------------------------------------------------------------------------

class JournalStatsTests(JournalBase):
    def test_average_helpers(self):
        self.assertIsNone(average([]))
        self.assertEqual(average([80, 90]), 85)
        self.assertEqual(format_average(None), "—")
        self.assertEqual(format_average(78.54), "78,5")
        self.assertEqual(format_average(100), "100,0")
        self.assertEqual(format_average(0), "0,0")

    def test_student_row_has_count_and_average_without_absences(self):
        self.add_lesson(self.teacher, "Физика")
        self.mark(student=self.anna, score=85)
        self.mark(student=self.anna, pair=Pair.objects.get(pair_name="Физика"),
                  lesson_date=TUESDAY, score=70)
        self.mark(student=self.boris, kind=MARK_ABSENT, score=None)

        response = self.journal(self.admin, self.week_params())
        rows = {r["name"].split()[0]: r for r in response.context["rows"]}

        self.assertEqual(rows["Яблокова"]["scores"], 2)
        self.assertEqual(rows["Яблокова"]["average"], "77,5")
        self.assertEqual(rows["Борисов"]["scores"], 0)
        self.assertEqual(rows["Борисов"]["average"], "—")
        self.assertEqual(response.context["scores_count"], 2)
        self.assertEqual(response.context["average"], "77,5")

    def test_zero_is_a_real_score(self):
        self.mark(student=self.anna, score=0)
        self.mark(student=self.boris, score=100)

        response = self.journal(self.admin, self.week_params())

        self.assertEqual(response.context["scores_count"], 2)
        self.assertEqual(response.context["average"], "50,0")

    def test_stats_follow_the_subject_filter(self):
        self.add_lesson(self.teacher, "Физика")
        self.mark(student=self.anna, score=90)
        self.mark(student=self.anna, pair=Pair.objects.get(pair_name="Физика"),
                  lesson_date=TUESDAY, score=50)

        response = self.journal(
            self.admin, self.week_params(subject="Физика")
        )

        self.assertEqual(response.context["average"], "50,0")

    def test_table_shows_stat_columns_and_summary(self):
        self.mark(student=self.anna, score=85)

        response = self.journal(self.admin, self.week_params())

        self.assertContains(response, 'class="journal-col-stat"', count=2)
        self.assertContains(response, "Средний балл:")
        self.assertContains(response, "Оценок:")
        self.assertEqual(
            response.context["table_width"],
            STUDENT_COLUMN_WIDTH + GROUP_COLUMN_WIDTH + 2 * STAT_COLUMN_WIDTH
            + MARK_COLUMN_WIDTH,
        )

    def test_stat_column_width_matches_css(self):
        css = STYLE.read_text(encoding="utf-8")

        self.assertIn(
            ".journal-col-stat {\n    width: %dpx;" % STAT_COLUMN_WIDTH, css
        )


class GeneralJournalRedirectTests(JournalBase):
    """«Общий журнал» слит с журналом: старый адрес ведёт на новую страницу."""

    def old(self, user, params=None, today=LESSON, **extra):
        self.client.force_login(user)

        with today_is(today):
            return self.client.get(
                reverse("diary_journal_general"), params or {}, **extra
            )

    def target(self, response):
        from urllib.parse import parse_qs, urlsplit

        location = urlsplit(response["Location"])

        return location.path, parse_qs(location.query)

    def test_access(self):
        url = reverse("diary_journal_general")

        self.assertRedirects(
            self.client.get(url), f"{reverse('login')}?next={url}"
        )
        self.assertEqual(self.old(self.anna).status_code, 403)

    def test_bare_address_opens_all_groups_with_averages(self):
        response = self.old(self.admin)

        self.assertEqual(response.status_code, 302)

        path, query = self.target(response)

        self.assertEqual(path, reverse("diary_journal"))
        self.assertEqual(query["f"], ["1"])
        self.assertEqual(query["week"], ["1"])
        self.assertEqual(query["avg"], ["1"])
        self.assertEqual(query["group"], ["all"])

    def test_address_with_a_submitted_form_keeps_its_parameters(self):
        _path, query = self.target(
            self.old(self.admin, {"f": "1", "semester": "2", "reset": "1"})
        )

        self.assertEqual(query["semester"], ["2"])
        self.assertEqual(query["group"], ["all"])
        self.assertNotIn("avg", query)
        self.assertNotIn("week", query)
        self.assertNotIn("reset", query)

    def test_chosen_groups_are_not_replaced_by_all(self):
        _path, query = self.target(
            self.old(self.admin, self.week_params(self.other_group))
        )

        self.assertEqual(query["group"], [str(self.other_group.pk)])

    def test_following_the_redirect_shows_every_available_group(self):
        admin = self.old(self.admin, follow=True)
        teacher = self.old(self.teacher_user, follow=True)

        self.assertEqual(
            [g.group_name for g in admin.context["chosen"]], ["А-01", "Б-02"]
        )
        self.assertEqual(
            [g.group_name for g in teacher.context["chosen"]], ["А-01"]
        )
        self.assertTrue(admin.context["averages_mode"])

    def test_no_separate_general_page_is_left(self):
        response = self.journal(self.admin)

        self.assertNotContains(response, "Общий журнал")
        self.assertTemplateNotUsed(response, "diary/journal_general.html")


class JournalAllGroupsTests(JournalBase):
    """Итоги по группам (то, что раньше показывал общий журнал)."""

    def page(self, user, params=None, today=LESSON):
        params = {"f": "1", "week": "1", "date": "2026-10-19",
                  "group": "all", **(params or {})}

        return self.journal(user, params, today)

    def stats(self, response):
        return {
            item["group"].group_name: item
            for item in response.context["group_stats"]
        }

    def test_all_available_groups(self):
        admin = self.stats(self.page(self.admin))
        teacher = self.stats(self.page(self.teacher_user))

        self.assertEqual(sorted(admin), ["А-01", "Б-02"])
        self.assertEqual(sorted(teacher), ["А-01"])

    def test_group_rows_and_totals(self):
        self.mark(student=self.anna, score=80)
        self.mark(student=self.boris, score=60)
        self.mark(student=self.vera, kind=MARK_ILL, score=None)

        response = self.page(self.admin)
        stats = self.stats(response)

        self.assertEqual(
            (stats["А-01"]["students"], stats["А-01"]["lessons"],
             stats["А-01"]["scores"], stats["А-01"]["average"]),
            (3, 1, 2, "70,0"),
        )
        self.assertEqual(
            (stats["Б-02"]["students"], stats["Б-02"]["lessons"],
             stats["Б-02"]["scores"], stats["Б-02"]["average"]),
            (1, 0, 0, "—"),
        )
        self.assertEqual(response.context["students_count"], 4)
        self.assertEqual(response.context["scores_count"], 2)
        self.assertEqual(response.context["average"], "70,0")

    def test_group_without_lessons_still_counts_students(self):
        Day.objects.filter(group=self.group).delete()
        response = self.page(self.admin, {"date": "2026-11-02"})

        self.assertEqual(self.stats(response)["А-01"]["students"], 3)
        self.assertEqual(self.stats(response)["А-01"]["lessons"], 0)

    def test_explicit_group_narrows_the_list(self):
        response = self.journal(self.admin, self.week_params(self.other_group))

        self.assertEqual(list(self.stats(response)), ["Б-02"])

    def test_subjects_are_offered_whatever_the_groups(self):
        self.add_lesson(self.teacher, "Физика")

        none = self.page(self.admin)
        some = self.journal(self.admin, self.week_params(subject="Физика"))

        for response in (none, some):
            self.assertEqual(
                response.context["subject_options"], ["Математика", "Физика"]
            )

        self.assertEqual(self.stats(some)["А-01"]["lessons"], 1)

    def test_teacher_stats_cover_only_own_subjects(self):
        foreign = self.add_lesson(self.other_teacher, "Химия")
        self.mark(student=self.anna, score=80)
        self.mark(student=self.anna, pair=foreign, lesson_date=TUESDAY, score=20)

        mine = self.stats(self.page(self.teacher_user))["А-01"]
        admin = self.stats(self.page(self.admin))["А-01"]

        self.assertEqual((mine["lessons"], mine["average"]), (1, "80,0"))
        self.assertEqual((admin["lessons"], admin["average"]), (2, "50,0"))

    def test_curator_stats_cover_all_subjects(self):
        foreign = self.add_lesson(self.other_teacher, "Химия")
        self.group.group_curator = self.teacher
        self.group.save()
        self.mark(student=self.anna, pair=foreign, lesson_date=TUESDAY, score=20)

        stats = self.stats(self.page(self.teacher_user))["А-01"]

        self.assertEqual((stats["lessons"], stats["scores"]), (2, 1))

    def test_semester_period(self):
        self.semester()

        response = self.journal(
            self.admin, {"f": "1", "semester": "1", "group": "all"}
        )

        self.assertFalse(response.context["week_mode"])
        self.assertEqual(self.stats(response)["А-01"]["lessons"], 7)

    def test_links_to_the_journal_do_not_mention_the_general_one(self):
        self.client.force_login(self.teacher_user)

        with today_is(LESSON):
            home = self.client.get(reverse("diary_home"))

        self.assertContains(home, reverse("diary_journal"))
        self.assertContains(home, "Все группы")

    def test_teacher_without_groups_gets_a_hint(self):
        nobody, _ = make_teacher_user("Сидоров С. С.", "sidorov@gmail.com")

        response = self.page(nobody)

        self.assertContains(response, "нет групп для журнала")

    def test_query_count_does_not_grow_with_groups(self):
        self.semester()

        self.client.force_login(self.admin)
        params = {"f": "1", "group": "all"}

        with today_is(AFTER):
            self.client.get(reverse("diary_journal"), params)

            with CaptureQueriesContext(connection) as few:
                self.client.get(reverse("diary_journal"), params)

        for number in range(5):
            group = Group.objects.create(
                group_tag=self.faculty,
                group_name=f"В-0{number}", group_course=self.group.group_course,
                shift=self.group.shift,
            )
            make_student(f"s{number}", f"Студентов{number}", "Иван", group)
            self.add_lesson(self.teacher, f"Предмет{number}", weekday=3,
                            group=group)

        with today_is(AFTER):
            with CaptureQueriesContext(connection) as many:
                self.client.get(reverse("diary_journal"), params)

        self.assertLess(len(many), 40)
        self.assertEqual(len(many), len(few))


# ---------------------------------------------------------------------------
# Раунд 25: список групп дневника по макету (шапка: название, поиск, теги)
# ---------------------------------------------------------------------------

class GroupListDesignTests(LessonBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.tag_a = GroupTag.objects.create(code=tag_code("Программирование"), tag_name="Программирование")
        cls.tag_b = GroupTag.objects.create(code=tag_code("Дизайн"), tag_name="Дизайн")
        cls.group.group_tag = cls.tag_a
        cls.group.save()
        other = Group.objects.get(group_name="Б-02")
        other.group_tag = cls.tag_b
        other.save()

    def home(self, user, **params):
        self.client.force_login(user)

        with today_is(LESSON):
            return self.client.get(reverse("diary_home"), params)

    def names(self, response):
        return [group.group_name for group in response.context["groups"]]

    def test_header_has_search_and_tags_and_tiles_come_after(self):
        html = self.home(self.admin).content.decode()

        head = html.index("page-head-actions")
        search = html.index("diary-choice-search")
        select = html.index('name="tag"')
        tiles = html.index("diary-group-grid")

        self.assertLess(head, search)
        self.assertLess(search, select)
        self.assertLess(select, tiles)
        self.assertIn("<h1>ДНЕВНИК</h1>", html)

    def test_tag_select_lists_all_tags_and_marks_the_chosen_one(self):
        response = self.home(self.admin, tag=self.tag_b.pk)

        self.assertContains(response, "Все теги")
        self.assertContains(response, f'<option value="{self.tag_a.pk}">')
        self.assertContains(response, f'<option value="{self.tag_b.pk}" selected>')
        self.assertEqual(
            [tag.tag_name for tag in response.context["group_tags"]],
            ["Дизайн", "Программирование"],
        )

    def test_tag_select_has_only_tags_of_available_groups(self):
        response = self.home(self.teacher_user)

        self.assertEqual(
            [tag.tag_name for tag in response.context["group_tags"]],
            ["Программирование"],
        )

    def test_tag_filter(self):
        self.assertEqual(
            self.names(self.home(self.admin, tag=self.tag_b.pk)), ["Б-02"]
        )
        self.assertEqual(
            self.names(self.home(self.admin, tag=self.tag_a.pk)), ["А-01"]
        )

    def test_bad_or_foreign_tag_is_ignored(self):
        self.assertEqual(
            self.names(self.home(self.teacher_user, tag=self.tag_b.pk)),
            ["А-01"],
        )
        self.assertEqual(
            self.names(self.home(self.admin, tag="abc")), ["А-01", "Б-02"]
        )
        self.assertEqual(
            self.names(self.home(self.admin, tag="99999999999")),
            ["А-01", "Б-02"],
        )

    def test_tag_and_search_work_together(self):
        self.assertEqual(
            self.names(self.home(self.admin, tag=self.tag_a.pk, q="Б-")), []
        )
        self.assertEqual(
            self.names(self.home(self.admin, tag=self.tag_a.pk, q="А-")),
            ["А-01"],
        )

    def test_nothing_found_for_the_tag(self):
        response = self.home(self.admin, tag=self.tag_a.pk, q="Б-")

        self.assertContains(response, "групп не нашлось")
        self.assertContains(response, "Сбросить")

    def test_untagged_group_is_hidden_by_a_tag_filter(self):
        Group.objects.create(
            group_tag=self.faculty,
            group_name="В-03", group_course=self.group.group_course,
            shift=self.group.shift,
        )

        response = self.home(self.admin, tag=self.tag_a.pk)

        self.assertEqual(self.names(response), ["А-01"])
        self.assertIn("В-03", self.names(self.home(self.admin)))

    def test_reset_link_only_when_something_is_chosen(self):
        self.assertNotContains(self.home(self.admin), "Сбросить")
        self.assertContains(self.home(self.admin, q="А"), "Сбросить")
        self.assertContains(
            self.home(self.admin, tag=self.tag_a.pk), "Сбросить"
        )

    def test_teachers_day_is_kept_in_the_form(self):
        response = self.home(self.teacher_user, date="2026-10-20")

        self.assertContains(
            response, '<input type="hidden" name="date" value="2026-10-20">',
            html=True,
        )
        self.assertContains(response, "?date=2026-10-19")  # день назад

    def test_search_and_tags_are_not_shown_without_groups(self):
        response = self.home(self.other_user)  # преподаватель без групп

        self.assertNotContains(response, "diary-choice-search")

    def test_teacher_day_navigation_moved_into_lessons_card(self):
        response = self.home(self.teacher_user)

        self.assertContains(response, "diary-lessons-head")
        self.assertContains(response, "← День")

    def test_journal_links_are_a_separate_row(self):
        response = self.home(self.admin)

        self.assertContains(response, 'class="diary-subnav"')
        self.assertContains(response, reverse("diary_journal"))
        self.assertContains(response, reverse("diary_journal_general"))


class GroupListCssTests(TestCase):
    def css(self):
        return STYLE.read_text(encoding="utf-8")

    def test_three_columns_centered_tiles_with_big_name(self):
        css = self.css()

        self.assertIn(
            ".diary-group-grid {\n    display: grid;\n"
            "    grid-template-columns: repeat(3, minmax(0, 1fr));",
            css,
        )
        self.assertIn("    text-align: center;\n    text-decoration: none;", css)
        self.assertIn(".diary-group-name {\n    font-size: 26px;", css)

    def test_grid_gets_narrower_on_small_screens(self):
        css = self.css()
        block = css[css.index(".diary-group-grid {"):]

        self.assertIn("repeat(2, minmax(0, 1fr))", block)
        self.assertIn("grid-template-columns: minmax(0, 1fr);", block)

    def test_script_submits_the_form_on_tag_change(self):
        script = (DIARY_STATIC / "choice.js").read_text(encoding="utf-8")

        self.assertIn("data-diary-choice", script)
        self.assertIn("form.submit()", script)
