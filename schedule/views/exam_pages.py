"""Режим экзаменов в редакторе расписания группы (раунд 72).

Администратор выбирает день в мини-календаре и заполняет форму события:
вид, предмет, время (свободный текст), аудитория, экзаменатор, комиссия,
примечание. Ставить можно только внутри периода «Сессия» группы. Конфликты:
ошибки запрещают сохранение, предупреждения только показываются.
"""

from datetime import date

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from ..dates import (
    MONTH_NAMES,
    WEEKDAY_SHORT,
    month_weeks,
    parse_date,
    shift_month,
)
from ..exams import check_event, events_by_day, plates
from ..models import (
    EXAM_COMMISSION_MAX,
    EXAM_KIND_CHOICES,
    EXAM_NOTE_MAX,
    EXAM_TIME_MAX,
    NOTE_EXAM,
    PERIOD_SESSION,
    Calendar,
    ExamEvent,
    Group,
    Teacher,
)
from ..notifications import notify, students_of, users_of_teachers
from ..periods import periods_for_groups
from ..rooms import clean_room
from .common import _int_param, staff_required

KIND_VALUES = {value for value, _label in EXAM_KIND_CHOICES}


def _month_of(value, fallback):
    """(год, месяц) из «ГГГГ-ММ»; при ошибке — месяц fallback."""
    text = (value or "").strip()

    if len(text) == 7 and text[4] == "-":
        year, month = text[:4], text[5:]

        if year.isdigit() and month.isdigit() and 1 <= int(month) <= 12:
            if 2000 <= int(year) <= 2100:
                return int(year), int(month)

    return fallback.year, fallback.month


def _exam_url(group, **params):
    query = "&".join(
        f"{key}={value}" for key, value in params.items() if value not in (None, "")
    )
    base = reverse("group_exams", kwargs={"group_id": group.pk})

    return f"{base}?{query}" if query else base


def _calendar(group, year, month, selected, today):
    """Мини-календарь месяца: дни с признаками для окраски и ссылкой."""
    weeks = month_weeks(year, month)
    first, last = weeks[0][0], weeks[-1][-1]

    session_days = set()

    for period in periods_for_groups([group], first, last)[group.pk]:
        if period.effect != PERIOD_SESSION:
            continue

        day = max(period.start_date, first)

        while day <= min(period.end_date, last):
            session_days.add(day)
            day = date.fromordinal(day.toordinal() + 1)

    holidays = set(
        Calendar.objects.filter(
            date__range=(first, last), is_holiday=True
        ).values_list("date", flat=True)
    )
    events = events_by_day([group.pk], first, last)
    rows = []

    for week in weeks:
        cells = []

        for day in week:
            events_here = events.get((group.pk, day), [])
            can_pick = (
                day in session_days
                and day not in holidays
                and day.isoweekday() != 7
                and day >= today
            )
            cells.append({
                "date": day,
                "number": day.day,
                "iso": day.isoformat(),
                "other_month": day.month != month,
                "session": day in session_days,
                "holiday": day in holidays,
                "sunday": day.isoweekday() == 7,
                "today": day == today,
                "selected": day == selected,
                "count": len(events_here),
                "pickable": can_pick or bool(events_here),
                "url": _exam_url(
                    group, month=f"{year:04d}-{month:02d}", date=day.isoformat()
                ),
            })

        rows.append(cells)

    return rows


def _form_values(source, event=None):
    """Значения полей формы: из POST, из события или пустые."""
    if source is not None:
        return {
            "kind": source.get("kind", ""),
            "pair": source.get("pair", ""),
            "time_text": source.get("time_text", ""),
            "room": source.get("room", ""),
            "examiner": source.get("examiner", ""),
            "commission": source.get("commission", ""),
            "note": source.get("note", ""),
        }

    if event is not None:
        return {
            "kind": event.kind,
            "pair": str(event.pair_id),
            "time_text": event.time_text,
            "room": event.room,
            "examiner": str(event.examiner_id or ""),
            "commission": event.commission,
            "note": event.note,
        }

    return {
        "kind": "exam", "pair": "", "time_text": "", "room": "",
        "examiner": "", "commission": "", "note": "",
    }


def _clean_text(post, name, limit, label, errors):
    text = " ".join((post.get(name) or "").split())

    if len(text) > limit:
        errors.append(f"{label}: не длиннее {limit} знаков.")

    return text[:limit]


def _notify(group, event, title, day):
    """Уведомление студентам группы, экзаменатору и преподавателю предмета."""
    parts = [event.pair.pair_name]

    if event.time_text:
        parts.append(event.time_text)

    if event.room:
        parts.append(f"ауд. {event.room}")

    users = list(students_of(group)) + list(
        users_of_teachers(event.examiner, event.pair.teacher)
    )
    url = reverse("group_schedule", kwargs={"group_id": group.pk})

    return notify(
        users, NOTE_EXAM, title, f"{day:%d.%m.%Y}, " + ", ".join(parts),
        url=f"{url}?date={day.isoformat()}", on_date=day,
    )


def _save_event(request, group, pairs, today):
    """Создание или правка события из POST. Возвращает (событие|None,
    ошибки, предупреждения)."""
    post = request.POST
    errors = []
    warnings = []

    event = None
    event_id = _int_param(post.get("event_id"))

    if event_id:
        event = get_object_or_404(ExamEvent, pk=event_id, group=group)

    day = parse_date((post.get("date") or "").strip(), None)
    kind = post.get("kind")
    pair = pairs.get(_int_param(post.get("pair")))
    examiner_id = _int_param(post.get("examiner"))
    examiner = None

    if day is None:
        errors.append("Выбери день в календаре.")

    if kind not in KIND_VALUES:
        errors.append("Выбери вид события.")

    if pair is None:
        errors.append("Выбери предмет группы.")

    if examiner_id:
        examiner = Teacher.objects.filter(pk=examiner_id).first()

        if examiner is None:
            errors.append("Выбран неизвестный экзаменатор.")
    elif pair is not None:
        examiner = pair.teacher

    time_text = _clean_text(post, "time_text", EXAM_TIME_MAX, "Время", errors)
    commission = _clean_text(
        post, "commission", EXAM_COMMISSION_MAX, "Комиссия", errors
    )
    note = _clean_text(post, "note", EXAM_NOTE_MAX, "Примечание", errors)
    room = post.get("room", "")

    if errors:
        return None, errors, warnings

    found, found_warnings = check_event(
        group, day, kind, pair, room, examiner, today,
        exclude=event.pk if event else None,
    )

    if found:
        return None, found, found_warnings

    values = {
        "kind": kind, "date": day, "pair": pair, "examiner": examiner,
        "time_text": time_text, "room": clean_room(room),
        "commission": commission, "note": note,
    }

    with transaction.atomic():
        if event is None:
            event = ExamEvent.objects.create(group=group, **values)
        else:
            for name, value in values.items():
                setattr(event, name, value)

            event.save()

    return event, [], found_warnings


@staff_required
def group_exams(request, group_id):
    """Режим экзаменов: календарь месяца, форма и список событий группы."""
    group = get_object_or_404(
        Group.objects.select_related("shift", "group_course"), pk=group_id
    )
    today = timezone.localdate()
    pairs = {
        link.pair_id: link.pair
        for link in group.pairgroup_set.select_related("pair", "pair__teacher")
    }
    errors = []
    posted = None

    if request.method == "POST":
        action = request.POST.get("action", "save")

        if action == "delete":
            event = get_object_or_404(
                ExamEvent.objects.select_related("pair", "examiner"),
                pk=_int_param(request.POST.get("event_id")) or 0,
                group=group,
            )
            day = event.date
            _notify(group, event, f"Отменено: {event.kind_label}", day)
            event.delete()
            messages.success(request, "Событие удалено.")

            return redirect(_exam_url(
                group, month=f"{day:%Y-%m}", date=day.isoformat()
            ))

        event, errors, warnings = _save_event(request, group, pairs, today)

        if event is not None:
            messages.success(request, "Событие сохранено.")

            for text in warnings:
                messages.warning(request, f"Предупреждение. {text}")

            event = ExamEvent.objects.select_related(
                "pair", "pair__teacher", "examiner"
            ).get(pk=event.pk)
            title = (
                f"Новое: {event.kind_label}"
                if not request.POST.get("event_id")
                else f"Изменено: {event.kind_label}"
            )
            _notify(group, event, title, event.date)

            return redirect(_exam_url(
                group, month=f"{event.date:%Y-%m}", date=event.date.isoformat()
            ))

        posted = request.POST

        for text in warnings:
            messages.warning(request, f"Предупреждение. {text}")

    source = posted or request.GET
    selected = parse_date(source.get("date"), None)
    year, month = _month_of(
        source.get("month"), selected or today
    )
    edit_id = _int_param(request.GET.get("edit"))
    editing = None

    if edit_id and posted is None:
        editing = ExamEvent.objects.filter(pk=edit_id, group=group).first()

        if editing is not None:
            selected = editing.date
            year, month = editing.date.year, editing.date.month
    elif posted is not None and posted.get("event_id"):
        editing = ExamEvent.objects.filter(
            pk=_int_param(posted.get("event_id")) or 0, group=group
        ).first()

    rows = _calendar(group, year, month, selected, today)
    day_events = events_by_day(
        [group.pk], rows[0][0]["date"], rows[-1][-1]["date"]
    )
    month_events = [
        event for (_gid, day), items in sorted(day_events.items())
        for event in items if day.month == month
    ]
    prev_year, prev_month = shift_month(year, month, -1)
    next_year, next_month = shift_month(year, month, 1)

    context = {
        "group": group,
        "mode": "exams",
        "month_label": f"{MONTH_NAMES[month]} {year}",
        "weekday_labels": [WEEKDAY_SHORT[number] for number in range(1, 8)],
        "calendar_rows": rows,
        "prev_url": _exam_url(group, month=f"{prev_year:04d}-{prev_month:02d}"),
        "next_url": _exam_url(group, month=f"{next_year:04d}-{next_month:02d}"),
        "selected": selected,
        "selected_events": plates(day_events.get((group.pk, selected), []))
        if selected else [],
        "events": [
            {
                "event": event,
                "plate_list": plates([event]),
                "edit_url": _exam_url(
                    group, month=f"{event.date:%Y-%m}", edit=event.pk
                ),
            }
            for event in month_events
        ],
        "editing": editing,
        "form": _form_values(posted, editing),
        "errors": errors,
        "kind_choices": EXAM_KIND_CHOICES,
        "pair_choices": sorted(pairs.values(), key=lambda p: p.pair_name),
        "teacher_choices": Teacher.objects.order_by("teacher_name"),
        "month_value": f"{year:04d}-{month:02d}",
        "has_session": any(
            cell["session"] for row in rows for cell in row
        ),
        "edit_url": reverse("group_edit", kwargs={"group_id": group.pk}),
        "time_max": EXAM_TIME_MAX,
        "commission_max": EXAM_COMMISSION_MAX,
        "note_max": EXAM_NOTE_MAX,
    }

    return render(request, "group_exams.html", context)
