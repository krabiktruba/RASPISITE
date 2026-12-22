"""Массовые правки, список правок и откат одной правки (раунд 58)."""

from datetime import timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from ..access import real_teachers
from ..changes import (
    CANCEL,
    CHANGE_TYPES,
    MOVE,
    REPLACE,
    STATUS_REPLACE,
    find_change,
    group_days_by_number,
    index_changes,
    load_changes,
    resolve_group_day,
    teacher_conflict,
)
from ..dates import parse_date, short_label
from ..limits import FIRST_PAIR, LAST_PAIR
from ..models import Day, Group, ScheduleChange
from ..moves import edit_date_error
from ..replacements import tag_error
from ..versions import in_force
from ..weeks import load_semesters, week_filter, week_kind
from .calendar_pages import _holidays, _off_reason
from .changes_pages import _calendar_row, _clear_slot_changes, _save_move
from .common import _int_param, _page_numbers, staff_required

# Самый длинный период массовой замены (дней): больше — это уже не болезнь
PERIOD_MAX_DAYS = 62

# Сколько пропущенных пар перечислять в предупреждении
SKIPPED_SHOWN = 8

CHANGES_PER_PAGE = 30

KIND_LABELS = {CANCEL: "Отмена", MOVE: "Перенос", REPLACE: "Замена"}


# ---------------------------------------------------------------------------
# Логика массовых правок
# ---------------------------------------------------------------------------

def move_day(group, src, dst, today):
    """Переносит все пары группы с даты src на dst с теми же номерами.

    Всё или ничего: если хоть одну пару перенести нельзя (занят слот,
    преподаватель или кабинет), не переносится ни одна. Отменённые пары и
    пары, пришедшие из другого дня, остаются на месте; пара с заменой
    не даёт перенести день (замену сначала сбрасывают).
    Возвращает (сколько пар перенесено, [тексты ошибок]).
    """
    problem = edit_date_error(src, today)

    if problem:
        return 0, [problem]

    if src == dst:
        return 0, ["Выберите другую дату: день нельзя перенести на себя."]

    if dst < today:
        return 0, ["Перенести на прошедшую дату нельзя."]

    for day in (src, dst):
        reason = _off_reason(day, _holidays(day, day))

        if reason:
            return 0, [f"{short_label(day)}: {reason}"]

    days = group_days_by_number(
        group.pk, src.isoweekday(), week_kind(src), src
    )
    slots = resolve_group_day(group.pk, src, days, load_changes(src, src))
    movable, errors = [], []

    for number, lesson in slots.items():
        if lesson is None:
            continue

        if lesson["status"] == "":
            movable.append(number)
        elif lesson["status"] == STATUS_REPLACE:
            errors.append(
                f"Пара {number} ({lesson['subject']}): на ней стоит замена. "
                f"Сначала сбросьте её."
            )

    if errors:
        return 0, errors

    if not movable:
        return 0, ["В этот день нет пар, которые можно перенести."]

    moved = 0

    with transaction.atomic():
        for number in movable:
            record = days[number]
            error = _save_move(
                {"new_date": dst.isoformat(), "new_number": number},
                group, src, record, number, None,
                load_changes(src, src), today=today,
            )

            if error:
                errors.append(
                    f"Пара {number} ({record.pair.pair_name}): {error}"
                )
            else:
                moved += 1

        if errors:
            transaction.set_rollback(True)
            moved = 0

    return moved, errors


def replace_period(old, new, first, last, today):
    """Заменяет преподавателя `old` на `new` во всех группах с first по last.

    Пары, где `new` занят или на слоте уже есть правка (отмена, перенос,
    замена), остаются без замены: они попадают в список пропущенных.
    Возвращает (создано замен, [пропущено], текст ошибки или "").
    """
    if old.pk == new.pk:
        return 0, [], "Выберите двух разных преподавателей."

    wrong_tag = tag_error(old, new)

    if wrong_tag:
        return 0, [], wrong_tag

    if last < first:
        return 0, [], "Конец периода раньше его начала."

    problem = edit_date_error(first, today)

    if problem:
        return 0, [], problem

    if (last - first).days + 1 > PERIOD_MAX_DAYS:
        return 0, [], (
            f"Период не длиннее {PERIOD_MAX_DAYS} дней."
        )

    holidays = _holidays(first, last)
    semesters = load_semesters()
    records = list(
        Day.objects.filter(
            pair__teacher=old, pair_number__range=(FIRST_PAIR, LAST_PAIR)
        ).select_related("group", "pair")
    )
    changes = load_changes(first, last)
    created, skipped = 0, []

    with transaction.atomic():
        day = first

        while day <= last:
            if not _off_reason(day, holidays):
                allowed = week_filter(week_kind(day, semesters))
                todays = sorted(
                    (
                        record for record in records
                        if record.weekday_id == day.isoweekday()
                        and record.week in allowed
                        and in_force(record, day)
                    ),
                    key=lambda r: (r.pair_number, r.group.group_name),
                )

                for record in todays:
                    number = record.pair_number
                    place = (
                        f"{short_label(day)}, пара {number}, "
                        f"группа {record.group.group_name}"
                    )
                    existing = find_change(
                        index_changes(changes), day, record.group_id,
                        record.pair_id, number,
                    )

                    if existing is not None:
                        skipped.append(
                            f"{place}: уже есть правка "
                            f"({KIND_LABELS[existing.change_type].lower()})"
                        )
                        continue

                    busy = teacher_conflict(new.pk, day, number, changes)

                    if busy:
                        skipped.append(
                            f"{place}: {new.teacher_name} в это время "
                            f"ведёт группу {busy}"
                        )
                        continue

                    changes.append(ScheduleChange.objects.create(
                        calendar=_calendar_row(day),
                        group_id=record.group_id,
                        pair=record.pair,
                        old_pair_number=number,
                        new_teacher=new,
                        change_type=REPLACE,
                    ))
                    created += 1

            day += timedelta(days=1)

    return created, skipped, ""


def skipped_text(skipped):
    """Короткий текст предупреждения о парах без замены."""
    shown = "; ".join(skipped[:SKIPPED_SHOWN])
    rest = len(skipped) - SKIPPED_SHOWN

    if rest > 0:
        shown += f"; и ещё {rest}"

    return f"Остались без замены ({len(skipped)}): {shown}."


# ---------------------------------------------------------------------------
# Страницы
# ---------------------------------------------------------------------------

@staff_required
def bulk_changes(request):
    """Массовые правки: перенос всего дня и замена преподавателя на период."""
    today = timezone.localdate()
    errors = {}

    # Ссылки из расписания подставляют группу и даты («Сделать рабочей»)
    values = {
        key: request.GET[key] for key in ("group", "src", "dst")
        if request.method != "POST" and key in request.GET
    }

    if request.method == "POST":
        values = request.POST.dict()
        kind = values.get("kind")

        if kind == "move_day":
            group = Group.objects.filter(
                pk=_int_param(values.get("group"))
            ).first()
            src = parse_date(values.get("src"), None)
            dst = parse_date(values.get("dst"), None)

            if group is None:
                errors["move_day"] = ["Выберите группу."]
            elif src is None or dst is None:
                errors["move_day"] = ["Укажите обе даты."]
            else:
                moved, problems = move_day(group, src, dst, today)

                if problems:
                    errors["move_day"] = problems
                else:
                    messages.success(
                        request,
                        f"Перенесено пар: {moved} "
                        f"({group.group_name}, {short_label(src)} → "
                        f"{short_label(dst)}).",
                    )
                    return redirect("bulk_changes")
        elif kind == "replace_period":
            teachers = real_teachers().select_related("teacher_tag")
            old = teachers.filter(
                pk=_int_param(values.get("old_teacher"))
            ).first()
            new = teachers.filter(
                pk=_int_param(values.get("new_teacher"))
            ).first()
            first = parse_date(values.get("first"), None)
            last = parse_date(values.get("last"), None)

            if old is None or new is None:
                errors["replace_period"] = [
                    "Выберите заменяемого и заменяющего преподавателей."
                ]
            elif first is None or last is None:
                errors["replace_period"] = ["Укажите обе даты периода."]
            else:
                created, skipped, problem = replace_period(
                    old, new, first, last, today
                )

                if problem:
                    errors["replace_period"] = [problem]
                else:
                    if created:
                        messages.success(
                            request,
                            f"Замен поставлено: {created} "
                            f"({old.teacher_name} → {new.teacher_name}, "
                            f"{short_label(first)} – {short_label(last)}).",
                        )
                    else:
                        messages.info(
                            request, "Ни одной замены не поставлено."
                        )

                    if skipped:
                        messages.warning(request, skipped_text(skipped))

                    return redirect("bulk_changes")
        else:
            raise Http404

    context = {
        "groups": Group.objects.order_by("group_name", "group_id"),
        "teachers": real_teachers().select_related("teacher_tag").order_by(
            "teacher_name", "teacher_id"
        ),
        "values": values,
        "errors": errors,
        "today_iso": today.isoformat(),
        "period_max": PERIOD_MAX_DAYS,
    }

    return render(request, "bulk_changes.html", context)


def _detail(change):
    """Что именно сделала правка, одной строкой."""
    if change.change_type == CANCEL:
        return change.reason

    if change.change_type == MOVE:
        if not change.new_calendar_id:
            return ""

        text = f"→ {short_label(change.new_calendar.date)}"

        if change.new_pair_number:
            text += f", пара {change.new_pair_number}"

        return text

    parts = []

    if change.new_teacher_id:
        parts.append(
            f"{change.pair.teacher.teacher_name} → "
            f"{change.new_teacher.teacher_name}"
        )

    if change.new_pair_name:
        parts.append(f"название: {change.new_pair_name}")

    return "; ".join(parts)


@staff_required
def changes_list(request):
    """Список правок расписания с откатом каждой (кроме прошедших дат)."""
    today = timezone.localdate()
    group_id = _int_param(request.GET.get("group"))
    kind = request.GET.get("kind", "")
    first = parse_date(request.GET.get("from"), today)
    last = parse_date(request.GET.get("to"), None)

    rows = ScheduleChange.objects.select_related(
        "calendar", "new_calendar", "group", "pair", "pair__teacher",
        "new_teacher",
    ).filter(
        change_type__in=CHANGE_TYPES, calendar__date__gte=first,
    )

    if group_id:
        rows = rows.filter(group_id=group_id)

    if kind in CHANGE_TYPES:
        rows = rows.filter(change_type=kind)
    else:
        kind = ""

    if last is not None:
        rows = rows.filter(calendar__date__lte=last)

    rows = rows.order_by(
        "calendar__date", "group__group_name", "old_pair_number", "pk"
    )
    paginator = Paginator(rows, CHANGES_PER_PAGE)
    page_obj = paginator.get_page(request.GET.get("page"))

    filters = {
        "group": group_id or "",
        "kind": kind,
        "from": first.isoformat(),
        "to": last.isoformat() if last else "",
    }
    query = urlencode({k: v for k, v in filters.items() if v != ""})
    items = [
        {
            "change": change,
            "date": change.calendar.date,
            "label": KIND_LABELS[change.change_type],
            "detail": _detail(change),
        }
        for change in page_obj.object_list
    ]

    return render(request, "changes_list.html", {
        "items": items,
        "page_obj": page_obj,
        "page_numbers": _page_numbers(paginator, page_obj),
        "found_count": paginator.count,
        "groups": Group.objects.order_by("group_name", "group_id"),
        "kinds": [(key, KIND_LABELS[key]) for key in CHANGE_TYPES],
        "filters": filters,
        "filter_query": query,
        "next_url": request.get_full_path(),
        "today": today,
    })


@staff_required
def change_rollback(request, change_id):
    """Откат одной правки: пара снова идёт по основному расписанию.

    У переноса оценки возвращаются в исходный слот. Прошедшие даты
    изменить нельзя.
    """
    change = get_object_or_404(
        ScheduleChange.objects.select_related("calendar", "pair", "group"),
        pk=change_id,
    )

    if request.method != "POST":
        raise Http404

    target = request.POST.get("next", "")
    base = reverse("changes_list")

    if not target.startswith(base) or target.startswith("//"):
        target = base

    day = change.calendar.date
    problem = edit_date_error(day, timezone.localdate())

    if problem:
        messages.error(request, problem)
        return redirect(target)

    label = (
        f"{KIND_LABELS.get(change.change_type, 'Правка').lower()}: "
        f"«{change.pair.pair_name}», {change.group.group_name}, "
        f"{short_label(day)}"
    )

    with transaction.atomic():
        # У ScheduleChange те же group_id и pair_id, что нужны слоту
        _clear_slot_changes(day, change, change.old_pair_number, change)

    messages.success(request, f"Правка снята ({label}).")

    return redirect(target)
