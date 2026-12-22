"""Замена преподавателя (раунд 55): кто может заменить и кто свободен.

Правило: заменить может только преподаватель с тем же тегом (тег — это
профессия или специализация; у преподавателя он один, задаёт его админ).
Если у заменяемого преподавателя тега нет, ограничения нет: подойдёт любой.
Преподаватель без тега заменить преподавателя с тегом не может.

«Свободен» значит: в этот день на этой паре у него нет занятия ни в одной
группе (с учётом правок: отменённые и перенесённые пары его не держат,
замены, наоборот, ставят на место) и он не назначен на другую замену.
"""

from .access import real_teachers
from .changes import (
    CANCEL,
    MOVE,
    REPLACE,
    _is_move_target,
    find_change,
    index_changes,
)
from .models import Day
from .versions import active_q
from .weeks import week_filter, week_kind


def candidates_for(teacher_id):
    """Преподаватели, которые вправе заменить `teacher_id` (queryset)."""
    tag_id = (
        real_teachers()
        .filter(pk=teacher_id)
        .values_list("teacher_tag_id", flat=True)
        .first()
    )
    others = real_teachers().exclude(pk=teacher_id)

    if tag_id is None:
        return others

    return others.filter(teacher_tag_id=tag_id)


def can_replace(original_id, new_id):
    """Можно ли заменить `original_id` преподавателем `new_id`."""
    return candidates_for(original_id).filter(pk=new_id).exists()


def tag_error(original, teacher):
    """Текст ошибки, если у преподавателей разные теги, иначе пустая строка."""
    if original is None or teacher is None:
        return ""

    if original.teacher_tag_id is None:
        return ""

    if teacher.teacher_tag_id == original.teacher_tag_id:
        return ""

    return (
        f"Заменять можно только преподавателем с тем же тегом "
        f"(«{original.teacher_tag.tag_name}»). У "
        f"{teacher.teacher_name} "
        + (
            f"тег «{teacher.teacher_tag.tag_name}»."
            if teacher.teacher_tag_id else "тега нет."
        )
    )


def busy_teachers(day, number, changes, skip_change_id=None):
    """{teacher_id: название группы} — кто занят в этот день на этой паре.

    То же, что `teacher_conflict`, но сразу для всех преподавателей:
    запросов к базе не больше трёх, а не по два на каждого.
    """
    others = [c for c in changes if c.pk != skip_change_id]
    index = index_changes(others)
    kind = week_kind(day)
    busy = {}

    records = Day.objects.filter(
        active_q(day),
        weekday_id=day.isoweekday(),
        week__in=week_filter(kind),
        pair_number=number,
    ).select_related("group", "pair").order_by("group__group_name", "pk")

    slot_groups = set()

    for record in records:
        slot_groups.add((record.group_id, record.pair_id))
        change = find_change(
            index, day, record.group_id, record.pair_id, number
        )
        teacher_id = record.pair.teacher_id

        if change is not None:
            if change.change_type in (CANCEL, MOVE):
                continue

            if (
                change.change_type == REPLACE
                and change.new_teacher_id
                and change.new_teacher_id != teacher_id
            ):
                continue

        busy.setdefault(teacher_id, record.group.group_name)

    for change in others:
        # Поставлен на замену в этот слот
        if (
            change.change_type == REPLACE
            and change.new_teacher_id
            and change.calendar.date == day
            and (
                change.old_pair_number == number
                or (
                    change.old_pair_number is None
                    and (change.group_id, change.pair_id) in slot_groups
                )
            )
        ):
            busy.setdefault(change.new_teacher_id, change.group.group_name)

        # Сюда перенесена его пара
        if (
            _is_move_target(change, day)
            and change.new_pair_number == number
        ):
            busy.setdefault(
                change.pair.teacher_id, change.group.group_name
            )

    return busy


def free_teachers(original_id, day, number, changes, skip_change_id=None):
    """(свободные, занятые) среди тех, кто вправе заменить `original_id`.

    Свободные — список преподавателей; занятые — список пар
    (преподаватель, группа).
    """
    busy = busy_teachers(day, number, changes, skip_change_id)
    free, taken = [], []

    for teacher in candidates_for(original_id).order_by(
        "teacher_name", "teacher_id"
    ):
        if teacher.pk in busy:
            taken.append((teacher, busy[teacher.pk]))
        else:
            free.append(teacher)

    return free, taken
