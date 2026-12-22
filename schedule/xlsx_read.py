"""Чтение .xlsx без сторонних библиотек (раунд 78).

Нужно для умной загрузки: админ приносит таблицу Excel, а не только CSV.
Читаются все видимые листы; каждая ячейка превращается в текст:

* числа записываются как есть (целое без «.0»);
* ячейки с форматом даты и времени становятся «ДД.ММ.ГГГГ» и «ЧЧ:ММ»;
* объединённые ячейки заполняются значением левой верхней (в таблицах
  расписания группу и день часто пишут одной объединённой ячейкой);
* формулы читаются по сохранённому значению, сами не выполняются.

Защита: файл распаковывается с ограничением размера (защита от «бомб»),
XML с описанием типа документа и сущностями отклоняется (защита от
подмены внешних ресурсов и раздувания). Модуль не зависит от Django.
"""

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

MAX_PART_BYTES = 200 * 1024 * 1024   # одна часть файла после распаковки
MAX_ROWS = 200_000
MAX_COLUMNS = 200
MAX_MERGE_CELLS = 10_000             # самая большая объединённая область

OLD_FORMAT_MAGIC = b"\xd0\xcf\x11\xe0"

# Встроенные номера форматов даты и времени
_DATE_IDS = set(range(14, 23)) | set(range(27, 37)) | set(range(45, 48)) | set(
    range(50, 59)
)
_TIME_ONLY_IDS = {18, 19, 20, 21, 45, 46, 47}


class XlsxError(Exception):
    """Файл не читается как xlsx (текст понятен человеку)."""


def _local(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _attr(element, name):
    """Значение атрибута по «локальному» имени, без пространства имён."""
    for key, value in element.attrib.items():
        if key == name or key.rsplit("}", 1)[-1] == name:
            return value

    return None


class _Limited(io.RawIOBase):
    """Обёртка, которая прерывает чтение сверх предела."""

    def __init__(self, source, limit):
        self.source = source
        self.limit = limit
        self.total = 0

    def readable(self):
        return True

    def readinto(self, buffer):
        data = self.source.read(len(buffer))
        self.total += len(data)

        if self.total > self.limit:
            raise XlsxError("часть файла слишком велика после распаковки")

        buffer[:len(data)] = data

        return len(data)


def _open(archive, name):
    """Часть архива с проверкой на «бомбу» и на DOCTYPE/ENTITY."""
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None

    if info.file_size > MAX_PART_BYTES:
        raise XlsxError("часть файла слишком велика после распаковки")

    raw = _Limited(archive.open(info), MAX_PART_BYTES)
    reader = io.BufferedReader(raw)
    head = reader.peek(4096)[:4096].lower()

    if b"<!doctype" in head or b"<!entity" in head:
        raise XlsxError("файл содержит недопустимую разметку")

    return reader


def _parse(archive, name):
    """Дерево XML небольшой части (книга, связи, стили, строки)."""
    stream = _open(archive, name)

    if stream is None:
        return None

    try:
        return ET.parse(stream).getroot()
    except ET.ParseError:
        raise XlsxError(f"часть «{name}» повреждена") from None


# ---------------------------------------------------------------------------
# Строки, стили, книга
# ---------------------------------------------------------------------------

def _text_of(element):
    """Текст элемента <si> или <is>: <t> и <r><t>, без фонетических подсказок."""
    parts = []

    for child in element:
        tag = _local(child.tag)

        if tag == "t":
            parts.append(child.text or "")

        elif tag == "r":
            parts.extend(
                inner.text or "" for inner in child if _local(inner.tag) == "t"
            )

    return "".join(parts)


def _shared_strings(archive):
    root = _parse(archive, "xl/sharedStrings.xml")

    if root is None:
        return []

    return [_text_of(item) for item in root if _local(item.tag) == "si"]


_PLAIN_FORMATS = {"general", "standard", "стандартный", "основной"}


def _format_kind(code):
    """'date', 'time' или None по коду числового формата."""
    cleaned = re.sub(r'"[^"]*"', "", code)
    cleaned = re.sub(r"\[[^\]]*\]", "", cleaned)
    cleaned = re.sub(r"\\.", "", cleaned).lower().strip()

    if cleaned in _PLAIN_FORMATS:
        return None

    has_date = bool(re.search(r"[dy]", cleaned))
    has_clock = bool(re.search(r"[hs]", cleaned))

    if has_date:
        return "date"

    if has_clock:
        return "time"

    return None


def _styles(archive):
    """Для каждого номера стиля: 'date', 'time' или None."""
    root = _parse(archive, "xl/styles.xml")

    if root is None:
        return []

    custom = {}

    for node in root.iter():
        if _local(node.tag) == "numFmt":
            fmt_id = _attr(node, "numFmtId")
            code = _attr(node, "formatCode") or ""

            if fmt_id and fmt_id.isdigit():
                custom[int(fmt_id)] = code

    kinds = []

    for block in root:
        if _local(block.tag) != "cellXfs":
            continue

        for xf in block:
            if _local(xf.tag) != "xf":
                continue

            fmt = _attr(xf, "numFmtId") or "0"
            fmt = int(fmt) if fmt.isdigit() else 0

            if fmt in custom:
                kinds.append(_format_kind(custom[fmt]))
            elif fmt in _DATE_IDS:
                kinds.append("time" if fmt in _TIME_ONLY_IDS else "date")
            else:
                kinds.append(None)

    return kinds


def _workbook(archive):
    """[(название листа, путь к XML)] видимых листов и признак системы 1904."""
    book = _parse(archive, "xl/workbook.xml")

    if book is None:
        raise XlsxError("это не файл Excel (.xlsx)")

    rels = _parse(archive, "xl/_rels/workbook.xml.rels")
    targets = {}

    if rels is not None:
        for rel in rels:
            rel_id = _attr(rel, "Id")
            target = _attr(rel, "Target")

            if rel_id and target:
                if target.startswith("/"):
                    targets[rel_id] = target.lstrip("/")
                else:
                    targets[rel_id] = "xl/" + target.lstrip("./")

    date1904 = False
    sheets = []

    for node in book.iter():
        tag = _local(node.tag)

        if tag == "workbookPr":
            date1904 = (_attr(node, "date1904") or "") in ("1", "true")

        elif tag == "sheet":
            if (_attr(node, "state") or "visible") != "visible":
                continue

            path = targets.get(_attr(node, "id") or "")

            if path:
                sheets.append((_attr(node, "name") or "Лист", path))

    return sheets, date1904


# ---------------------------------------------------------------------------
# Значения ячеек
# ---------------------------------------------------------------------------

def _number_text(raw):
    """Число из <v> как текст: целое без хвоста «.0», без «1E-05»."""
    raw = (raw or "").strip()

    try:
        value = Decimal(raw)
    except InvalidOperation:
        return raw

    if value == value.to_integral_value():
        return str(int(value))

    return format(value.normalize(), "f")


def serial_to_text(raw, kind, date1904=False):
    """Число-дата Excel -> «ДД.ММ.ГГГГ», «ЧЧ:ММ» или оба вместе."""
    try:
        number = Decimal((raw or "").strip())
    except InvalidOperation:
        return (raw or "").strip()

    epoch = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)

    try:
        moment = epoch + timedelta(
            seconds=int((number * 86400).to_integral_value())
        )
    except (OverflowError, ValueError):
        return _number_text(raw)

    clock = (
        moment.strftime("%H:%M:%S") if moment.second else moment.strftime("%H:%M")
    )

    if kind == "time" or (0 <= number < 1):
        return clock

    if moment.hour or moment.minute or moment.second:
        return moment.strftime("%d.%m.%Y ") + clock

    return moment.strftime("%d.%m.%Y")


def _column_index(ref):
    """«AB12» -> 27 (с нуля); None, если ссылка не разобрана."""
    match = re.match(r"^([A-Za-z]{1,3})\d*$", ref or "")

    if not match:
        return None

    index = 0

    for letter in match.group(1).upper():
        index = index * 26 + (ord(letter) - 64)

    return index - 1


def _cell_ref(ref):
    match = re.match(r"^([A-Za-z]{1,3})(\d+)$", ref or "")

    if not match:
        return None

    return int(match.group(2)) - 1, _column_index(match.group(1))


def _cell_value(cell, shared, styles, date1904):
    kind = _attr(cell, "t") or "n"
    style = _attr(cell, "s")
    value = None
    inline = None

    for child in cell:
        tag = _local(child.tag)

        if tag == "v":
            value = child.text or ""
        elif tag == "is":
            inline = _text_of(child)

    if kind == "inlineStr":
        return inline or ""

    if value is None:
        return ""

    if kind == "s":
        try:
            return shared[int(value)]
        except (ValueError, IndexError):
            return ""

    if kind == "str":
        return value

    if kind == "b":
        return "1" if value.strip() == "1" else "0"

    if kind == "e":
        return ""

    # Число (в том числе дата)
    style_kind = None

    if style and style.isdigit() and int(style) < len(styles):
        style_kind = styles[int(style)]

    if style_kind:
        return serial_to_text(value, style_kind, date1904)

    return _number_text(value)


def _read_sheet(archive, path, shared, styles, date1904):
    stream = _open(archive, path)

    if stream is None:
        return []

    cells = {}
    merges = []
    next_row = 0

    try:
        for _event, node in ET.iterparse(stream, events=("end",)):
            tag = _local(node.tag)

            if tag == "row":
                number = _attr(node, "r")
                row = int(number) - 1 if number and number.isdigit() else next_row
                next_row = row + 1

                if row >= MAX_ROWS:
                    raise XlsxError(f"в листе больше {MAX_ROWS} строк")

                column = 0

                for cell in node:
                    if _local(cell.tag) != "c":
                        continue

                    ref = _attr(cell, "r")
                    place = _cell_ref(ref) if ref else None

                    if place is not None and place[1] is not None:
                        column = place[1]

                    if column < MAX_COLUMNS:
                        text = _cell_value(cell, shared, styles, date1904)

                        if text != "":
                            cells[(row, column)] = text

                    column += 1

                node.clear()

            elif tag == "mergeCell":
                merges.append(_attr(node, "ref") or "")

    except ET.ParseError:
        raise XlsxError("лист повреждён и не читается") from None

    _apply_merges(cells, merges)

    if not cells:
        return []

    height = max(row for row, _ in cells) + 1
    width = max(column for _, column in cells) + 1
    rows = [[""] * width for _ in range(height)]

    for (row, column), text in cells.items():
        rows[row][column] = text

    return rows


def _apply_merges(cells, merges):
    """Размножает значение левой верхней ячейки по объединённой области."""
    for ref in merges:
        if ":" not in ref:
            continue

        start, end = ref.split(":", 1)
        first, last = _cell_ref(start), _cell_ref(end)

        if first is None or last is None or None in first or None in last:
            continue

        top, left = first
        bottom, right = last
        area = (bottom - top + 1) * (right - left + 1)

        if area < 2 or area > MAX_MERGE_CELLS:
            continue

        value = cells.get((top, left))

        if value is None:
            continue

        for row in range(top, bottom + 1):
            for column in range(left, min(right, MAX_COLUMNS - 1) + 1):
                cells.setdefault((row, column), value)


# ---------------------------------------------------------------------------
# Вход
# ---------------------------------------------------------------------------

def read_xlsx(raw):
    """Читает книгу: [(название листа, [[текст, …], …])] только непустых листов.

    Ошибки — XlsxError с понятным текстом.
    """
    if raw[:4] == OLD_FORMAT_MAGIC:
        raise XlsxError(
            "это старый формат Excel (.xls): сохраните файл как .xlsx или .csv"
        )

    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise XlsxError("это не файл Excel (.xlsx)") from None

    with archive:
        sheets, date1904 = _workbook(archive)

        if not sheets:
            raise XlsxError("в книге нет видимых листов")

        shared = _shared_strings(archive)
        styles = _styles(archive)
        result = []

        for name, path in sheets:
            rows = _read_sheet(archive, path, shared, styles, date1904)

            if rows:
                result.append((name, rows))

    return result
