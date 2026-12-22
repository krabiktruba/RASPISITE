"""Миграции, ограничения базы и начальные справочники (раунд 46)."""

from datetime import time
from io import StringIO

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase

from .changes import CHANGE_TYPES
from .management.commands.init_reference import (
    COURSES,
    SHIFTS,
    WEEKDAYS,
    init_reference,
)
from .models import (
    CHANGE_TYPE_VALUES,
    BreakHours,
    Course,
    Day,
    ScheduleChange,
    Semester,
    Shift,
    StudyHours,
    Weekday,
)


class MigrationFilesTests(TestCase):
    """Миграции есть и совпадают с моделями."""

    def test_models_have_no_unsaved_changes(self):
        first = settings.BASE_DIR / "schedule" / "migrations" / "0001_initial.py"

        if not first.exists():
            self.fail(
                "Миграций ещё нет. Создайте их командой:\n"
                "    python manage.py makemigrations schedule diary"
            )

        out = StringIO()

        try:
            call_command(
                "makemigrations", "--check", "--dry-run",
                stdout=out, stderr=out,
            )
        except SystemExit:
            self.fail(
                "Модели изменились, а миграции нет. Выполните "
                "`python manage.py makemigrations` и добавьте новые "
                "файлы в проект.\n" + out.getvalue()
            )


class DatabaseRulesTests(TestCase):
    """Правила, которые раньше жили только в SQL-скриптах, теперь в моделях."""

    def constraint(self, model, name):
        for item in model._meta.constraints:
            if item.name == name:
                return item

        self.fail(f"У {model.__name__} нет ограничения {name}")

    def assert_rejects(self, model, name, **fields):
        with self.assertRaises(ValidationError, msg=name):
            self.constraint(model, name).validate(model, model(**fields))

    def assert_allows(self, model, name, **fields):
        self.constraint(model, name).validate(model, model(**fields))

    def test_course_is_from_one_to_four(self):
        self.assert_allows(Course, "course_id_range", course_id=4)
        self.assert_rejects(Course, "course_id_range", course_id=5)
        self.assert_rejects(Course, "course_id_range", course_id=0)

    def test_weekday_is_monday_to_saturday(self):
        self.assert_allows(Weekday, "weekday_id_range", weekday_id=6)
        self.assert_rejects(Weekday, "weekday_id_range", weekday_id=7)

    def test_semester_number_is_from_one_to_eight(self):
        self.assert_allows(Semester, "semester_number_range", semester_number=8)
        self.assert_rejects(Semester, "semester_number_range", semester_number=9)

    def test_pair_numbers_are_limited_everywhere(self):
        for model, name in (
            (Day, "day_pair_number_range"),
            (StudyHours, "study_hours_pair_number_range"),
        ):
            self.assert_allows(model, name, pair_number=4)
            self.assert_rejects(model, name, pair_number=5)
            self.assert_rejects(model, name, pair_number=0)

    def test_break_number_is_limited(self):
        self.assert_allows(BreakHours, "break_hours_number_range", break_number=3)
        self.assert_rejects(BreakHours, "break_hours_number_range", break_number=4)

    def test_lesson_and_break_must_end_after_start(self):
        self.assert_allows(
            StudyHours, "study_hours_time_order",
            pair_start_time=time(8, 0), pair_end_time=time(9, 30),
        )
        self.assert_rejects(
            StudyHours, "study_hours_time_order",
            pair_start_time=time(9, 30), pair_end_time=time(9, 30),
        )
        self.assert_rejects(
            BreakHours, "break_hours_time_order",
            break_start_time=time(10, 0), break_end_time=time(9, 50),
        )

    def test_change_type_is_one_of_known_values(self):
        for value in CHANGE_TYPES:
            self.assert_allows(
                ScheduleChange, "schedule_change_type_valid", change_type=value
            )

        self.assert_rejects(
            ScheduleChange, "schedule_change_type_valid", change_type="DROP"
        )

    def test_model_and_changes_module_agree_on_change_types(self):
        self.assertEqual(set(CHANGE_TYPE_VALUES), set(CHANGE_TYPES))


class InitReferenceTests(TestCase):
    """Начальные справочники: курсы, смены, дни недели."""

    def test_command_fills_reference_tables(self):
        out = StringIO()
        call_command("init_reference", stdout=out)

        self.assertEqual(
            set(Course.objects.values_list("course_id", flat=True)),
            set(COURSES),
        )
        self.assertEqual(
            set(Shift.objects.values_list("shift_id", flat=True)), set(SHIFTS)
        )
        self.assertEqual(
            dict(Weekday.objects.values_list("weekday_id", "weekday_name")),
            dict(WEEKDAYS),
        )
        self.assertIn("Добавлено", out.getvalue())

    def test_second_run_adds_nothing(self):
        init_reference()
        counts = (Course.objects.count(), Shift.objects.count(),
                  Weekday.objects.count())

        out = StringIO()
        call_command("init_reference", stdout=out)

        self.assertEqual(
            counts,
            (Course.objects.count(), Shift.objects.count(),
             Weekday.objects.count()),
        )
        self.assertIn("уже заполнены", out.getvalue())

    def test_existing_weekday_name_is_not_overwritten(self):
        Weekday.objects.create(weekday_id=1, weekday_name="Пн")
        init_reference()

        self.assertEqual(Weekday.objects.get(weekday_id=1).weekday_name, "Пн")
