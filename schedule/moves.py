"""Перенос пары: правила окна, занятые кабинеты, оценки (раунд 54).

Здесь только проверки и перенос оценок; сами правки создаёт
schedule/views/changes_pages.py, расписание считает schedule/changes.py.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model

from . import site_settings
from .changes import (
    CANCEL,
    MOVE,
    _is_move_target,
    find_change,
    index_changes,
    slot_room,
)
from .limits import MOVE_WINDOW_DAYS  # noqa: F401  (значение по умолчанию; тесты)
from .models import ROLE_STUDENT, Day
from .versions import active_q
from .weeks import week_filter, week_kind


def edit_date_error(day, today):
    """Текст ошибки, если правку на эту дату вносить нельзя, иначе ""."""
    if day < today:
        return (
            "Правки на прошедшие даты запрещены: "
            "изменить можно сегодняшний день и будущие."
        )

    return ""


def window_days():
    """Окно переноса кликом в днях (настройка сайта, по умолчанию 14)."""
    return site_settings.get(site_settings.MOVE_WINDOW)


def window_end(today):
    """Последний день окна переноса кликом."""
    return today + timedelta(days=window_days())


def click_window_error(day, today):
    """Перенос кликом разрешён только от сегодня до сегодня + N дней."""
    if day < today:
        return "Перенести на прошедшую дату нельзя."

    if day > window_end(today):
        return (
            f"Кликом можно переносить не дальше чем на {window_days()} "
            "дней вперёд. Для более далёкой даты откройте форму переноса "
            "(кнопка «Перенос» без клика)."
        )

    return ""


def far_warning(day, today):
    """Мягкое предупреждение для формы: дата за пределами окна."""
    if day > window_end(today):
        return (
            f"Перенос сохранён, но он дальше чем на {window_days()} дней "
            "вперёд. Проверьте, что дата верная."
        )

    return ""


def _same_room(first, second):
    return bool(first) and (
        " ".join(first.split()).lower() == " ".join(second.split()).lower()
    )


def room_conflict(room, day, number, changes, group_id, skip_change_id=None):
    """Название группы, которая в этот день и на этой паре занимает кабинет,
    или None. Правки учитываются; пары самой группы не в счёт (их занятость
    проверяет слот группы)."""
    if not room:
        return None

    others = [c for c in changes if c.pk != skip_change_id]
    index = index_changes(others)

    records = Day.objects.filter(
        active_q(day),
        weekday_id=day.isoweekday(),
        week__in=week_filter(week_kind(day)),
        pair_number=number,
    ).exclude(group_id=group_id).select_related("group", "pair")

    for record in records:
        if not _same_room(slot_room(record), room):
            continue

        change = find_change(
            index, day, record.group_id, record.pair_id, number
        )

        if change is not None and change.change_type in (CANCEL, MOVE):
            continue

        return record.group.group_name

    for change in others:
        if (
            _is_move_target(change, day)
            and change.new_pair_number == number
            and change.group_id != group_id
            and _same_room(change.group.room, room)
        ):
            return change.group.group_name

    return None


def shift_marks(group_id, pair_id, from_day, from_number, to_day, to_number):
    """Оценки студентов группы переезжают вместе с занятием.

    Запись оценки привязана к паре, дате и номеру занятия; при переносе
    дневник ищет оценки по новому слоту, поэтому ключ нужно обновить.
    Обновление без сигналов: уведомлений об оценках не будет, сам перенос
    записан в журнал и в уведомления.
    """
    from diary.models import Mark

    students = get_user_model().objects.filter(
        profile__role=ROLE_STUDENT, profile__group_id=group_id
    )

    return Mark.objects.filter(
        student__in=students,
        pair_id=pair_id,
        lesson_date=from_day,
        pair_number=from_number,
    ).update(lesson_date=to_day, pair_number=to_number)
