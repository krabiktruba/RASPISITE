"""Экзаменационные события: правила, конфликты, чтение (раунд 72).

Что решено:
 - событие — экзамен, зачёт, защита курсового, пересдача, консультация или
   квалификационный экзамен; назначает только администратор;
 - в день события у группы обычных пар нет (расписание показывает синюю
   плашку, пары нигде не считаются);
 - ставить можно только внутри периода «сессия» группы, не в прошлом, не в
   воскресенье и не в праздник;
 - второго события в день у группы быть не может, кроме консультации: она
   может идти в один день с экзаменом;
 - одна аудитория не может быть занята двумя событиями в один день;
 - остальное (экзаменатор занят, в аудитории пара у другой группы) —
   предупреждения: сохранить можно.
"""

from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db.models import Q

from .models import (
    EXAM_CONSULT,
    Calendar,
    Day,
    ExamEvent,
    PairGroup,
)
from .moves import edit_date_error
from .periods import is_session
from .rooms import clean_room
from .versions import active_q
from .weeks import WEEK_EVERY, week_kind

# ---------------------------------------------------------------------------
# Чтение
# ---------------------------------------------------------------------------


def events_by_day(group_ids, first, last):
    """{(группа, дата): [события]} за отрезок; события дня — по порядку."""
    found = ExamEvent.objects.filter(
        group_id__in=list(group_ids), date__range=(first, last)
    ).select_related("pair", "examiner", "group").order_by("date", "event_id")
    result = defaultdict(list)

    for event in found:
        result[(event.group_id, event.date)].append(event)

    return dict(result)


def exam_days(group_ids, first, last):
    """{(группа, дата)}, в которые у группы нет обычных пар."""
    return set(
        ExamEvent.objects.filter(
            group_id__in=list(group_ids), date__range=(first, last)
        ).values_list("group_id", "date")
    )


def plate(event):
    """Плашка события для шаблона: заголовок, предмет, время, кабинет…"""
    examiner = event.examiner.teacher_name if event.examiner_id else ""

    return {
        "id": event.pk,
        "kind": event.kind,
        "title": event.kind_label,
        "subject": event.pair.pair_name,
        "time": event.time_text,
        "room": event.room,
        "examiner": examiner,
        "commission": event.commission,
        "note": event.note,
        "date": event.date,
    }


def plates(events):
    return [plate(event) for event in events]


# ---------------------------------------------------------------------------
# Проверка события
# ---------------------------------------------------------------------------

def _same_day_error(existing, kind):
    """Ошибка второго события за день или пустая строка."""
    if not existing:
        return ""

    if kind == EXAM_CONSULT or any(e.kind == EXAM_CONSULT for e in existing):
        return ""

    other = existing[0]

    return (
        f"В этот день у группы уже есть «{other.kind_label}» "
        f"({other.pair.pair_name}). Второе событие в день можно поставить "
        f"только если это консультация."
    )


def _lesson_warnings(day, teacher, room, group):
    """Предупреждения: у экзаменатора или в аудитории в этот день идут
    обычные пары других групп (по шаблону расписания)."""
    kind = week_kind(day)
    rows = Day.objects.filter(
        active_q(day),
        Q(week=WEEK_EVERY) | Q(week=kind),
        weekday_id=day.isoweekday(),
    ).exclude(group=group).select_related("group", "pair")
    warnings = []

    if teacher is not None:
        busy = sorted({
            row.group.group_name for row in rows
            if row.pair.teacher_id == teacher.pk
        })

        if busy:
            warnings.append(
                f"У экзаменатора {teacher.teacher_name} в этот день идут "
                f"обычные пары у групп: {', '.join(busy)}."
            )

    if room:
        busy = sorted({
            row.group.group_name for row in rows
            if row.room and row.room.casefold() == room.casefold()
        })

        if busy:
            warnings.append(
                f"В аудитории {room} в этот день идут обычные пары у групп: "
                f"{', '.join(busy)}."
            )

    return warnings


def check_event(group, day, kind, pair, room, examiner, today, exclude=None):
    """Проверка события: (ошибки, предупреждения).

    Ошибки запрещают сохранение, предупреждения только показываются.
    exclude — id события, которое сейчас правят (в базе его пока нет в расчёте).
    """
    errors = []
    warnings = []

    problem = edit_date_error(day, today)

    if problem:
        errors.append(problem)

    if day.isoweekday() == 7:
        errors.append("В воскресенье событий не бывает.")

    holiday = Calendar.objects.filter(date=day, is_holiday=True).first()

    if holiday is not None:
        name = f" ({holiday.holiday_name})" if holiday.holiday_name else ""
        errors.append(f"{day:%d.%m.%Y} — праздничный день{name}.")

    if not is_session(day, group):
        errors.append(
            "Событие можно поставить только в период «Сессия» этой группы. "
            "Создай такой период в Кузне (влияние «Экзаменационная сессия») "
            "и выбери в нём день."
        )

    if not PairGroup.objects.filter(group=group, pair=pair).exists():
        errors.append(f"Предмет «{pair.pair_name}» не привязан к этой группе.")

    try:
        room = clean_room(room)
    except ValidationError as error:
        errors.append(error.messages[0])
        room = ""

    others = ExamEvent.objects.filter(date=day).exclude(pk=exclude)
    same_group = list(
        others.filter(group=group).select_related("pair").order_by("event_id")
    )
    problem = _same_day_error(same_group, kind)

    if problem:
        errors.append(problem)

    if room:
        taken = others.filter(room__iexact=room).select_related("group").first()

        if taken is not None:
            errors.append(
                f"Аудитория {room} в этот день занята: {taken.kind_label}, "
                f"группа {taken.group.group_name}."
            )

    if examiner is not None:
        busy = others.filter(examiner=examiner).exclude(group=group).first()

        if busy is not None:
            warnings.append(
                f"Экзаменатор {examiner.teacher_name} в этот день уже занят: "
                f"{busy.kind_label}, группа {busy.group.group_name}."
            )

    warnings.extend(_lesson_warnings(day, examiner, room, group))

    return errors, warnings
