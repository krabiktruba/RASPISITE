"""Журнал в CSV: то, что сейчас на экране (те же фильтры и режим).

Файл: UTF-8 с BOM, разделитель «;», строки через CRLF — как остальные
выгрузки сайта, открывается в Excel двойным щелчком. Значения, похожие на
формулы, получают апостроф (csv_safe).

Полная таблица — одна строка на студента: Студент, Группа, Оценок, Средний и
по столбцу на каждое занятие («ДД.ММ.ГГГГ · N пара · Предмет»); в ячейке балл,
«Н», «Б» или пусто (оценки нет или у группы студента такого занятия нет).

«Только средние» — Студент, Группа, предметы, Общий; после студентов строки
«Итого: <группа>» и «Все выбранные», как под таблицей на экране.

Видимость та же, что на экране: преподаватель получает только то, что видит
в журнале.
"""

import csv
import io
import re

from schedule.csv_io import BOM, DELIMITER, csv_safe
from schedule.pdf_io import build_grid_pdf
from schedule.xlsx_io import build_xlsx


def _grid_rows(data):
    header = ["Студент", "Группа", "Оценок", "Средний"] + [
        f"{column['day']:%d.%m.%Y} · {column['number']} пара · {column['subject']}"
        for column in data["columns"]
    ]
    rows = [header]

    for row in data["rows"]:
        cells = [
            "" if cell.get("none") else cell.get("text", "")
            for cell in row["cells"]
        ]
        rows.append([row["name"], row["group"], row["scores"], row["average"]]
                    + cells)

    return rows


def _average_rows(data):
    avg = data["avg"]
    rows = [["Студент", "Группа"] + avg["subjects"] + ["Общий"]]

    for row in avg["rows"]:
        rows.append(
            [row["name"], row["group"]]
            + [cell["text"] for cell in row["cells"]]
            + [row["overall"]]
        )

    for item in avg["groups"]:
        rows.append(
            [f"Итого: {item['group'].group_name}", item["students"]]
            + [cell["text"] for cell in item["cells"]]
            + [item["overall"]]
        )

    if len(avg["groups"]) > 1:
        total = avg["total"]
        rows.append(
            ["Все выбранные", total["students"]]
            + [cell["text"] for cell in total["cells"]]
            + [total["overall"]]
        )

    return rows


def build_journal_csv(data):
    """Байты файла по словарю build_journal."""
    rows = _average_rows(data) if data["averages_mode"] else _grid_rows(data)

    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=DELIMITER, lineterminator="\r\n")

    for row in rows:
        writer.writerow([csv_safe(cell) for cell in row])

    return (BOM + buffer.getvalue()).encode("utf-8")


_NUMBER = re.compile(r"^-?\d+(?:[.,]\d+)?$")


def _typed(value):
    """Для xlsx: «78,5» и «85» — числа (их можно считать), «Н», «—» — текст."""
    if isinstance(value, str):
        if value == "—":
            return None

        if _NUMBER.match(value):
            number = float(value.replace(",", "."))

            return int(number) if re.fullmatch(r"-?\d+", value) else number

    return value


def build_journal_xlsx(data):
    """Байты .xlsx: те же строки, что в CSV, но с числами вместо текста.

    Шапка закреплена, закреплены и два первых столбца (студент, группа).
    """
    rows = _average_rows(data) if data["averages_mode"] else _grid_rows(data)
    header, body = rows[0], rows[1:]
    typed = [header] + [
        [row[0], row[1]] + [_typed(value) for value in row[2:]]
        for row in body
    ]
    widths = [28, 10] + [
        13 if data["averages_mode"] else 16
        for _ in header[2:]
    ]

    return build_xlsx(
        typed, title="Журнал", widths=widths, freeze_rows=1, freeze_cols=2
    )


def build_journal_pdf(data, subtitle=""):
    """Байты PDF: та же таблица, что в CSV; широкая режется на листы.

    Столбцы «Студент» и «Группа» повторяются на каждом листе, шапка — на
    каждой странице.
    """
    rows = _average_rows(data) if data["averages_mode"] else _grid_rows(data)

    return build_grid_pdf(
        rows[0], rows[1:], title="Журнал", subtitle=subtitle, first_columns=2,
    )
