"""Начальные справочники: курсы 1–4, смены 1–2 и дни недели Пн–Сб.

    python manage.py init_reference

Запускается один раз после `python manage.py migrate` (раньше это делал
database/create_db.py). Повторный запуск безопасен: ничего не дублируется.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from schedule.models import Course, Shift, Weekday

COURSES = (1, 2, 3, 4)
SHIFTS = (1, 2)
WEEKDAYS = (
    (1, "Понедельник"),
    (2, "Вторник"),
    (3, "Среда"),
    (4, "Четверг"),
    (5, "Пятница"),
    (6, "Суббота"),
)


def init_reference():
    """Добавляет недостающие строки справочников; возвращает, сколько добавлено."""
    added = 0

    with transaction.atomic():
        for course_id in COURSES:
            added += Course.objects.get_or_create(course_id=course_id)[1]

        for shift_id in SHIFTS:
            added += Shift.objects.get_or_create(shift_id=shift_id)[1]

        for weekday_id, name in WEEKDAYS:
            added += Weekday.objects.get_or_create(
                weekday_id=weekday_id, defaults={"weekday_name": name}
            )[1]

    return added


class Command(BaseCommand):
    help = "Создаёт курсы, смены и дни недели (безопасно запускать повторно)."

    def handle(self, *args, **options):
        added = init_reference()

        if added:
            self.stdout.write(f"Добавлено записей: {added}.")
        else:
            self.stdout.write("Справочники уже заполнены.")
