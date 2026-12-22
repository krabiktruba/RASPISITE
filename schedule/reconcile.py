"""Сверка заполненности (раунд 85): что в Кузне ещё не задано.

Только чтение: ничего не меняет. Каждая проверка — строка со статусом
OK / WARN / PROBLEM, текстом и адресом раздела, где это исправить.
Что именно считается «заполненным», решил я (учебный год и два семестра на
сегодня, периоды в году, звонки на все пары и перемены каждой смены); если
колледжу нужно иначе — подправим.
"""

from django.urls import reverse

from . import site_settings
from .group_names import is_standard_name
from .limits import BREAK_COUNT, LAST_PAIR
from .models import (
    ROLE_STUDENT,
    AcademicYear,
    BreakHours,
    Course,
    Group,
    Period,
    Profile,
    Shift,
    StudyHours,
)

OK = "ok"
WARN = "warn"
PROBLEM = "problem"

EXAMPLES = 5


def _item(level, title, text, url=""):
    return {"level": level, "title": title, "text": text, "url": url}


def _year_checks(today):
    calendar = reverse("calendar")
    year = AcademicYear.objects.filter(
        start_date__lte=today, end_date__gte=today
    ).first()

    if year is None:
        return [_item(
            PROBLEM, "Учебный год",
            f"На {today:%d.%m.%Y} учебный год не задан.", calendar,
        ), _item(
            WARN, "Семестры",
            "Без учебного года семестры не проверяются.", calendar,
        )]

    items = [_item(
        OK, "Учебный год",
        f"{year.name}: {year.start_date:%d.%m.%Y} — {year.end_date:%d.%m.%Y}.",
        calendar,
    )]
    semesters = list(year.semesters())

    if len(semesters) < 2:
        items.append(_item(
            WARN, "Семестры",
            f"В учебном году задано семестров: {len(semesters)} из 2.",
            calendar,
        ))
    else:
        items.append(_item(
            OK, "Семестры", f"Задано семестров: {len(semesters)}.", calendar,
        ))

    periods = Period.objects.filter(
        start_date__lte=year.end_date, end_date__gte=year.start_date
    ).count()

    if periods:
        items.append(_item(
            OK, "Каникулы, практика, сессия",
            f"Периодов в учебном году: {periods}.", calendar,
        ))
    else:
        items.append(_item(
            WARN, "Каникулы, практика, сессия",
            "В учебном году не задан ни один период.", calendar,
        ))

    return items


def _bells_checks():
    workshop = reverse("workshop")
    shifts = list(Shift.objects.order_by("shift_id"))

    if not shifts:
        return [_item(PROBLEM, "Звонки", "Не задано ни одной смены.", workshop)]

    items = []

    for shift in shifts:
        pairs = StudyHours.objects.filter(shift=shift).count()
        breaks = BreakHours.objects.filter(shift=shift).count()
        title = f"Звонки, смена {shift.shift_id}"

        if pairs == LAST_PAIR and breaks == BREAK_COUNT:
            items.append(_item(
                OK, title,
                f"Пар: {pairs}, перемен: {breaks}.", workshop,
            ))
        else:
            items.append(_item(
                WARN, title,
                f"Задано пар {pairs} из {LAST_PAIR}, перемен {breaks} "
                f"из {BREAK_COUNT}.", workshop,
            ))

    return items


def _group_checks():
    groups = list(Group.objects.all())
    odd = [
        group.group_name for group in groups
        if "(вып. " not in group.group_name
        and not is_standard_name(group.group_name)
    ]
    items = []

    if not Course.objects.exists():
        items.append(_item(
            PROBLEM, "Курсы", "Справочник курсов пуст.", reverse("workshop"),
        ))

    if odd:
        shown = ", ".join(odd[:EXAMPLES]) + (" и др." if len(odd) > EXAMPLES else "")
        items.append(_item(
            WARN, "Названия групп",
            f"Не по образцу «ПО-107» ({len(odd)}): {shown}. Такие группы "
            "перевод на следующий курс не трогает.", reverse("groups"),
        ))
    else:
        items.append(_item(
            OK, "Названия групп", "Все названия по образцу.", reverse("groups"),
        ))

    without_group = Profile.objects.filter(
        role=ROLE_STUDENT, group__isnull=True
    ).count()

    if without_group:
        items.append(_item(
            WARN, "Студенты без группы",
            f"Студентов без группы: {without_group}.", reverse("users"),
        ))
    else:
        items.append(_item(
            OK, "Студенты без группы", "Таких нет.", reverse("users"),
        ))

    return items


def _settings_checks():
    changed = [row for row in site_settings.rows() if not row["is_default"]]

    if not changed:
        return [_item(OK, "Настройки", "Все настройки стандартные.")]

    parts = [
        f"{row['definition'].label}: {row['value']} {row['definition'].unit}"
        for row in changed
    ]

    return [_item(OK, "Настройки", "Изменены: " + "; ".join(parts) + ".")]


def run(today):
    """Все проверки по порядку."""
    return (
        _year_checks(today) + _bells_checks() + _group_checks()
        + _settings_checks()
    )


def counts(items):
    """Сводка: сколько проблем и предупреждений."""
    return {
        PROBLEM: sum(1 for item in items if item["level"] == PROBLEM),
        WARN: sum(1 for item in items if item["level"] == WARN),
    }
