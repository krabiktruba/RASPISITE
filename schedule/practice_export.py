"""Ведомость практики группы в Excel (раунд 77): предприятия и оценки."""

from django.db.models import Count

from .models import PracticeDiaryEntry
from .practice import REPORT_LABELS
from .score_scale import five_point
from .xlsx_io import build_xlsx

HEADERS = [
    "№", "Студент", "Предприятие", "Адрес", "Руководитель от предприятия",
    "Должность", "Руководитель от колледжа", "С", "По", "Записей в дневнике",
    "Отчёт", "Оценка (0–100)", "Оценка (5-балльная)", "Комментарий руководителя",
]
WIDTHS = [5, 30, 28, 28, 26, 18, 26, 12, 12, 12, 18, 14, 14, 36]


def _day(value):
    return f"{value:%d.%m.%Y}" if value else ""


def diary_counts(practice):
    """{id практики студента: число записей дневника}."""
    found = (
        PracticeDiaryEntry.objects.filter(assignment__practice=practice)
        .values("assignment_id").annotate(total=Count("pk"))
    )

    return {item["assignment_id"]: item["total"] for item in found}


def sheet_lines(practice, rows):
    """Строки таблицы: заголовок и по строке на каждого студента из rows."""
    counts = diary_counts(practice)
    lines = [list(HEADERS)]

    for number, row in enumerate(rows, start=1):
        item = row["item"]
        report = getattr(item, "report", None) if item else None
        supervisor = row["supervisor"]
        lines.append([
            number,
            row["name"],
            row["company"],
            row["address"],
            row["boss"],
            row["boss_post"],
            supervisor.teacher_name if supervisor and item else "",
            _day(row["start_date"]) if item else "",
            _day(row["end_date"]) if item else "",
            counts.get(item.pk, 0) if item else 0,
            REPORT_LABELS[row["report_state"]] if item else "",
            row["score"],
            five_point(row["score"]),
            report.grade_comment if report else "",
        ])

    return lines


def build_practice_xlsx(practice, rows):
    """Байты .xlsx: студенты практики, предприятия, отчёт и оценка."""
    return build_xlsx(
        sheet_lines(practice, rows), title="Практика", widths=WIDTHS,
        freeze_rows=1, freeze_cols=2,
    )
