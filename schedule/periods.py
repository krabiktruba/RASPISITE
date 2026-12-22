"""Учебный год и периоды: что действует в какой день (раунд 51).

Эти функции пока только отвечают на вопросы; календарь, плашки в расписании
и режим экзаменов подключаются к ним в следующих раундах.
"""

from datetime import timedelta

from django.db.models import Q

from .models import (
    PERIOD_HIDES,
    PERIOD_NONE,
    PERIOD_SESSION,
    AcademicYear,
    Period,
)
from .palette import tones
from .tags import TAG_COLOR_DEFAULT

# Сколько периодов делят одну клетку календаря (остальные видны в подсказке)
MAX_BANDS = 3


def year_at(day):
    """Учебный год, в который попадает дата, или None."""
    return AcademicYear.objects.filter(
        start_date__lte=day, end_date__gte=day
    ).first()


def current_year(today):
    """Учебный год на сегодня; между годами — ближайший будущий, иначе
    последний прошедший, иначе None."""
    found = year_at(today)

    if found is not None:
        return found

    upcoming = AcademicYear.objects.filter(
        start_date__gt=today
    ).order_by("start_date").first()

    if upcoming is not None:
        return upcoming

    return AcademicYear.objects.order_by("-end_date").first()


def periods_between(start, end, group=None):
    """Периоды, которые пересекаются с отрезком [start, end].

    group=None — только общие (весь колледж), как на календаре без выбранной
    группы. С группой — общие и те, что назначены именно ей.
    """
    queryset = Period.objects.filter(start_date__lte=end, end_date__gte=start)

    if group is None:
        queryset = queryset.filter(for_all_groups=True)
    else:
        queryset = queryset.filter(
            Q(for_all_groups=True) | Q(groups=group)
        ).distinct()

    return list(queryset.order_by("start_date", "end_date", "period_id"))


def periods_on(day, group=None):
    """Периоды, действующие в этот день."""
    return periods_between(day, day, group)


def hides_lessons(day, group=None):
    """Первый период дня, который делает пары бледными, или None."""
    return next(
        (p for p in periods_on(day, group) if p.effect == PERIOD_HIDES), None
    )


def is_session(day, group=None):
    """Идёт ли у группы экзаменационная сессия."""
    return any(p.effect == PERIOD_SESSION for p in periods_on(day, group))


# ---------------------------------------------------------------------
# Календарь: окраска клеток, подсказки, легенда
# ---------------------------------------------------------------------

def periods_by_day(items, first, last):
    """{дата: [периоды]} в пределах [first, last]; порядок как в items."""
    days = {}

    for period in items:
        day = max(period.start_date, first)
        end = min(period.end_date, last)

        while day <= end:
            days.setdefault(day, []).append(period)
            day += timedelta(days=1)

    return days


def _tones_of(period):
    try:
        return tones(period.color)
    except ValueError:
        return tones(TAG_COLOR_DEFAULT)


def paint(day_periods):
    """Заливка клетки: {"bg": ..., "edge": ..., "style": ...} или None.

    Один период — вся клетка его светлым тоном; несколько делят клетку на
    горизонтальные полосы сверху вниз (не больше MAX_BANDS). «edge» —
    основной тон первого периода (полоска у клетки «сегодня»).
    """
    bands = [_tones_of(period) for period in day_periods[:MAX_BANDS]]

    if not bands:
        return None

    if len(bands) == 1:
        background = bands[0]["soft"]
    else:
        count = len(bands)
        stops = ", ".join(
            f"{band['soft']} {index * 100 // count}% "
            f"{(index + 1) * 100 // count}%"
            for index, band in enumerate(bands)
        )
        background = f"linear-gradient(to bottom, {stops})"

    edge = bands[0]["base"]

    return {
        "bg": background,
        "edge": edge,
        "style": f"--period-bg: {background}; --period-edge: {edge}",
    }


def period_tip(day_periods):
    """Подсказка при наведении: «Период: Практика» (описание — через тире)."""
    if not day_periods:
        return ""

    parts = [
        f"{period.name} — {period.description}"
        if period.description else period.name
        for period in day_periods
    ]
    title = "Период: " if len(parts) == 1 else "Периоды: "

    return title + "; ".join(parts)


def legend_items(items):
    """Легенда: по одной строке на разные (название, цвет), по порядку дат."""
    seen = set()
    result = []

    for period in items:
        key = (period.name, period.color)

        if key in seen:
            continue

        seen.add(key)
        colors = _tones_of(period)
        result.append({
            "name": period.name,
            "style": f"--swatch-bg: {colors['soft']}; "
                     f"--swatch-edge: {colors['base']}",
        })

    return result


# ---------------------------------------------------------------------
# Расписание: бледные пары и плашка периода (раунд 53)
# ---------------------------------------------------------------------

def periods_for_groups(groups, first, last):
    """{id группы: [периоды]} за отрезок; два запроса, сколько бы групп ни было.

    Период действует для группы, если он общий (весь колледж) или группа
    назначена ему в Кузне.
    """
    groups = list(groups)
    result = {group.pk: [] for group in groups}

    if not groups:
        return result

    found = (
        Period.objects.filter(start_date__lte=last, end_date__gte=first)
        .prefetch_related("groups")
        .order_by("start_date", "end_date", "period_id")
    )

    for period in found:
        if period.for_all_groups:
            targets = result.keys()
        else:
            targets = [
                group.pk for group in period.groups.all()
                if group.pk in result
            ]

        for pk in targets:
            result[pk].append(period)

    return result


def veil_of(day_periods):
    """Вуаль поверх пар дня: {"label", "style"} или None.

    Пары бледнеют, если в день действует хотя бы один период с влиянием
    «скрывает пары». Надпись — названия таких периодов; цвет — по первому.
    """
    hiding = [p for p in day_periods if p.effect == PERIOD_HIDES]

    if not hiding:
        return None

    colors = _tones_of(hiding[0])
    names = list(dict.fromkeys(period.name for period in hiding))

    return {
        "label": " · ".join(names),
        "style": f"--veil-bg: {colors['soft']}; --veil-ink: {colors['ink']}",
    }


def plates_of(day_periods):
    """Плашки периодов дня для страницы расписания (период только с цветом
    в календаре в расписании не показывается: он нужен лишь для окраски)."""
    plates = []

    for period in day_periods:
        if period.effect == PERIOD_NONE:
            continue

        colors = _tones_of(period)
        plates.append({
            "name": period.name,
            "dates": f"{period.start_date:%d.%m.%Y} — {period.end_date:%d.%m.%Y}",
            "description": period.description,
            "style": f"--plate-bg: {colors['soft']}; "
                     f"--plate-edge: {colors['base']}; "
                     f"--plate-ink: {colors['ink']}",
        })

    return plates
