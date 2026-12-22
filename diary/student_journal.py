"""Журнал студента (раунд 67): карточки предметов и страница одного предмета.

Журнал показывает студенту его оценки по предметам текущего семестра. Занятия
берутся теми же функциями, что и у журнала группы (учтены отмены, замены,
переносы, праздники и воскресенья), оценки считаются по тем же правилам
взвешенного среднего (diary.grading), поэтому цифры совпадают с дневником и
журналом преподавателя.

Кому можно: самому студенту, администратору и куратору группы — по всем
предметам; преподавателю, который ведёт что-то в группе студента, — только по
его предметам.
"""

from collections import defaultdict
from datetime import timedelta
from types import SimpleNamespace

from schedule.access import (
    can_view_student,
    own_group_id,
    own_teacher_id,
)
from schedule.dates import MONTH_NAMES, WEEKDAY_SHORT
from schedule.models import GRADING_CREDIT, Semester

from .grade_types import RESULT_CODES, tone_style
from .grading import CREDIT_WORDS, Scale, credit_state, final_grade, round_half_up
from .journal import _lessons_of
from .lessons import teaches_in_group
from .models import (
    CREDIT_KINDS,
    MARK_ABSENT,
    MARK_ILL,
    MARK_SCORE,
    Mark,
)
from .student_marks import MARK_TITLES

SCOPE_ALL = "all"
SCOPE_OWN = "own"

ALL_MONTHS = "all"


# ---------------------------------------------------------------------------
# Доступ и семестр
# ---------------------------------------------------------------------------

def view_scope(viewer, student):
    """Что viewer видит в журнале студента: SCOPE_ALL, SCOPE_OWN или None.

    SCOPE_ALL — сам студент, администратор, куратор его группы;
    SCOPE_OWN — преподаватель, ведущий что-то в группе студента: только его
    предметы; None — доступа нет.
    """
    if can_view_student(viewer, student):
        return SCOPE_ALL

    teacher_id = own_teacher_id(viewer)
    group_id = own_group_id(student)

    if teacher_id and group_id and teaches_in_group(teacher_id, group_id):
        return SCOPE_OWN

    return None


def current_semester(today, semesters=None):
    """Семестр, в который попадает today; иначе ближайший прошедший или
    будущий; None, если семестров нет вовсе."""
    if semesters is None:
        semesters = list(Semester.objects.all())

    for item in semesters:
        if item.start_date <= today <= item.end_date:
            return item

    past = [item for item in semesters if item.end_date < today]

    if past:
        return max(past, key=lambda item: item.end_date)

    return min(semesters, key=lambda item: item.start_date, default=None)


def semester_days(semester):
    """Все даты семестра подряд."""
    count = (semester.end_date - semester.start_date).days + 1

    return [semester.start_date + timedelta(days=n) for n in range(count)]


def semester_label(semester):
    return (
        f"{semester.semester_number} семестр: "
        f"{semester.start_date:%d.%m.%Y} — {semester.end_date:%d.%m.%Y}"
    )


# ---------------------------------------------------------------------------
# Занятия и оценки
# ---------------------------------------------------------------------------

def held_lessons(group_id, semester, scope=SCOPE_ALL, teacher_id=None):
    """Проведённые и будущие занятия группы за семестр: {пара: [занятия]}.

    Занятия каждой пары по порядку (дата, номер пары). При SCOPE_OWN —
    только занятия преподавателя teacher_id (свои пары и замены).
    """
    group = SimpleNamespace(pk=group_id)
    result = defaultdict(list)

    for lesson in _lessons_of([group], semester_days(semester)):
        if scope == SCOPE_OWN and teacher_id not in (
            lesson["teacher_id"], lesson["pair_teacher_id"]
        ):
            continue

        result[lesson["pair_id"]].append(lesson)

    for lessons in result.values():
        lessons.sort(key=lambda lesson: (lesson["day"], lesson["number"]))

    return result


def student_marks(student, pair_ids, first, last):
    """Записи студента: {(пара, дата, номер пары): Mark}."""
    marks = Mark.objects.select_related("grade_type").filter(
        student=student,
        pair_id__in=pair_ids,
        lesson_date__range=(first, last),
    )

    return {
        (mark.pair_id, mark.lesson_date, mark.pair_number): mark
        for mark in marks
    }


def pair_result(pair, lessons, marks, scale, today):
    """Итоги студента по одному предмету.

    Считаются только оценки за проведённые занятия (как в дневнике).
    Возвращает словарь: average, final, missing, scores, absent, ill, credit
    (MARK_PASS / MARK_FAIL / None), credit_word, held (занятий всего в
    семестре) и passed (из них уже прошло).
    """
    buckets = {}
    scores = absent = ill = 0
    credits = []

    for lesson in lessons:
        mark = marks.get((pair.pk, lesson["day"], lesson["number"]))

        if mark is None:
            continue

        if mark.kind == MARK_SCORE:
            scores += 1
            scale.add(buckets, mark.grade_type_id, mark.score)
        elif mark.kind == MARK_ABSENT:
            absent += 1
        elif mark.kind == MARK_ILL:
            ill += 1
        elif mark.kind in CREDIT_KINDS:
            credits.append((mark.kind, lesson["day"], lesson["number"]))

    # Результаты экзаменационных событий: дат занятий у них нет, но в итог
    # предмета они входят (раунд 73)
    keys = {(pair.pk, lesson["day"], lesson["number"]) for lesson in lessons}

    for key, mark in marks.items():
        if (
            key[0] != pair.pk or key in keys or mark.grade_type is None
            or mark.grade_type.code not in RESULT_CODES
        ):
            continue

        if mark.kind == MARK_SCORE:
            scores += 1
            scale.add(buckets, mark.grade_type_id, mark.score)
        elif mark.kind in CREDIT_KINDS:
            credits.append((mark.kind, key[1], key[2]))

    value = scale.average(buckets)
    credit = credit_state(credits)

    return {
        "average": round_half_up(value, 1),
        "final": final_grade(value),
        "missing": scale.missing(buckets) if scores else [],
        "scores": scores,
        "absent": absent,
        "ill": ill,
        "credit": credit,
        "credit_word": CREDIT_WORDS.get(credit, ""),
        "held": len(lessons),
        "passed": sum(1 for lesson in lessons if lesson["day"] <= today),
    }


def _pair_of(lessons):
    return lessons[0]["pair"]


def _teachers(lessons):
    """Преподаватели предмета: ведущий первым, затем замены: [(id, ФИО)]."""
    pair = _pair_of(lessons)
    seen = {pair.teacher_id: pair.teacher.teacher_name}

    for lesson in lessons:
        if lesson["teacher_id"] not in seen:
            seen[lesson["teacher_id"]] = lesson["teacher"]

    return list(seen.items())


def subject_cards(student, group_id, semester, today, *, scope=SCOPE_ALL,
                  teacher_id=None):
    """Карточки предметов семестра по алфавиту.

    Карточка: pair_id, name, description, teacher_id, teacher (ведущий),
    substitutes (замены: [(id, имя)]), credit (зачётный предмет), result.
    """
    by_pair = held_lessons(group_id, semester, scope, teacher_id)

    if not by_pair:
        return []

    marks = student_marks(
        student, list(by_pair), semester.start_date, semester.end_date
    )
    scale = Scale()
    cards = []

    for pair_id, lessons in by_pair.items():
        pair = _pair_of(lessons)
        teachers = _teachers(lessons)
        cards.append({
            "pair_id": pair_id,
            "name": pair.pair_name,
            "description": pair.description,
            "teacher_id": pair.teacher_id,
            "teacher": pair.teacher.teacher_name,
            "substitutes": teachers[1:],
            "credit": pair.grading == GRADING_CREDIT,
            "result": pair_result(pair, lessons, marks, scale, today),
        })

    cards.sort(key=lambda card: (card["name"].casefold(), card["pair_id"]))

    return cards


# ---------------------------------------------------------------------------
# Страница предмета: колонки по датам
# ---------------------------------------------------------------------------

def month_key(day):
    return f"{day.year:04d}-{day.month:02d}"


def month_label(key):
    year, month = key.split("-")

    return f"{MONTH_NAMES[int(month)]} {year}"


def month_choices(lessons, today, requested):
    """Месяцы с занятиями и выбранный месяц.

    Возвращает (выбранный ключ «ГГГГ-ММ» или ALL_MONTHS, [{key, label,
    count}], предыдущий ключ или None, следующий ключ или None). Без явного
    выбора открывается месяц, где сегодня; если сегодня вне семестра, —
    последний месяц с прошедшими занятиями, иначе первый.
    """
    counts = {}

    for lesson in lessons:
        key = month_key(lesson["day"])
        counts[key] = counts.get(key, 0) + 1

    keys = sorted(counts)
    months = [
        {"key": key, "label": month_label(key), "count": counts[key]}
        for key in keys
    ]

    if requested == ALL_MONTHS:
        return ALL_MONTHS, months, None, None

    if requested in counts:
        chosen = requested
    elif month_key(today) in counts:
        chosen = month_key(today)
    else:
        passed = [key for key in keys if key <= month_key(today)]
        chosen = passed[-1] if passed else (keys[0] if keys else ALL_MONTHS)

    if chosen == ALL_MONTHS:
        return chosen, months, None, None

    index = keys.index(chosen)
    previous = keys[index - 1] if index > 0 else None
    following = keys[index + 1] if index + 1 < len(keys) else None

    return chosen, months, previous, following


def _display(mark):
    """Запись для ячейки: текст, вид, подсказка и цвет полоски типа."""
    if mark is None:
        return None

    style = ""
    hint = MARK_TITLES.get(mark.kind, "")

    if mark.grade_type_id is not None and mark.kind in (
        MARK_SCORE, *CREDIT_KINDS
    ):
        style = tone_style(mark.grade_type)
        hint = f"{mark.grade_type.name}\n{hint}" if hint else mark.grade_type.name

    return {"text": mark.label, "kind": mark.kind, "title": hint, "style": style}


def pair_columns(lessons, marks, today, chosen):
    """Колонки таблицы предмета за выбранный месяц (или за весь семестр).

    Колонка: day, date_label («19.10»), weekday («Пн»), number (номер пары,
    показывается, если в тот день у предмета несколько занятий), is_future,
    is_today, mark (запись для показа или None) и month (ключ месяца).
    """
    per_day = defaultdict(int)

    for lesson in lessons:
        per_day[lesson["day"]] += 1

    columns = []

    for lesson in lessons:
        day = lesson["day"]

        if chosen != ALL_MONTHS and month_key(day) != chosen:
            continue

        columns.append({
            "day": day,
            "iso": day.isoformat(),
            "date_label": f"{day:%d.%m}",
            "weekday": WEEKDAY_SHORT[day.isoweekday()],
            "number": lesson["number"],
            "show_number": per_day[day] > 1,
            "is_future": day > today,
            "is_today": day == today,
            "month": month_key(day),
            "mark": _display(
                marks.get((lesson["pair_id"], day, lesson["number"]))
            ),
        })

    return columns


def month_spans(columns):
    """Шапка «весь семестр»: [(подпись месяца, число колонок)] подряд."""
    spans = []

    for column in columns:
        if spans and spans[-1]["key"] == column["month"]:
            spans[-1]["count"] += 1
        else:
            spans.append({
                "key": column["month"],
                "label": month_label(column["month"]),
                "count": 1,
            })

    return spans


def pair_page(student, group_id, semester, pair_id, today, requested, *,
              scope=SCOPE_ALL, teacher_id=None):
    """Данные страницы предмета или None, если у студента такого предмета нет."""
    by_pair = held_lessons(group_id, semester, scope, teacher_id)
    lessons = by_pair.get(pair_id)

    if not lessons:
        return None

    pair = _pair_of(lessons)
    marks = student_marks(
        student, [pair_id], semester.start_date, semester.end_date
    )
    chosen, months, previous, following = month_choices(
        lessons, today, requested
    )
    columns = pair_columns(lessons, marks, today, chosen)

    return {
        "pair": pair,
        "name": pair.pair_name,
        "description": pair.description,
        "teacher_id": pair.teacher_id,
        "teacher": pair.teacher.teacher_name,
        "substitutes": _teachers(lessons)[1:],
        "credit": pair.grading == GRADING_CREDIT,
        "result": pair_result(pair, lessons, marks, Scale(), today),
        "columns": columns,
        "spans": month_spans(columns) if chosen == ALL_MONTHS else [],
        "months": months,
        "chosen": chosen,
        "chosen_label": (
            "Весь семестр" if chosen == ALL_MONTHS else month_label(chosen)
        ),
        "previous": previous,
        "following": following,
        "all_months": ALL_MONTHS,
        "previous_label": month_label(previous) if previous else "",
        "following_label": month_label(following) if following else "",
    }
