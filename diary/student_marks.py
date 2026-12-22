"""Страница «Дневник» студента: его занятия за неделю и свои оценки."""

from datetime import timedelta

from schedule.dates import full_label

from .grade_types import mark_marker
from .grading import Scale, final_grade, round_half_up
from .lessons import week_lessons
from .models import (
    MARK_ABSENT,
    MARK_FAIL,
    MARK_ILL,
    MARK_PASS,
    MARK_SCORE,
    Mark,
)

MARK_TITLES = {
    MARK_SCORE: "Оценка",
    MARK_ABSENT: "Не был",
    MARK_ILL: "Болел",
    MARK_PASS: "Зачтено",
    MARK_FAIL: "Не зачтено",
}


def week_marks(student, first, last):
    """Записи студента за период: {(пара, дата, номер пары): запись для показа}.

    Запись для показа: {"text": «85» / «Н» / «Б» / «З» / «НЗ», "kind": вид,
    "title": подсказка, "score": баллы или None, "type_id": тип оценки}.
    """
    result = {}

    for mark in Mark.objects.select_related("grade_type").filter(
        student=student, lesson_date__range=(first, last)
    ):
        type_style, type_hint = mark_marker(mark)
        result[(mark.pair_id, mark.lesson_date, mark.pair_number)] = {
            "text": mark.label,
            "kind": mark.kind,
            "title": type_hint or MARK_TITLES.get(mark.kind, ""),
            "type_style": type_style,
            "score": mark.score,
            "type_id": mark.grade_type_id,
        }

    return result


def student_week(student, group_id, monday):
    """Дневник студента за неделю.

    Возвращает (дни, итоги). Дни — только те, в которые были занятия:
    {"day", "label", "lessons": [{number, subject, teacher, note,
    status_label, mark}]}; mark — запись для показа или None (оценки нет).
    Итоги — {"average", "final", "missing", "scores", "absent", "ill"};
    average — взвешенный по типам средний балл (одна цифра после запятой)
    или None, если оценок с баллами за неделю нет; final — он же целым
    числом, «как будет в итоговой, если так и пойдёт»; missing — типы с
    весом, по которым оценок пока нет.

    Занятия берутся из дневника группы (week_lessons): отменённые и ушедшие
    по переносу в них не входят, праздники и воскресенье пропускаются.
    """
    saturday = monday + timedelta(days=5)
    marks = week_marks(student, monday, saturday)
    days = []
    scale = Scale()
    buckets = {}
    scores = 0
    absent = ill = 0

    for day, lessons in week_lessons(group_id, monday):
        rows = []

        for lesson in lessons:
            mark = marks.get((lesson["pair_id"], day, lesson["number"]))

            if mark is not None:
                if mark["kind"] == MARK_SCORE:
                    scores += 1
                    scale.add(buckets, mark["type_id"], mark["score"])
                elif mark["kind"] == MARK_ABSENT:
                    absent += 1
                elif mark["kind"] == MARK_ILL:
                    ill += 1

            rows.append({
                "number": lesson["number"],
                "subject": lesson["subject"],
                "description": lesson["description"],
                "room": lesson["room"],
                "teacher": lesson["teacher"],
                "teacher_id": lesson["teacher_id"],
                "note": lesson["note"],
                "status_label": lesson["status_label"],
                "mark": mark,
            })

        if rows:
            days.append({"day": day, "label": full_label(day), "lessons": rows})

    value = scale.average(buckets)
    summary = {
        "average": round_half_up(value, 1),
        "final": final_grade(value),
        "missing": scale.missing(buckets) if scores else [],
        "scores": scores,
        "absent": absent,
        "ill": ill,
    }

    return days, summary
