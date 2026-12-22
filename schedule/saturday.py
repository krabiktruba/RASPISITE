"""Суббота: карточка «Выходной» и рабочая суббота (раунд 59).

Суббота остаётся обычной карточкой недели. Пока в ней нет пар, вместо
пустых строк пишется «Выходной». Рабочая суббота — это суббота, в которой
у группы есть пары: свои по недельному расписанию (день «Суббота» в
редакторе) или перенесённые сюда целым днём (массовая правка «Перенос
всего дня»). Отдельной настройки нет: пары в субботе и делают её рабочей.
"""

from datetime import timedelta

from .changes import MOVE
from .models import Day, ScheduleChange
from .versions import overlap_q
from .weeks import WEEK_EVERY, load_semesters, week_kind

SATURDAY = 6

FREE_LABEL = "Выходной"
WORKING_LABEL = "Рабочая суббота"


def is_saturday(day):
    return day.isoweekday() == SATURDAY


def free_saturday(day, cells):
    """Суббота без пар: cells — что есть в ячейках пар (пусто = нет пары)."""
    return is_saturday(day) and not any(cells)


def working_saturday(day, cells):
    """Суббота, в которой есть хотя бы одна пара."""
    return is_saturday(day) and any(cells)


def working_saturdays(first, last, group=None):
    """Рабочие субботы между first и last: множество дат.

    group — одна группа или None (тогда любая). Субботы с недельным
    расписанием считаются по виду недели (верхняя/нижняя), перенесённые
    сюда пары — по правкам. Праздники отсеивает вызывающий.
    """
    saturdays = []
    current = first + timedelta(days=(SATURDAY - first.isoweekday()) % 7)

    while current <= last:
        saturdays.append(current)
        current += timedelta(days=7)

    if not saturdays:
        return set()

    template = Day.objects.filter(
        overlap_q(saturdays[0], saturdays[-1]), weekday_id=SATURDAY
    )
    moved = ScheduleChange.objects.filter(
        change_type=MOVE,
        new_calendar__date__in=saturdays,
        new_pair_number__isnull=False,
    )

    if group is not None:
        template = template.filter(group_id=group.pk)
        moved = moved.filter(group_id=group.pk)

    weeks = set(template.values_list("week", flat=True))
    result = set(moved.values_list("new_calendar__date", flat=True))

    if weeks:
        semesters = load_semesters()

        for current in saturdays:
            if WEEK_EVERY in weeks or week_kind(current, semesters) in weeks:
                result.add(current)

    return result
