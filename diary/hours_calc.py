"""Учебный план в часах и калькулятор часов (раунд 70).

Для каждого предмета группы администратор вводит норму семестра: «всего»
часов и как они разложены по видам. Калькулятор сравнивает норму с
расписанием и подсказывает, сколько пар в неделю нужно поставить.

Договорённости (твои ответы):
 - одна пара = два академических часа, академический час = 45 минут;
 - ячейка «верх/низ» (пара через неделю) считается как полпары в неделю;
 - потоков и подгрупп нет: считаем по группе;
 - занятия считаются по настоящим датам: версии расписания, праздники,
   воскресенья, отмены и периоды, которые скрывают занятия, вычитаются;
 - «проведено» не нужно: считается весь семестр по плану;
 - результат показывается и точным числом, и округлённым вверх: «4,3 → ставить 5».
"""

import math
from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction

from schedule.limits import LAST_PAIR
from schedule.models import PERIOD_HIDES, Day, PairGroup
from schedule.periods import periods_by_day, periods_for_groups
from schedule.versions import current_start
from schedule.weeks import WEEK_EVERY

from .lessons import holiday_dates
from .models import SubjectHours
from .student_journal import held_lessons

HOURS_PER_PAIR = 2
MINUTES_PER_HOUR = 45
DAYS_IN_WEEK = 5
MAX_HOURS = 2000
MAX_PER_WEEK = Fraction(6 * LAST_PAIR)

# Виды часов (поле модели, подпись). «Всего» хранится отдельно.
KINDS = (
    ("theory", "Теория"),
    ("practice", "Практика"),
    ("lab", "Лабораторные"),
    ("consult", "Консультации"),
    ("course", "Курсовой"),
)
KIND_FIELDS = tuple(name for name, _label in KINDS)

STATUS_OK = "ok"
STATUS_LOW = "low"
STATUS_EXCESS = "excess"
STATUS_NONE = "none"

STATUS_TEXT = {
    STATUS_OK: "Хватает",
    STATUS_LOW: "Мало",
    STATUS_EXCESS: "Избыток",
    STATUS_NONE: "Нормы нет",
}


# ---------------------------------------------------------------------------
# Числа и подписи
# ---------------------------------------------------------------------------

def number_text(value, digits=1):
    """Число по-русски: 4,3; целое без дроби: 5."""
    if value is None:
        return "—"

    if isinstance(value, Fraction):
        exact = Decimal(value.numerator) / Decimal(value.denominator)
    else:
        exact = Decimal(str(value))

    rounded = exact.quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)

    text = format(rounded, "f")

    if "." in text:
        text = text.rstrip("0").rstrip(".")

    return text.replace(".", ",") or "0"


def parse_amount(text):
    """«4,5» → Fraction(9, 2). Пусто → None. Ошибка → ValueError."""
    text = (text or "").strip().replace(",", ".")

    if not text:
        return None

    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError("Нужно число, например 4 или 4,5.") from None

    if not value.is_finite() or value < 0 or value > MAX_PER_WEEK:
        raise ValueError(f"Число от 0 до {MAX_PER_WEEK}.")

    return Fraction(value)


def hours_text(count):
    """«4 ч» — часы с неразрывным пробелом."""
    return f"{count} ч"


# ---------------------------------------------------------------------------
# Предметы и хранимые часы
# ---------------------------------------------------------------------------

def group_subjects(group):
    """Предметы, привязанные к группе: [Pair] по названию."""
    links = PairGroup.objects.filter(group=group).select_related(
        "pair", "pair__teacher"
    )

    return sorted(
        (link.pair for link in links),
        key=lambda pair: (pair.pair_name.lower(), pair.pk),
    )


def load_hours(group, semester):
    """Введённые часы: {пара: SubjectHours}."""
    return {
        item.pair_id: item
        for item in SubjectHours.objects.filter(group=group, semester=semester)
    }


def _int_field(raw, label, limit=MAX_HOURS):
    raw = (raw or "").strip()

    if not raw:
        return 0, None

    if not (raw.isascii() and raw.isdigit()):
        return 0, f"{label}: нужно целое число часов."

    value = int(raw)

    if value > limit:
        return 0, f"{label}: не больше {limit}."

    return value, None


def field_name(pair_id, kind):
    return f"{kind}_{pair_id}"


def clean_hours_form(post, pairs):
    """Разбор формы часов: ({пара: значения}, {пара: [ошибки]}).

    Пустое поле — 0. Виды часов вместе не могут превышать «всего».
    """
    values = {}
    errors = {}

    for pair in pairs:
        row = {}
        problems = []

        for kind, label in (("total", "Всего"), *KINDS):
            number, problem = _int_field(
                post.get(field_name(pair.pk, kind)), label
            )
            row[kind] = number

            if problem:
                problems.append(problem)

        kinds_sum = sum(row[kind] for kind in KIND_FIELDS)

        if not problems and kinds_sum > row["total"]:
            problems.append(
                f"Виды часов в сумме ({kinds_sum}) больше, чем «всего» "
                f"({row['total']})."
            )

        values[pair.pk] = row

        if problems:
            errors[pair.pk] = problems

    return values, errors


def save_hours(group, semester, values):
    """Сохраняет проверенные значения. Строка из одних нулей удаляется.

    Возвращает число изменённых предметов.
    """
    existing = load_hours(group, semester)
    changed = 0

    for pair_id, row in values.items():
        item = existing.get(pair_id)
        empty = not any(row.values())

        if empty:
            if item is not None:
                item.delete()
                changed += 1

            continue

        if item is None:
            SubjectHours.objects.create(
                pair_id=pair_id, group=group, semester=semester, **row
            )
            changed += 1
        elif any(getattr(item, key) != value for key, value in row.items()):
            for key, value in row.items():
                setattr(item, key, value)

            item.save()
            changed += 1

    return changed


# ---------------------------------------------------------------------------
# Учебные дни и недели
# ---------------------------------------------------------------------------

def hidden_days(group, first, last):
    """Даты отрезка, которые закрыты периодом «скрывает занятия»."""
    items = periods_for_groups([group], first, last)[group.pk]
    hidden = [period for period in items if period.effect == PERIOD_HIDES]

    return set(periods_by_day(hidden, first, last))


def working_days(group, first, last):
    """Будни отрезка без праздников и периодов, скрывающих занятия."""
    if last < first:
        return []

    off = holiday_dates(first, last) | hidden_days(group, first, last)
    days = []
    day = first

    while day <= last:
        if day.isoweekday() <= DAYS_IN_WEEK and day not in off:
            days.append(day)

        day += timedelta(days=1)

    return days


def weeks_of(days):
    """Сколько «полных недель» в днях: пять учебных дней = неделя."""
    return Fraction(len(days), DAYS_IN_WEEK)


# ---------------------------------------------------------------------------
# Расписание: что оно даёт
# ---------------------------------------------------------------------------

def planned_pairs(group, semester):
    """Сколько пар по плану в семестре: {пара: число} (отмены и периоды
    уже вычтены)."""
    hidden = hidden_days(group, semester.start_date, semester.end_date)
    counts = defaultdict(int)

    for pair_id, lessons in held_lessons(group.pk, semester).items():
        counts[pair_id] = sum(
            1 for lesson in lessons if lesson["day"] not in hidden
        )

    return counts


def standing_per_week(group, today):
    """Пар в неделю по действующему шаблону: {пара: Fraction}.

    Ячейка на каждую неделю — одна пара, «верх» или «низ» — полпары.
    """
    start = current_start(group.pk, today)
    result = defaultdict(Fraction)

    for record in Day.objects.filter(group=group, valid_from=start):
        result[record.pair_id] += (
            Fraction(1) if record.week == WEEK_EVERY else Fraction(1, 2)
        )

    return result


# ---------------------------------------------------------------------------
# Расчёты по предмету
# ---------------------------------------------------------------------------

def norm_pairs(total):
    """Норма в парах (может быть дробной: 121 час = 60,5 пары)."""
    return Fraction(total, HOURS_PER_PAIR)


def needed_per_week(total, weeks):
    """Сколько пар в неделю нужно, чтобы набрать норму за weeks недель."""
    if not total or not weeks:
        return None

    return norm_pairs(total) / weeks


def status_of(total, plan_hours):
    """Хватает ли расписания: сравнение часов плана с нормой.

    Недобор меньше пары не считается: у нормы в нечётное число часов пары
    целые, и «лишний» час неизбежен.
    """
    if not total:
        return STATUS_NONE

    if plan_hours < total:
        return STATUS_LOW

    if plan_hours - total >= HOURS_PER_PAIR:
        return STATUS_EXCESS

    return STATUS_OK


def balance_text(total, plan_hours):
    """Разница расписания с нормой словами."""
    if not total:
        return ""

    diff = plan_hours - total

    if diff < 0:
        return f"не хватает {hours_text(-diff)}"

    if diff >= HOURS_PER_PAIR:
        return f"лишних {hours_text(diff)}"

    return "сходится"


def reach_date(days, per_week, total):
    """К какой дате наберётся норма при per_week парах в неделю.

    days — учебные дни по порядку; пары распределяются по ним поровну
    (per_week / 5 в день). Возвращает (дата или None, сколько пар не
    хватает до конца дней). Норма округляется вверх до целой пары.
    """
    if not total:
        return None, 0

    need = math.ceil(norm_pairs(total))

    if not per_week:
        return None, need

    done = Fraction(0)
    step = per_week / DAYS_IN_WEEK

    for day in days:
        done += step

        if done >= need:
            return day, 0

    return None, need - math.floor(done)


def need_text(value):
    """«4,3 → ставить 5»; целое число — просто «5»."""
    if value is None:
        return "—"

    rounded = math.ceil(value)

    if value == rounded:
        return number_text(value)

    return f"{number_text(value)} → ставить {rounded}"


def standing_text(value):
    return number_text(value) if value else "0"


def reach_text(day, lacking, per_week):
    if day is not None:
        return f"{day:%d.%m.%Y}"

    if not per_week:
        return "пар нет"

    return f"не набрать: не хватает {lacking} пар"


# ---------------------------------------------------------------------------
# Сборка страницы
# ---------------------------------------------------------------------------

def calculator(group, semester, today, until=None, weekly=None):
    """Строки калькулятора и итоги под выбранную группу и семестр.

    until — дата, к которой должна набраться норма (режим 1; по умолчанию
    конец семестра). weekly — {пара: Fraction} пар в неделю, которые ввёл
    человек (режим 2; по умолчанию то, что стоит в шаблоне).
    """
    weekly = weekly or {}
    last = until or semester.end_date
    last = min(max(last, semester.start_date), semester.end_date)

    pairs = group_subjects(group)
    stored = load_hours(group, semester)
    plan = planned_pairs(group, semester)
    standing = standing_per_week(group, today)

    days_until = working_days(group, semester.start_date, last)
    days_all = working_days(group, semester.start_date, semester.end_date)
    weeks_until = weeks_of(days_until)

    rows = []

    for pair in pairs:
        item = stored.get(pair.pk)
        total = item.total if item else 0
        plan_count = plan.get(pair.pk, 0)
        plan_hours = plan_count * HOURS_PER_PAIR
        need = needed_per_week(total, weeks_until)
        stands = standing.get(pair.pk, Fraction(0))
        per_week = weekly.get(pair.pk)
        used = stands if per_week is None else per_week
        day, lacking = reach_date(days_all, used, total)
        status = status_of(total, plan_hours)

        rows.append({
            "pair": pair,
            "item": item,
            "total": total,
            "kinds": [
                (name, label, getattr(item, name) if item else 0)
                for name, label in KINDS
            ],
            "unassigned": (
                total - sum(getattr(item, name) for name in KIND_FIELDS)
                if item else 0
            ),
            "norm_pairs": number_text(norm_pairs(total)) if total else "—",
            "plan_pairs": plan_count,
            "plan_hours": plan_hours,
            "balance": balance_text(total, plan_hours),
            "need": need,
            "need_text": need_text(need),
            "need_ceil": math.ceil(need) if need is not None else None,
            "standing": stands,
            "standing_text": standing_text(stands),
            "weekly_value": number_text(per_week) if per_week is not None else "",
            "reach_text": reach_text(day, lacking, used) if total else "—",
            "reach_ok": day is not None,
            "status": status,
            "status_text": STATUS_TEXT[status],
        })

    return {
        "rows": rows,
        "until": last,
        "weeks": weeks_until,
        "weeks_text": number_text(weeks_until),
        "days": len(days_until),
        "semester_days": len(days_all),
        "has_norms": any(row["total"] for row in rows),
    }
