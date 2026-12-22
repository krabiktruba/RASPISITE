"""Нагрузка преподавателей (раунд 71).

Нагрузка — это часы: пара = два академических часа (diary.hours_calc).
Считается по настоящим занятиям, а не по шаблону:
 - отменённые занятия не считаются;
 - перенесённые считаются там, куда их перенесли;
 - замена: часы идут тому, кто заменил, а не тому, кого заменили;
 - занятия в дни, когда у группы идёт период «скрывает занятия» (практика
   и т. п.), не считаются;
 - общая лекция (один преподаватель в один слот у нескольких групп) — одна
   пара: нагрузка считает время преподавателя.

Правила (diary.models.LoadRule: часов в неделю, пар в день) только
предупреждают: поставить пару сверх предела можно.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta

from schedule.dates import WEEKDAY_NAMES, week_start
from schedule.models import PERIOD_HIDES, Group
from schedule.periods import periods_by_day, periods_for_groups
from schedule.weeks import WEEK_EVERY, WEEK_LOWER, WEEK_UPPER

from .hours_calc import HOURS_PER_PAIR
from .journal import _lessons_of
from .models import LoadRule

WEEK_DAYS = 7


@dataclass
class Stat:
    """Нагрузка одного преподавателя за отрезок."""

    name: str = ""
    pairs: int = 0
    taken: int = 0   # пар, которые он провёл вместо других
    lost: int = 0    # его пар, которые провёл кто-то другой
    per_day: dict = field(default_factory=lambda: defaultdict(int))
    groups: set = field(default_factory=set)

    @property
    def hours(self):
        return self.pairs * HOURS_PER_PAIR

    @property
    def taken_hours(self):
        return self.taken * HOURS_PER_PAIR

    @property
    def lost_hours(self):
        return self.lost * HOURS_PER_PAIR


# ---------------------------------------------------------------------------
# Занятия и подсчёт
# ---------------------------------------------------------------------------

def days_between(first, last):
    return [
        first + timedelta(days=n) for n in range((last - first).days + 1)
    ]


def load_lessons(first, last, shift_id=None):
    """Занятия всех групп за [first, last] без дней, закрытых периодом
    «скрывает занятия». shift_id — только группы этой смены."""
    groups = Group.objects.all()

    if shift_id is not None:
        groups = groups.filter(shift_id=shift_id)

    groups = list(groups)

    if not groups or last < first:
        return []

    lessons = _lessons_of(groups, days_between(first, last))

    hidden = {}
    periods = periods_for_groups(groups, first, last)

    for group in groups:
        hiding = [
            period for period in periods[group.pk]
            if period.effect == PERIOD_HIDES
        ]

        if hiding:
            hidden[group.pk] = set(periods_by_day(hiding, first, last))

    return [
        lesson for lesson in lessons
        if lesson["day"] not in hidden.get(lesson["group_id"], ())
    ]


def collect(lessons):
    """{преподаватель: Stat} по списку занятий."""
    stats = defaultdict(Stat)
    seen = set()

    for lesson in lessons:
        teacher_id = lesson["teacher_id"]
        stat = stats[teacher_id]
        stat.name = stat.name or lesson["teacher"]
        stat.groups.add(lesson["group_id"])

        # Общая лекция: один преподаватель в один слот у нескольких групп —
        # для него это одна пара
        slot = (teacher_id, lesson["day"], lesson["number"])

        if slot in seen:
            continue

        seen.add(slot)
        stat.pairs += 1
        stat.per_day[lesson["day"]] += 1

        owner_id = lesson["pair_teacher_id"]

        if owner_id != teacher_id:
            stat.taken += 1
            stats[owner_id].lost += 1

    return dict(stats)


def week_bounds(day):
    """Понедельник и суббота недели дня (воскресенье занятий не даёт)."""
    monday = week_start(day)

    return monday, monday + timedelta(days=5)


def week_stats(day, shift_id=None):
    """Нагрузка за неделю дня: {преподаватель: Stat}."""
    first, last = week_bounds(day)

    return collect(load_lessons(first, last, shift_id))


def semester_stats(semester, shift_id=None):
    """Нагрузка за весь семестр по плану: {преподаватель: Stat}."""
    return collect(
        load_lessons(semester.start_date, semester.end_date, shift_id)
    )


# ---------------------------------------------------------------------------
# Правила и предупреждения
# ---------------------------------------------------------------------------

def hours_word(count):
    return f"{count} ч"


def pairs_word(count):
    return f"{count} пар"


def rule_warnings(stat, rule):
    """Предупреждения по нагрузке одного преподавателя за неделю."""
    result = []

    if rule.max_week_hours and stat.hours > rule.max_week_hours:
        result.append(
            f"{hours_word(stat.hours)} в неделю при пределе "
            f"{hours_word(rule.max_week_hours)}"
        )

    if rule.max_day_pairs:
        for day, count in sorted(stat.per_day.items()):
            if count > rule.max_day_pairs:
                result.append(
                    f"{day:%d.%m} ({WEEKDAY_NAMES[day.isoweekday()].lower()}): "
                    f"{pairs_word(count)} при пределе {rule.max_day_pairs}"
                )

    return result


def change_warnings(dates, teacher_ids=None, rule=None):
    """Предупреждения после правки расписания на даты dates.

    Проверяются недели этих дат. teacher_ids — кого проверять (по
    умолчанию всех, у кого есть превышение). Возвращает список строк вида
    «Иванов И. И.: 40 ч в неделю при пределе 36 ч».
    """
    rule = rule or LoadRule.current()

    if rule.is_empty:
        return []

    result = []
    seen = set()

    for monday in sorted({week_start(day) for day in dates}):
        if monday in seen:
            continue

        seen.add(monday)

        for teacher_id, stat in sorted(
            week_stats(monday).items(), key=lambda item: item[1].name
        ):
            if teacher_ids is not None and teacher_id not in teacher_ids:
                continue

            for text in rule_warnings(stat, rule):
                result.append(f"{stat.name}: {text}")

    return result


def group_change_warnings(group, dates):
    """Предупреждения после правки у группы на даты: проверяются те, кто
    ведёт у неё занятия в эти дни (после правки), в рамках их недель."""
    rule = LoadRule.current()

    if rule.is_empty:
        return []

    days = sorted(set(dates))
    teacher_ids = {
        lesson["teacher_id"] for lesson in _lessons_of([group], days)
    }

    if not teacher_ids:
        return []

    return change_warnings(days, teacher_ids, rule)


def template_warnings(rule, names, entries):
    """Предупреждения по шаблону расписания.

    entries — (преподаватель, день недели, номер пары, неделя) по всем
    группам, names — {преподаватель: ФИО}. Один и тот же слот у разных
    групп (общая лекция) считается один раз. Недели «верх» и «низ» считаются
    отдельно, берётся худшая.
    """
    if rule.is_empty:
        return []

    slots = defaultdict(set)

    for teacher_id, weekday, number, week in entries:
        for kind in (WEEK_UPPER, WEEK_LOWER):
            if week in (WEEK_EVERY, kind):
                slots[(teacher_id, kind)].add((weekday, number))

    result = []

    for teacher_id in sorted({key[0] for key in slots}, key=lambda t: names[t]):
        name = names[teacher_id]
        kinds = [slots[(teacher_id, kind)] for kind in (WEEK_UPPER, WEEK_LOWER)]
        hours = max(len(items) for items in kinds) * HOURS_PER_PAIR

        if rule.max_week_hours and hours > rule.max_week_hours:
            result.append(
                f"{name}: по шаблону {hours_word(hours)} в неделю при "
                f"пределе {hours_word(rule.max_week_hours)}"
            )

        if not rule.max_day_pairs:
            continue

        for weekday in range(1, 7):
            count = max(
                sum(1 for day, _n in items if day == weekday)
                for items in kinds
            )

            if count > rule.max_day_pairs:
                result.append(
                    f"{name}: {WEEKDAY_NAMES[weekday]} — по шаблону "
                    f"{pairs_word(count)} при пределе {rule.max_day_pairs}"
                )

    return result


# ---------------------------------------------------------------------------
# Таблица страницы «Нагрузка»
# ---------------------------------------------------------------------------

def table_rows(teachers, week, semester, warnings):
    """Строки таблицы: по преподавателю — неделя, семестр, предупреждения.

    week и semester — словари {преподаватель: Stat} (semester может быть
    пустым), warnings — {преподаватель: [текст]}.
    """
    empty = Stat()
    rows = []

    for teacher in teachers:
        w = week.get(teacher.pk, empty)
        s = semester.get(teacher.pk, empty)

        rows.append({
            "teacher": teacher,
            "week": w,
            "semester": s,
            "warnings": warnings.get(teacher.pk, []),
            "idle": not (w.pairs or s.pairs or w.lost or s.lost),
        })

    return rows


def totals(rows):
    """Итоги по строкам: {неделя/семестр: пары, часы}."""
    return {
        "week_pairs": sum(row["week"].pairs for row in rows),
        "week_hours": sum(row["week"].hours for row in rows),
        "semester_pairs": sum(row["semester"].pairs for row in rows),
        "semester_hours": sum(row["semester"].hours for row in rows),
    }
