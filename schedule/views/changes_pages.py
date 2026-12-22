"""Правки на даты: отмена, замена, перенос."""

from urllib.parse import urlencode

from django.contrib import messages
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone

from ..access import (
    real_teachers,
)
from ..changes import (
    CANCEL,
    MOVE,
    REPLACE,
    day_cancelled,
    find_change,
    group_days_by_number,
    index_changes,
    load_changes,
    resolve_group_day,
    slot_is_free,
    teacher_conflict,
)
from ..dates import (
    parse_date,
    short_label,
)
from ..limits import (
    PAIR_NUMBERS,
    pair_range_text,
)
from ..models import (
    Calendar,
    Group,
    ScheduleChange,
)
from ..moves import (
    click_window_error,
    edit_date_error,
    far_warning,
    room_conflict,
    shift_marks,
)
from ..replacements import free_teachers, tag_error
from ..weeks import (
    week_kind,
)
from .calendar_pages import (
    _holidays,
    _off_reason,
    _sync_calendar,
)
from .common import (
    _int_param,
    staff_required,
)

CHANGE_KINDS = ("cancel", "replace", "move", "restore", "swap")


def _changes_page(group_id, day, **extra):
    """Расписание группы на неделю даты, в режиме правок.

    extra — параметры раскрытой формы (act, slot, number, new_...).
    """
    url = reverse("group_schedule", args=[group_id])
    query = {"date": day.isoformat(), "edit": 1}
    query.update({k: v for k, v in extra.items() if v not in (None, "")})

    return redirect(f"{url}?{urlencode(query)}")


def _calendar_row(day):
    """Запись таблицы Calendar для даты (создаётся при необходимости)."""
    _sync_calendar(day, day)

    return Calendar.objects.get(date=day)


def _clear_slot_changes(day, record, number, existing):
    """Снимает все правки слота (дата, группа, пара, номер пары).

    Если среди них был перенос, оценки возвращаются в исходный слот.
    """
    found = ScheduleChange.objects.filter(
        calendar__date=day,
        group_id=record.group_id,
        pair_id=record.pair_id,
        old_pair_number=number,
    ).select_related("new_calendar")
    doomed = {change.pk: change for change in found}

    if existing is not None:
        doomed.setdefault(existing.pk, existing)

    for change in doomed.values():
        if change.change_type == MOVE and change.new_calendar_id:
            shift_marks(
                record.group_id, record.pair_id,
                change.new_calendar.date, change.new_pair_number,
                day, number,
            )

    ScheduleChange.objects.filter(pk__in=doomed).delete()


REASON_MAX = 200


def _save_cancel(day, record, number, existing, reason=""):
    """Отмена одной пары. Причина — свободный текст, необязательно.

    Возвращает текст ошибки (пустая строка, если всё сохранено).
    """
    reason = " ".join((reason or "").split())

    if len(reason) > REASON_MAX:
        return f"Причина слишком длинная (не больше {REASON_MAX} символов)."

    with transaction.atomic():
        _clear_slot_changes(day, record, number, existing)

        ScheduleChange.objects.create(
            calendar=_calendar_row(day),
            group_id=record.group_id,
            pair=record.pair,
            old_pair_number=number,
            change_type=CANCEL,
            reason=reason,
        )

    return ""


def _whole_day_cancelled(group_id, day):
    """Отменены ли теперь все пары группы в этот день."""
    slots = resolve_group_day(
        group_id, day,
        group_days_by_number(group_id, day.isoweekday(), week_kind(day), day),
        load_changes(day, day),
    )

    return day_cancelled(slots.values())


def _save_replace(data, day, record, number, existing, changes):
    """Замена преподавателя и/или названия. Возвращает текст ошибки."""
    teacher = None
    raw_teacher = (data.get("new_teacher") or "").strip()

    if raw_teacher:
        teacher = real_teachers().filter(
            pk=_int_param(raw_teacher)
        ).first()

        if teacher is None:
            return "Выберите преподавателя из списка."

    name = " ".join((data.get("new_pair_name") or "").split())

    if len(name) > 150:
        return "Название слишком длинное (не больше 150 символов)."

    # Те же значения, что и в расписании, заменой не считаются
    if teacher is not None and teacher.pk == record.pair.teacher_id:
        teacher = None

    if name == record.pair.pair_name:
        name = ""

    if teacher is None and not name:
        return "Выберите другого преподавателя или введите новое название."

    if teacher is not None:
        wrong_tag = tag_error(record.pair.teacher, teacher)

        if wrong_tag:
            return wrong_tag

        busy = teacher_conflict(
            teacher.pk,
            day,
            number,
            changes,
            skip_change_id=existing.pk if existing else None,
        )

        if busy:
            return (
                f"{teacher.teacher_name} в это время ведёт группу {busy}."
            )

    with transaction.atomic():
        _clear_slot_changes(day, record, number, existing)

        ScheduleChange.objects.create(
            calendar=_calendar_row(day),
            group_id=record.group_id,
            pair=record.pair,
            old_pair_number=number,
            new_teacher=teacher,
            new_pair_name=name or None,
            change_type=REPLACE,
        )

    return ""


def _save_move(data, group, day, record, number, existing, changes,
               today=None, click=False):
    """Перенос пары на другую дату и номер. Возвращает текст ошибки.

    click=True — перенос кликом по пустой ячейке: действует жёсткое окно
    «от сегодня до сегодня + MOVE_WINDOW_DAYS». Из формы можно дальше, но
    не в прошлое.
    """
    today = today or timezone.localdate()
    new_day = parse_date(data.get("new_date"), None)
    new_number = _int_param(data.get("new_number"))

    if new_day is None:
        return "Укажите дату переноса."

    if new_number not in PAIR_NUMBERS:
        return f"Номер пары должен быть {pair_range_text()}."

    if (new_day, new_number) == (day, number):
        return "Выберите другой день или другую пару."

    reason = _off_reason(new_day, _holidays(new_day, new_day))

    if reason:
        return f"На эту дату перенести нельзя. {reason}"

    if new_day < today:
        return "Перенести на прошедшую дату нельзя."

    if click:
        window = click_window_error(new_day, today)

        if window:
            return window

    skip_id = existing.pk if existing else None
    new_changes = changes if new_day == day else load_changes(new_day, new_day)

    slots = resolve_group_day(
        group.pk,
        new_day,
        group_days_by_number(
            group.pk, new_day.isoweekday(), week_kind(new_day), new_day
        ),
        new_changes,
        skip_change_id=skip_id,
    )

    if not slot_is_free(slots[new_number]):
        return (
            f"Пара {new_number} на {short_label(new_day)} "
            f"у группы уже занята."
        )

    busy = teacher_conflict(
        record.pair.teacher_id,
        new_day,
        new_number,
        new_changes,
        skip_change_id=skip_id,
    )

    if busy:
        return (
            f"{record.pair.teacher.teacher_name} в это время "
            f"ведёт группу {busy}."
        )

    # Перенесённая пара идёт в кабинете своей группы
    busy_room = room_conflict(
        group.room, new_day, new_number, new_changes, group.pk,
        skip_change_id=skip_id,
    )

    if busy_room:
        return (
            f"Кабинет {group.room} в это время занят: "
            f"там группа {busy_room}."
        )

    with transaction.atomic():
        _clear_slot_changes(day, record, number, existing)

        ScheduleChange.objects.create(
            calendar=_calendar_row(day),
            group_id=record.group_id,
            pair=record.pair,
            old_pair_number=number,
            new_calendar=_calendar_row(new_day),
            new_pair_number=new_number,
            change_type=MOVE,
        )
        shift_marks(
            group.pk, record.pair_id, day, number, new_day, new_number
        )

    return ""


def _save_swap(data, group, day, record, number, existing, changes,
               today):
    """Обмен двух пар группы местами. Возвращает текст ошибки.

    Пара из исходного слота и пара из выбранного слота меняются местами:
    создаются две правки-переноса. Обе пары должны быть из основного
    расписания и без других правок; оценки уезжают вместе с парами.
    """
    new_day = parse_date(data.get("new_date"), None)
    new_number = _int_param(data.get("new_number"))

    if new_day is None or new_number not in PAIR_NUMBERS:
        return "Выберите пару, с которой нужно поменяться."

    if (new_day, new_number) == (day, number):
        return "Выберите другую пару."

    reason = _off_reason(new_day, _holidays(new_day, new_day))

    if reason:
        return f"На эту дату обменять нельзя. {reason}"

    window = click_window_error(new_day, today)

    if window:
        return window

    other = group_days_by_number(
        group.pk, new_day.isoweekday(), week_kind(new_day), new_day
    ).get(new_number)

    if other is None:
        return (
            "В этом слоте нет пары для обмена. Пустой слот: используйте "
            "обычный перенос."
        )

    if other.pair_id == record.pair_id:
        return "Это та же самая пара."

    new_changes = changes if new_day == day else load_changes(new_day, new_day)
    slots = resolve_group_day(
        group.pk, new_day,
        group_days_by_number(
            group.pk, new_day.isoweekday(), week_kind(new_day), new_day
        ),
        new_changes,
    )
    other_lesson = slots[new_number]

    if (
        existing is not None
        or other_lesson is None
        or other_lesson["status"]
        or not other_lesson["editable"]
    ):
        return (
            "Обмен возможен только для пар без других правок: сначала "
            "снимите правки с обеих пар (кнопка сброса)."
        )

    busy = teacher_conflict(
        record.pair.teacher_id, new_day, new_number, new_changes
    )

    if busy and busy != group.group_name:
        return (
            f"{record.pair.teacher.teacher_name} в это время "
            f"ведёт группу {busy}."
        )

    busy = teacher_conflict(other.pair.teacher_id, day, number, changes)

    if busy and busy != group.group_name:
        return f"{other.pair.teacher.teacher_name} в это время ведёт группу {busy}."

    for check_day, check_number, check_changes in (
        (new_day, new_number, new_changes), (day, number, changes),
    ):
        busy_room = room_conflict(
            group.room, check_day, check_number, check_changes, group.pk
        )

        if busy_room:
            return (
                f"Кабинет {group.room} в это время занят: "
                f"там группа {busy_room}."
            )

    with transaction.atomic():
        ScheduleChange.objects.create(
            calendar=_calendar_row(day),
            group_id=group.pk,
            pair=record.pair,
            old_pair_number=number,
            new_calendar=_calendar_row(new_day),
            new_pair_number=new_number,
            change_type=MOVE,
        )
        ScheduleChange.objects.create(
            calendar=_calendar_row(new_day),
            group_id=group.pk,
            pair=other.pair,
            old_pair_number=new_number,
            new_calendar=_calendar_row(day),
            new_pair_number=number,
            change_type=MOVE,
        )
        shift_marks(
            group.pk, record.pair_id, day, number, new_day, new_number
        )
        shift_marks(
            group.pk, other.pair_id, new_day, new_number, day, number
        )

    return ""


def _warn_load(request, group, day, kind):
    """После замены, переноса или обмена: предупреждения о нагрузке (пределы
    в Конструкторе → Правила). Только предупреждения, правка уже сохранена."""
    from diary.workload import group_change_warnings

    dates = {day}

    if kind in ("move", "swap"):
        dates.add(parse_date(request.POST.get("new_date"), day))

    for warning in group_change_warnings(group, dates):
        messages.warning(request, f"Нагрузка. {warning}")


@staff_required
def group_change(request, group_id):
    """Отмена, замена, перенос и сброс одной пары на одну дату (только админ).

    Принимает только отправку формы (POST) из режима правок на странице
    расписания. Форма переноса и замены раскрывается под парой на самой
    странице расписания, отдельной страницы нет. Ошибка показывается
    сообщением, а форма остаётся раскрытой с введёнными значениями.
    """
    group = get_object_or_404(
        Group.objects.select_related("shift", "group_course"),
        pk=group_id,
    )

    data = request.POST if request.method == "POST" else request.GET

    day = parse_date(data.get("date"), None)
    number = _int_param(data.get("number"))
    kind = data.get("kind")

    if day is None or number not in PAIR_NUMBERS or kind not in CHANGE_KINDS:
        raise Http404

    # Прежние адреса со страницей изменения ведут в режим правок
    if request.method != "POST":
        if kind in ("move", "replace"):
            return _changes_page(
                group.pk, day, act=kind, slot=day.isoformat(), number=number
            )

        return _changes_page(group.pk, day)

    today = timezone.localdate()
    past = edit_date_error(day, today)

    if past:
        messages.error(request, past)
        return _changes_page(group.pk, day)

    reason = _off_reason(day, _holidays(day, day))

    if reason:
        messages.error(request, f"В этот день пар нет. {reason}")
        return _changes_page(group.pk, day)

    record = group_days_by_number(
        group.pk, day.isoweekday(), week_kind(day), day
    ).get(number)

    if record is None:
        messages.error(
            request,
            "В этом слоте нет занятия, которое можно изменить. "
            "Перенесённую пару меняют в её исходный день.",
        )
        return _changes_page(group.pk, day)

    changes = load_changes(day, day)
    existing = find_change(
        index_changes(changes), day, group.pk, record.pair_id, number
    )

    if kind == "restore":
        _clear_slot_changes(day, record, number, existing)
        messages.success(
            request,
            f"Правка снята: пара {number} на {short_label(day)} "
            f"снова идёт по основному расписанию.",
        )
        return _changes_page(group.pk, day)

    if kind == "cancel":
        reason = request.POST.get("reason", "")
        error = _save_cancel(day, record, number, existing, reason)

        if error:
            messages.error(request, error)

            return _changes_page(
                group.pk, day, act="cancel", slot=day.isoformat(),
                number=number, reason=reason,
            )

        messages.success(
            request,
            f"Пара {number} ({record.pair.pair_name}) "
            f"отменена на {short_label(day)}.",
        )

        if _whole_day_cancelled(group.pk, day):
            messages.warning(
                request,
                f"Отменены все пары дня: {short_label(day)} теперь "
                f"отменённый день, оценки за него не ставятся.",
            )

        return _changes_page(group.pk, day)

    from_click = request.POST.get("click") == "1"

    if kind == "replace":
        error = _save_replace(
            request.POST, day, record, number, existing, changes
        )
        field_names = ("new_teacher", "new_pair_name")
    elif kind == "swap":
        error = _save_swap(
            request.POST, group, day, record, number, existing, changes,
            today,
        )
        field_names = ("new_date", "new_number")
    else:
        error = _save_move(
            request.POST, group, day, record, number, existing, changes,
            today=today, click=from_click,
        )
        field_names = ("new_date", "new_number")

    if error:
        messages.error(request, error)

        if from_click or kind == "swap":
            # Режим выбора остаётся включённым: можно сразу кликнуть иначе
            return _changes_page(
                group.pk, day, act="pick", slot=day.isoformat(),
                number=number,
            )

        return _changes_page(
            group.pk,
            day,
            act=kind,
            slot=day.isoformat(),
            number=number,
            **{name: request.POST.get(name, "") for name in field_names},
        )

    success = {
        "replace": "Замена сохранена.",
        "swap": "Пары поменялись местами.",
    }.get(kind, "Перенос сохранён.")
    messages.success(request, success)
    _warn_load(request, group, day, kind)

    if kind == "move" and not from_click:
        warning = far_warning(
            parse_date(request.POST.get("new_date"), day), today
        )

        if warning:
            messages.warning(request, warning)

    return _changes_page(group.pk, day)


@staff_required
def group_free_teachers(request, group_id):
    """Кто может заменить преподавателя на этой паре и кто из них свободен.

    GET ?date=ГГГГ-ММ-ДД&number=N. Отвечает JSON: {"tag": название тега
    или "", "free": [{"id", "name"}], "busy": [{"id", "name", "group"}]}.
    Список грузится по запросу из формы замены (кнопка «Кто свободен»).
    """
    group = get_object_or_404(Group, pk=group_id)
    day = parse_date(request.GET.get("date"), None)
    number = _int_param(request.GET.get("number"))

    if day is None or number not in PAIR_NUMBERS:
        return JsonResponse({"error": "Неверная дата или номер пары."},
                            status=400)

    record = group_days_by_number(
        group.pk, day.isoweekday(), week_kind(day), day
    ).get(number)

    if record is None:
        return JsonResponse({"error": "В этом слоте нет занятия."},
                            status=404)

    changes = load_changes(day, day)
    existing = find_change(
        index_changes(changes), day, group.pk, record.pair_id, number
    )
    original = record.pair.teacher
    free, busy = free_teachers(
        original.pk, day, number, changes,
        skip_change_id=existing.pk if existing else None,
    )
    tag = original.teacher_tag

    response = JsonResponse({
        "tag": tag.tag_name if tag else "",
        "free": [
            {"id": teacher.pk, "name": teacher.teacher_name}
            for teacher in free
        ],
        "busy": [
            {"id": teacher.pk, "name": teacher.teacher_name, "group": name}
            for teacher, name in busy
        ],
    })
    response["Cache-Control"] = "no-store"
    return response
