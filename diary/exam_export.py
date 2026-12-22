"""Печатные формы по экзаменам в .xlsx (раунд 74).

Три формы:
  * ведомость события — список группы с допуском, результатом и подписями;
  * расписание сессии — события группы (или всех групп) за период;
  * график консультаций — то же, но только консультации.

Образца ведомости колледжа пока нет (твой ответ C6.6: «спросить»), поэтому
форма обычная: шапка, таблица, итоги, подписи. Когда образец появится,
меняется только функция sheet_rows. PDF (раунд 84) строится из тех же строк.

Видимость: администратор видит всё; преподаватель — события, где он
экзаменатор или ведёт предмет; студент — события своей группы.
"""

import re

from django.db.models import Q
from schedule.access import (
    ROLE_ADMIN,
    own_group_id,
    own_teacher_id,
    user_role,
)
from schedule.dates import WEEKDAY_NAMES
from schedule.models import (
    EXAM_CONSULT,
    EXAM_CREDIT,
    EXAM_DEFENSE,
    EXAM_EXAM,
    EXAM_QUALIFYING,
    EXAM_RETAKE,
    ExamEvent,
)
from schedule.pdf_io import build_form_pdf
from schedule.xlsx_io import build_form_xlsx

from .averages import format_average
from .exam_results import MODE_NONE, needs_admission, result_mode
from .models import MARK_ABSENT, MARK_SCORE

SHEET_TITLES = {
    EXAM_EXAM: "Экзаменационная ведомость",
    EXAM_CREDIT: "Зачётная ведомость",
    EXAM_DEFENSE: "Ведомость защиты курсовой работы",
    EXAM_RETAKE: "Ведомость пересдачи",
    EXAM_QUALIFYING: "Ведомость квалификационного экзамена",
}

SIGN_LINE = "______________________"
MAX_RANGE_DAYS = 366

_DIGITS = re.compile(r"^\d{1,3}$")


def _typed(text):
    """«85» — числом (можно считать), «Н», «З», «НЗ» — текстом."""
    return int(text) if _DIGITS.match(text or "") else text


def _lines(blocks, last_column):
    """Одиночные строки на всю ширину: [(текст, стиль)] → строки и merges."""
    rows = []
    merges = []

    for text, style in blocks:
        rows.append([(text, style)])
        merges.append(f"A{len(rows)}:{last_column}{len(rows)}")

    return rows, merges


def sheet_rows(event, rows):
    """Строки и объединения ведомости события.

    rows — результат exam_results.event_rows. Возвращает (строки, merges).
    """
    mode = result_mode(event)
    admission = needs_admission(event)
    examiner = event.examiner.teacher_name if event.examiner_id else ""
    head = [(SHEET_TITLES.get(event.kind, "Ведомость"), "title")]
    info = [
        f"Группа: {event.group.group_name}",
        f"Предмет: {event.pair.pair_name}",
        f"Дата: {event.date:%d.%m.%Y}, "
        f"{WEEKDAY_NAMES[event.date.isoweekday()].lower()}",
    ]

    if event.time_text:
        info.append(f"Время: {event.time_text}")

    if event.room:
        info.append(f"Аудитория: {event.room}")

    if examiner:
        info.append(f"Экзаменатор: {examiner}")

    if event.commission:
        info.append(f"Комиссия: {event.commission}")

    if event.note:
        info.append(f"Примечание: {event.note}")

    top, merges = _lines(head + [(line, "plain") for line in info], "E")
    top.append([])
    table = [[
        ("№", "head"), ("Студент", "head"),
        ("Допуск" if admission else "Основание", "head"),
        ("Результат", "head"), ("Подпись", "head"),
    ]]

    for number, row in enumerate(rows, start=1):
        if admission:
            third = "допущен" if row["admitted"] else "не допущен"
        else:
            third = row["note"]

        table.append([
            (number, "center"), (row["name"], "cell"), (third, "center"),
            (_typed(row["text"]), "center"), ("", "cell"),
        ])

    out = top + table
    out.append([])

    # итоги
    total = len(rows)
    marks = [row["mark"] for row in rows if row["mark"] is not None]
    appeared = [mark for mark in marks if mark.kind != MARK_ABSENT]
    scores = [
        mark.score for mark in marks
        if mark.kind == MARK_SCORE and mark.score is not None
    ]
    summary = [f"Всего в списке: {total}"]

    if admission:
        allowed = sum(1 for row in rows if row["admitted"])
        summary.append(f"Допущено: {allowed}")
        summary.append(f"Не допущено: {total - allowed}")

    if mode != MODE_NONE:
        summary.append(f"Явилось: {len(appeared)}")
        summary.append(
            f"Не явилось: {sum(1 for m in marks if m.kind == MARK_ABSENT)}"
        )

    if scores:
        summary.append(
            f"Средний балл: {format_average(sum(scores) / len(scores))}"
        )

    for line in summary:
        out.append([(line, "bold")])
        merges.append(f"A{len(out)}:E{len(out)}")

    out.append([])
    signer = examiner or event.pair.teacher.teacher_name
    sign_lines = [f"Экзаменатор: {SIGN_LINE} / {signer} /"]

    if event.commission:
        sign_lines.append(f"Члены комиссии: {event.commission}")
        sign_lines.append(f"Подписи: {SIGN_LINE}  {SIGN_LINE}")

    sign_lines.append(f"Дата заполнения: {SIGN_LINE}")

    for line in sign_lines:
        out.append([(line, "plain")])
        merges.append(f"A{len(out)}:E{len(out)}")

    return out, merges


def build_sheet_xlsx(event, rows):
    """Байты .xlsx ведомости события."""
    lines, merges = sheet_rows(event, rows)

    return build_form_xlsx(
        lines, title="Ведомость", widths=[5, 36, 16, 14, 22], merges=merges,
    )


SHEET_WIDTHS = [5, 36, 16, 14, 22]
SCHEDULE_WIDTHS = [12, 14, 14, 12, 22, 30, 12, 24, 30]
CONSULT_WIDTHS = [12, 14, 14, 12, 30, 12, 26]


def build_sheet_pdf(event, rows):
    """Байты PDF ведомости события (те же строки, что в .xlsx)."""
    lines, merges = sheet_rows(event, rows)

    return build_form_pdf(
        lines, title="Ведомость", widths=SHEET_WIDTHS, merges=merges,
    )


# ---------------------------------------------------------------------------
# Списки событий
# ---------------------------------------------------------------------------


def event_row(event):
    """Событие как плоский словарь для таблиц и выгрузок."""
    return {
        "id": event.pk,
        "date": event.date,
        "weekday": WEEKDAY_NAMES[event.date.isoweekday()],
        "time": event.time_text,
        "group": event.group.group_name,
        "group_id": event.group_id,
        "kind": event.kind,
        "kind_label": event.kind_label,
        "subject": event.pair.pair_name,
        "room": event.room,
        "examiner": event.examiner.teacher_name if event.examiner_id else "",
        "examiner_id": event.examiner_id,
        "teacher": event.pair.teacher.teacher_name,
        "teacher_id": event.pair.teacher_id,
        "commission": event.commission,
        "note": event.note,
    }


def events_for(user, first, last, group_id=None, consultations=None):
    """События, которые видит человек, за период [first, last].

    consultations: None — все, True — только консультации, False — без них.
    Возвращает список словарей event_row по дате, группе, номеру.
    """
    queryset = ExamEvent.objects.select_related(
        "group", "pair", "pair__teacher", "examiner"
    ).filter(date__range=(first, last))
    role = user_role(user)

    if role == ROLE_ADMIN:
        pass
    elif own_teacher_id(user):
        teacher_id = own_teacher_id(user)
        queryset = queryset.filter(
            Q(examiner_id=teacher_id) | Q(pair__teacher_id=teacher_id)
        )
    else:
        own = own_group_id(user)

        if own is None:
            return []

        queryset = queryset.filter(group_id=own)

    if group_id:
        queryset = queryset.filter(group_id=group_id)

    if consultations is True:
        queryset = queryset.filter(kind=EXAM_CONSULT)
    elif consultations is False:
        queryset = queryset.exclude(kind=EXAM_CONSULT)

    rows = [event_row(event) for event in queryset]
    rows.sort(key=lambda row: (row["date"], row["group"].casefold(), row["id"]))

    return rows


def _period_line(first, last, group_name):
    text = f"Период: {first:%d.%m.%Y} — {last:%d.%m.%Y}"

    return f"{text}. Группа: {group_name}" if group_name else text


def schedule_rows(rows, first, last, group_name=""):
    """Расписание сессии: все события за период. Возвращает (строки, merges)."""
    columns = [
        "Дата", "День", "Время", "Группа", "Вид", "Предмет", "Аудитория",
        "Экзаменатор", "Комиссия",
    ]
    out = [
        [("Расписание сессии", "title")],
        [(_period_line(first, last, group_name), "plain")],
        [],
        [(name, "head") for name in columns],
    ]
    merges = ["A1:I1", "A2:I2"]

    for row in rows:
        out.append([
            (f"{row['date']:%d.%m.%Y}", "center"), (row["weekday"], "center"),
            (row["time"], "center"), (row["group"], "center"),
            (row["kind_label"], "cell"), (row["subject"], "cell"),
            (row["room"], "center"), (row["examiner"], "cell"),
            (row["commission"], "cell"),
        ])

    if not rows:
        out.append([("За этот период событий нет.", "note")])
        merges.append("A5:I5")

    return out, merges


def build_schedule_xlsx(rows, first, last, group_name=""):
    lines, merges = schedule_rows(rows, first, last, group_name)

    return build_form_xlsx(
        lines, title="Расписание сессии", merges=merges, landscape=True,
        widths=[12, 14, 14, 12, 22, 30, 12, 24, 30],
    )


def consultation_rows(rows, first, last, group_name=""):
    """График консультаций. Возвращает (строки, merges)."""
    columns = [
        "Дата", "День", "Время", "Группа", "Предмет", "Аудитория",
        "Преподаватель",
    ]
    out = [
        [("График консультаций", "title")],
        [(_period_line(first, last, group_name), "plain")],
        [],
        [(name, "head") for name in columns],
    ]
    merges = ["A1:G1", "A2:G2"]

    for row in rows:
        out.append([
            (f"{row['date']:%d.%m.%Y}", "center"), (row["weekday"], "center"),
            (row["time"], "center"), (row["group"], "center"),
            (row["subject"], "cell"), (row["room"], "center"),
            (row["examiner"] or row["teacher"], "cell"),
        ])

    if not rows:
        out.append([("За этот период консультаций нет.", "note")])
        merges.append("A5:G5")

    return out, merges


def build_consultations_xlsx(rows, first, last, group_name=""):
    lines, merges = consultation_rows(rows, first, last, group_name)

    return build_form_xlsx(
        lines, title="График консультаций", merges=merges, landscape=True,
        widths=[12, 14, 14, 12, 30, 12, 26],
    )


def build_schedule_pdf(rows, first, last, group_name=""):
    lines, merges = schedule_rows(rows, first, last, group_name)

    return build_form_pdf(
        lines, title="Расписание сессии", merges=merges, landscape=True,
        widths=SCHEDULE_WIDTHS, font_size=8,
    )


def build_consultations_pdf(rows, first, last, group_name=""):
    lines, merges = consultation_rows(rows, first, last, group_name)

    return build_form_pdf(
        lines, title="График консультаций", merges=merges, landscape=True,
        widths=CONSULT_WIDTHS,
    )
