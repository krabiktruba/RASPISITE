"""Календари: месяц и год."""

from calendar import monthrange
from datetime import date, timedelta
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone

from ..access import (
    own_group_id,
    own_teacher_id,
    user_role,
)
from ..dates import (
    MAX_YEAR,
    MIN_YEAR,
    MONTH_NAMES,
    WEEKDAY_NAMES,
    WEEKDAY_SHORT,
    month_weeks,
    shift_month,
    short_label,
)
from ..duty import duty_for_weekday, duty_table, duty_text
from ..exams import events_by_day
from ..models import (
    ROLE_STUDENT,
    ROLE_TEACHER,
    Calendar,
    Group,
    Weekday,
)
from ..periods import (
    legend_items,
    paint,
    period_tip,
    periods_between,
    periods_by_day,
)
from ..saturday import working_saturdays
from .common import (
    _int_param,
)


def _weekday_names():
    """Названия дней из таблицы Weekday (если в ней есть записи)."""
    return {
        weekday.weekday_id: weekday.weekday_name
        for weekday in Weekday.objects.filter(weekday_id__range=(1, 6))
    }


def _holidays(start, end):
    """Праздничные дни из таблицы Calendar: {дата: название}."""
    return {
        record.date: record.holiday_name or ""
        for record in Calendar.objects.filter(
            date__range=(start, end),
            is_holiday=True,
        )
    }


def _off_reason(day, holidays):
    """Причина, по которой в этот день нет занятий, или пустая строка."""
    if day.isoweekday() == 7:
        return "Воскресенье — выходной день."

    if day in holidays:
        name = holidays[day]
        return f"Праздничный день: {name}." if name else "Праздничный день."

    return ""


def _sync_calendar(first, last):
    """Приводит таблицу Calendar в соответствие с реальным календарём.

    Недостающие даты создаются, а неверный день недели исправляется.
    """
    existing = {
        record.date: record
        for record in Calendar.objects.filter(date__range=(first, last))
    }

    missing = []

    for offset in range((last - first).days + 1):
        current = first + timedelta(days=offset)

        if current not in existing:
            missing.append(
                Calendar(date=current, weekday=current.isoweekday())
            )

    if missing:
        Calendar.objects.bulk_create(missing, ignore_conflicts=True)

    wrong = [
        record
        for record in existing.values()
        if record.weekday != record.date.isoweekday()
    ]

    for record in wrong:
        record.weekday = record.date.isoweekday()

    if wrong:
        Calendar.objects.bulk_update(wrong, ["weekday"])


def _calendar_target(user):
    """Куда ведёт число в календаре: адрес страницы и постоянные параметры.

    Преподаватель видит своё расписание, студент — свою группу,
    администратор (и все без привязки) — расписание всех групп.
    """
    role = user_role(user)

    if role == ROLE_TEACHER:
        teacher_id = own_teacher_id(user)

        return (
            reverse("teachers"),
            {"teacher": teacher_id} if teacher_id else {},
        )

    if role == ROLE_STUDENT:
        group_id = own_group_id(user)

        if group_id:
            return reverse("group_schedule", args=[group_id]), {}

    return reverse("groups"), {}


def _period_cell(items, extra_tip=""):
    """Окраска и подсказка клетки по периодам дня.

    Подсказка: период, затем остальное (праздник, дежурные). Если периодов
    нет, period_tip пуст и остаётся прежняя подсказка клетки.
    """
    painting = paint(items)
    tip = period_tip(items)

    return {
        "period_style": painting["style"] if painting else "",
        "period_tip": (
            " · ".join(part for part in (tip, extra_tip) if part)
            if tip else ""
        ),
    }


def _extra_tip(day, holidays, duty):
    """Праздник или дежурные дня для общей подсказки клетки."""
    if day in holidays:
        return holidays[day] or "Праздничный день"

    if day.isoweekday() == 7 or not duty:
        return ""

    text = duty_text(duty)

    return f"Дежурные. {text}" if text else ""


def _chosen_group(request):
    """Группы для выбора и выбранная: (все группы, группа или None, запрос).

    Параметр group есть в адресе — выбор человека (пустой = «общий»).
    Параметра нет — у студента это его группа, у остальных общий календарь.
    Третье значение — строка «&group=…» для ссылок, чтобы выбор не терялся.
    Группы читаются одним запросом, выбранная ищется среди них.
    """
    groups = list(Group.objects.order_by("group_name"))
    by_id = {item.pk: item for item in groups}

    if "group" in request.GET:
        group = by_id.get(_int_param(request.GET.get("group")))

        return (
            groups, group,
            "&" + urlencode({"group": group.pk if group else ""}),
        )

    return groups, by_id.get(own_group_id(request.user)), ""


@login_required
def calendar_view(request):
    today = timezone.localdate()

    year = _int_param(request.GET.get("year"))
    month = _int_param(request.GET.get("month"))

    if (
        year is None
        or month is None
        or not 1 <= month <= 12
        or not MIN_YEAR <= year <= MAX_YEAR
    ):
        year, month = today.year, today.month

    weeks = month_weeks(year, month)
    first, last = weeks[0][0], weeks[-1][-1]

    _sync_calendar(first, last)
    holidays = _holidays(first, last)

    target_url, target_params = _calendar_target(request.user)
    groups, group, group_query = _chosen_group(request)

    if group_query and group is not None:
        target_url, target_params = (
            reverse("group_schedule", args=[group.pk]), {}
        )

    period_items = periods_between(first, last, group)
    by_day = periods_by_day(period_items, first, last)

    exams = events_by_day([group.pk], first, last) if group else {}

    duty_by_weekday = {
        number: duty_for_weekday(number) for number in range(1, 7)
    }
    duty_shifts, duty_rows = duty_table()
    working = working_saturdays(first, last, group) - set(holidays)

    calendar_weeks = [
        [
            {
                **_period_cell(
                    by_day.get(current, []),
                    _extra_tip(
                        current, holidays,
                        duty_by_weekday.get(current.isoweekday()),
                    ),
                ),
                "duty_title": (
                    ""
                    if current in holidays or current.isoweekday() == 7
                    else duty_text(duty_by_weekday[current.isoweekday()])
                ),
                "exam_tip": "; ".join(
                    f"{event.kind_label}: {event.pair.pair_name}"
                    for event in exams.get((group.pk, current), [])
                ) if group else "",
                "number": current.day,
                "iso": current.isoformat(),
                "url": (
                    f"{target_url}?"
                    + urlencode({
                        **target_params,
                        "date": current.isoformat(),
                    })
                ),
                "in_month": current.month == month,
                "is_today": current == today,
                "is_sunday": current.isoweekday() == 7,
                "is_holiday": current in holidays,
                "is_working": current in working,
                "holiday_name": holidays.get(current, ""),
            }
            for current in week
        ]
        for week in weeks
    ]

    month_holidays = [
        {
            "label": short_label(current),
            "name": holidays[current],
        }
        for current in sorted(holidays)
        if current.year == year and current.month == month
    ]

    prev_year, prev_month = shift_month(year, month, -1)
    next_year, next_month = shift_month(year, month, 1)

    context = {
        "year": year,
        "month": month,
        "month_name": MONTH_NAMES[month],
        "weekday_heads": [
            {
                "short": WEEKDAY_SHORT[number],
                "name": WEEKDAY_NAMES[number],
            }
            for number in range(1, 8)
        ],
        "calendar_weeks": calendar_weeks,
        "month_holidays": month_holidays,
        "has_exams": bool(exams),
        "period_legend": legend_items([
            p for p in period_items
            if p.end_date >= date(year, month, 1)
            and p.start_date <= date(year, month, monthrange(year, month)[1])
        ]),
        "groups": groups,
        "selected_group": group,
        "group_query": group_query,
        "hidden": [("year", year), ("month", month)],
        "duty_shifts": duty_shifts,
        "duty_rows": duty_rows,
        "prev": (
            {"year": prev_year, "month": prev_month}
            if prev_year >= MIN_YEAR else None
        ),
        "next": (
            {"year": next_year, "month": next_month}
            if next_year <= MAX_YEAR else None
        ),
        "is_current_month": (year, month) == (today.year, today.month),
    }

    return render(request, "calendar.html", context)


@login_required
def calendar_year(request):
    """Годовой календарь: 12 маленьких месяцев; число ведёт в расписание дня.

    Страница только читает данные: праздники берутся из таблицы Calendar,
    но сама таблица здесь не пополняется (это делает месячный календарь).
    """
    today = timezone.localdate()
    year = _int_param(request.GET.get("year"))

    if year is None or not MIN_YEAR <= year <= MAX_YEAR:
        year = today.year

    holidays = _holidays(date(year, 1, 1), date(year, 12, 31))
    target_url, target_params = _calendar_target(request.user)
    groups, group, group_query = _chosen_group(request)

    if group_query and group is not None:
        target_url, target_params = (
            reverse("group_schedule", args=[group.pk]), {}
        )

    period_items = periods_between(date(year, 1, 1), date(year, 12, 31), group)
    by_day = periods_by_day(period_items, date(year, 1, 1), date(year, 12, 31))
    working = working_saturdays(date(year, 1, 1), date(year, 12, 31), group)
    months = []

    for month in range(1, 13):
        weeks = []

        for week in month_weeks(year, month):
            cells = []

            for current in week:
                if current.month != month:
                    cells.append(None)
                    continue

                cells.append({
                    **_period_cell(
                        by_day.get(current, []),
                        holidays.get(current, "")
                        or ("Праздничный день" if current in holidays else ""),
                    ),
                    "number": current.day,
                    "url": (
                        f"{target_url}?"
                        + urlencode({
                            **target_params,
                            "date": current.isoformat(),
                        })
                    ),
                    "is_today": current == today,
                    "is_sunday": current.isoweekday() == 7,
                    "is_holiday": current in holidays,
                    "is_working": (
                        current in working and current not in holidays
                    ),
                    "holiday_name": holidays.get(current, ""),
                })

            weeks.append(cells)

        months.append({
            "number": month,
            "name": MONTH_NAMES[month],
            "weeks": weeks,
            "is_current": (year, month) == (today.year, today.month),
        })

    context = {
        "year": year,
        "months": months,
        "weekday_heads": [
            {
                "short": WEEKDAY_SHORT[number],
                "name": WEEKDAY_NAMES[number],
            }
            for number in range(1, 8)
        ],
        "period_legend": legend_items(period_items),
        "year_hidden": [("year", year)],
        "groups": groups,
        "selected_group": group,
        "group_query": group_query,
        "prev_year": year - 1 if year - 1 >= MIN_YEAR else None,
        "next_year": year + 1 if year + 1 <= MAX_YEAR else None,
        "is_current_year": year == today.year,
        "month_view_month": today.month if year == today.year else 1,
    }

    return render(request, "calendar_year.html", context)
