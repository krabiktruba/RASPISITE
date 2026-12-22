"""Чтение таблиц из .docx без сторонних библиотек (раунд 80).

Файл Word — это ZIP с XML. Нас интересуют только таблицы: расписание,
списки преподавателей и групп в Word почти всегда оформлены таблицей.
Каждая таблица документа становится отдельной «сырой» таблицей; перед ней
берётся ближайший короткий абзац как название («Расписание 1 курса»), это
помогает и человеку в предпросмотре, и ИИ.

* объединённые по горизонтали ячейки (gridSpan) заполняются значением
  левой, объединённые по вертикали (vMerge) — значением верхней: так же,
  как в чтении .xlsx;
* вложенные таблицы читаются как текст ячейки;
* удалённые правкой фрагменты (w:delText) не читаются;
* защита та же, что в xlsx_read: ограничение размера после распаковки,
  отказ от XML с DOCTYPE и сущностями.

Модуль не зависит от Django.
"""

import io
import xml.etree.ElementTree as ET
import zipfile

from .xlsx_read import MAX_COLUMNS, MAX_ROWS, XlsxError, _open

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

MAX_PART = 60 * 1024 * 1024
MAX_TABLES = 100
TITLE_LENGTH = 80

OLD_FORMAT_MAGIC = b"\xd0\xcf\x11\xe0"


class DocxError(Exception):
    """Файл не читается как .docx (текст понятен человеку)."""


def is_docx(raw):
    """Похоже ли на .docx: ZIP с word/document.xml."""
    if raw[:2] != b"PK":
        return False

    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            return "word/document.xml" in archive.namelist()
    except zipfile.BadZipFile:
        return False


def _paragraph_text(paragraph):
    parts = []

    for node in paragraph.iter():
        if node.tag == W + "t":
            parts.append(node.text or "")
        elif node.tag in (W + "tab", W + "br", W + "cr"):
            parts.append(" ")
        elif node.tag == W + "noBreakHyphen":
            parts.append("-")

    return " ".join("".join(parts).split())


def _cell_text(cell):
    """Текст ячейки: абзацы через пробел (вложенные таблицы — тоже)."""
    parts = []

    for paragraph in cell.iter(W + "p"):
        text = _paragraph_text(paragraph)

        if text:
            parts.append(text)

    return " ".join(parts)


def _children(element, name):
    """Дети с тегом name, в том числе внутри w:sdt (элементы управления)."""
    for child in element:
        if child.tag == W + name:
            yield child
        elif child.tag == W + "sdt":
            content = child.find(W + "sdtContent")

            if content is not None:
                yield from _children(content, name)


def _property(cell, name):
    properties = cell.find(W + "tcPr")

    return None if properties is None else properties.find(W + name)


def _span(cell):
    node = _property(cell, "gridSpan")

    try:
        return max(1, min(int(node.get(W + "val")), MAX_COLUMNS))
    except (AttributeError, TypeError, ValueError):
        return 1


def _vertical(cell):
    """None — нет слияния, True — начало слияния, False — продолжение."""
    node = _property(cell, "vMerge")

    if node is None:
        return None

    return node.get(W + "val") == "restart"


def table_rows(table):
    """Строки таблицы w:tbl: список списков текстов одной ширины."""
    rows = []
    above = []

    for row in _children(table, "tr"):
        cells = []

        for cell in _children(row, "tc"):
            text = _cell_text(cell)
            span = _span(cell)
            kind = _vertical(cell)
            column = len(cells)

            if kind is False and column < len(above):
                text = above[column]

            cells.extend([text] * span)

            if len(cells) > MAX_COLUMNS:
                raise DocxError(f"в таблице больше {MAX_COLUMNS} столбцов")

        rows.append(cells)
        above = cells

        if len(rows) > MAX_ROWS:
            raise DocxError(f"в таблице больше {MAX_ROWS} строк")

    width = max((len(row) for row in rows), default=0)

    return [row + [""] * (width - len(row)) for row in rows]


def read_docx(raw):
    """[(название, строки)] для каждой непустой таблицы документа."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise DocxError("файл повреждён или это не .docx") from None

    with archive:
        try:
            info = archive.getinfo("word/document.xml")
        except KeyError:
            raise DocxError("в файле нет документа Word") from None

        if info.file_size > MAX_PART:
            raise DocxError("документ слишком велик после распаковки")

        try:
            stream = _open(archive, "word/document.xml")
            root = ET.parse(stream).getroot()
        except XlsxError as exc:
            raise DocxError(str(exc)) from None
        except ET.ParseError:
            raise DocxError("документ повреждён") from None

    body = root.find(W + "body")

    if body is None:
        raise DocxError("документ повреждён")

    found = []
    title = ""

    def walk(parent):
        nonlocal title

        for child in parent:
            if child.tag == W + "p":
                text = _paragraph_text(child)

                if text:
                    title = text[:TITLE_LENGTH]

            elif child.tag == W + "tbl":
                if len(found) >= MAX_TABLES:
                    raise DocxError(f"в документе больше {MAX_TABLES} таблиц")

                rows = table_rows(child)

                if any(any(cell for cell in row) for row in rows):
                    found.append((title, rows))

                title = ""

            elif child.tag == W + "sdt":
                content = child.find(W + "sdtContent")

                if content is not None:
                    walk(content)

    walk(body)

    return found
