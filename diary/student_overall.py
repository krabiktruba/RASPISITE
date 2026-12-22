"""«Общий журнал» студента (раунд 68): все предметы семестра в одной таблице
и итоги по семестрам, курсам и за всё время.

Таблица: строки — предметы, столбцы — даты занятий (по месяцам, как на
странице предмета), справа средний балл и итоговая оценка по предмету.
«Среднего по дню» нет (твой ответ C3.8).

Итоги по семестрам (твой ответ C3.3): итоговая по предмету считается по
формуле (diary.grading); средний за семестр — среднее итоговых по
процентным предметам; средний за курс — среднее средних семестров курса;
«за всё время» — среднее средних всех семестров. Зачётные предметы в средние
не входят, но показаны («Зачтено» / «Не зачтено»). Итоги считаются по
оценкам, а не по расписанию: оно со временем меняется, а оценки остаются.
"""

from collections import defaultdict

from schedule.dates import WEEKDAY_SHORT
from schedule.models import GRADING_CREDIT, Pair, Semester

from .grading import CREDIT_WORDS, Scale, credit_state, final_grade, round_half_up
from .models import CREDIT_KINDS, MARK_SCORE, Mark
from .student_journal import (
    ALL_MONTHS,
    SCOPE_ALL,
    _display,
    held_lessons,
    month_choices,
    month_key,
    month_label,
    month_spans,
    pair_result,
    student_marks,
)


def course_of(semester_number):
    """Курс по номеру семестра: 1–2 → 1, 3–4 → 2, …"""
    return (semester_number + 1) // 2


def _mean(values):
    values = [value for value in values if value is not None]

    return sum(values) / len(values) if values else None


def semester_results(student):
    """Итоги студента по всем семестрам, у которых есть оценки.

    Возвращает {"courses": [{number, semesters: [{semester, subjects, average}],
    average}], "average": средний за всё время}. subjects — [{pair_id, name,
    credit, final, average, credit_word, credit_state}], по алфавиту.
    Средние округлены «от .5 вверх» до одной цифры.
    """
    marks = list(
        Mark.objects.filter(student=student).values_list(
            "pair_id", "lesson_date", "pair_number", "kind", "score",
            "grade_type_id",
        )
    )

    if not marks:
        return {"courses": [], "average": None}

    pairs = {
        pair.pk: pair for pair in Pair.objects.filter(
            pk__in={mark[0] for mark in marks}
        )
    }
    scale = Scale()
    semesters = []

    for semester in Semester.objects.order_by("semester_number"):
        buckets = defaultdict(dict)
        credits = defaultdict(list)
        touched = set()

        for pair_id, day, number, kind, score, type_id in marks:
            if not semester.start_date <= day <= semester.end_date:
                continue

            touched.add(pair_id)

            if kind == MARK_SCORE:
                scale.add(buckets[pair_id], type_id, score)
            elif kind in CREDIT_KINDS:
                credits[pair_id].append((kind, day, number))

        if not touched:
            continue

        subjects = []

        for pair_id in touched:
            pair = pairs.get(pair_id)

            if pair is None:
                continue

            is_credit = pair.grading == GRADING_CREDIT
            value = scale.average(buckets[pair_id])
            state = credit_state(credits[pair_id])
            subjects.append({
                "pair_id": pair_id,
                "name": pair.pair_name,
                "credit": is_credit,
                "final": None if is_credit else final_grade(value),
                "average": None if is_credit else round_half_up(value, 1),
                "credit_state": state,
                "credit_word": CREDIT_WORDS.get(state, ""),
            })

        subjects.sort(key=lambda item: (item["name"].casefold(), item["pair_id"]))
        raw = _mean(item["final"] for item in subjects)
        semesters.append({
            "semester": semester,
            "subjects": subjects,
            "raw": raw,
            "average": round_half_up(raw, 1),
        })

    by_course = defaultdict(list)

    for item in semesters:
        by_course[course_of(item["semester"].semester_number)].append(item)

    courses = []

    for number in sorted(by_course):
        raw = _mean(item["raw"] for item in by_course[number])
        courses.append({
            "number": number,
            "semesters": by_course[number],
            "average": round_half_up(raw, 1),
        })

    return {
        "courses": courses,
        "average": round_half_up(_mean(item["raw"] for item in semesters), 1),
    }


def _cell(lessons, marks, pair_id, day):
    """Ячейка предмета на дату: запись для показа, есть ли занятие."""
    here = [lesson for lesson in lessons if lesson["day"] == day]

    if not here:
        return {"has_lesson": False, "mark": None, "text": ""}

    shown = [
        _display(marks.get((pair_id, day, lesson["number"])))
        for lesson in here
    ]
    shown = [item for item in shown if item]

    if not shown:
        return {"has_lesson": True, "mark": None, "text": ""}

    first = shown[0]

    return {
        "has_lesson": True,
        "mark": first,
        "text": " ".join(item["text"] for item in shown),
        "kind": first["kind"] if len(shown) == 1 else "",
    }


def overall_page(student, group_id, semester, today, requested, *,
                 scope=SCOPE_ALL, teacher_id=None):
    """Данные «Общего журнала»: таблица предметов × даты и итоги по семестрам."""
    by_pair = held_lessons(group_id, semester, scope, teacher_id)
    pairs = {lessons[0]["pair_id"]: lessons[0]["pair"] for lessons in by_pair.values()}
    marks = student_marks(
        student, list(by_pair), semester.start_date, semester.end_date
    )
    everything = [lesson for lessons in by_pair.values() for lesson in lessons]
    chosen, months, previous, following = month_choices(
        everything, today, requested
    )
    days = sorted({
        lesson["day"] for lesson in everything
        if chosen == ALL_MONTHS or month_key(lesson["day"]) == chosen
    })
    columns = [
        {
            "day": day,
            "date_label": f"{day:%d.%m}",
            "weekday": WEEKDAY_SHORT[day.isoweekday()],
            "is_today": day == today,
            "is_future": day > today,
            "month": month_key(day),
        }
        for day in days
    ]
    scale = Scale()
    rows = []

    for pair_id, lessons in by_pair.items():
        pair = pairs[pair_id]
        result = pair_result(pair, lessons, marks, scale, today)
        rows.append({
            "pair_id": pair_id,
            "name": pair.pair_name,
            "credit": pair.grading == GRADING_CREDIT,
            "result": result,
            "cells": [
                _cell(lessons, marks, pair_id, column["day"])
                for column in columns
            ],
        })

    rows.sort(key=lambda row: (row["name"].casefold(), row["pair_id"]))

    return {
        "rows": rows,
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
        "history": semester_results(student),
    }
