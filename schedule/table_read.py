"""Чтение загруженных файлов в «сырые» таблицы (раунд 78).

Принимаются CSV (любая из кодировок UTF-8, UTF-16, Windows-1251 и любой из
разделителей «;» «,» табуляция «|»), книги Excel (.xlsx, каждый видимый лист —
отдельная таблица), документы Word (.docx, каждая таблица — отдельная),
PDF (текстовые и сканы), фотографии (JPG, PNG, TIFF, BMP, WEBP) и ZIP с
такими файлами. Сюда не входит понимание того, что в таблице лежит: это
делает import_map. Чтение Word, PDF и фото — раунд 80 (docx_read, pdf_read,
scan_read).

Результат — список Table(source, name, rows), где rows — список строк, а
каждая строка — список текстов. Номера строк сохраняются как в исходном
файле (Table.first_line), чтобы в ошибках можно было назвать строку так же,
как её видит человек в Excel. Модуль не зависит от Django.
"""

import csv
import io
import zipfile
from collections import namedtuple

from . import ocr_read
from .docx_read import DocxError, is_docx, read_docx
from .pdf_read import PdfError, read_pdf
from .xlsx_read import XlsxError, read_xlsx

MAX_ZIP_ENTRIES = 40
MAX_ZIP_UNPACKED = 150 * 1024 * 1024
MAX_TABLE_ROWS = 200_000

FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r")

# Строки в начале файла, на которых определяются кодировка и разделитель
_SNIFF_LINES = 20

CSV_EXTENSIONS = (".csv", ".txt", ".tsv")
XLSX_EXTENSIONS = (".xlsx", ".xlsm")
DOCX_EXTENSIONS = (".docx", ".docm")
PDF_EXTENSIONS = (".pdf",)
IMAGE_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp", ".heic", ".heif",
)
OLD_WORD_EXTENSIONS = (".doc", ".rtf", ".odt")

# rows — строки таблицы без пустых; lines[i] — номер строки rows[i] в файле
# (как её видит человек в Excel), чтобы ошибки называли настоящую строку
Table = namedtuple("Table", "source name rows lines")


class UploadProblem(Exception):
    """Файл целиком прочитать нельзя (текст для человека)."""


def clean_cell(value):
    """Текст ячейки: без неразрывных и невидимых пробелов, без лишних
    пробелов по краям и внутри; апостроф, который экспорт ставит перед
    «формулой», снимается."""
    text = str(value if value is not None else "")
    text = text.replace("\xa0", " ").replace("\u200b", "").replace("\ufeff", "")
    text = text.replace("\u2009", " ").replace("\u202f", " ")
    text = " ".join(text.split())

    if text.startswith("'") and text[1:].startswith(FORMULA_CHARS):
        text = text[1:]

    return text


def _trim(rows):
    """Убирает пустые строки и пустые столбцы справа и слева.

    Возвращает (строки, номера строк в файле, начиная с 1).
    """
    kept = []
    lines = []

    for number, row in enumerate(rows, start=1):
        cells = [clean_cell(cell) for cell in row]

        if any(cells):
            kept.append(cells)
            lines.append(number)

    if not kept:
        return [], []

    width = max(len(row) for row in kept)
    kept = [row + [""] * (width - len(row)) for row in kept]

    used = [
        index for index in range(width) if any(row[index] for row in kept)
    ]

    return [[row[index] for index in used] for row in kept], lines


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------

def decode_text(raw):
    """Байты -> текст. UTF-8 (с BOM или без), UTF-16 (по BOM), Windows-1251."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            pass

    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue

    raise UploadProblem(
        "не удалось прочитать файл: нужна кодировка UTF-8 или Windows-1251"
    )


def sniff_delimiter(text):
    """Разделитель по первым строкам: тот, что даёт одинаковое число
    столбцов (больше одного) в большинстве строк. При равенстве — «;»."""
    lines = [line for line in text.splitlines() if line.strip()][:_SNIFF_LINES]
    best, best_key = ";", (0, 0)

    for delimiter in (";", "\t", ",", "|"):
        counts = [len(row) for row in csv.reader(lines, delimiter=delimiter)]

        if not counts:
            continue

        common = max(set(counts), key=counts.count)

        if common < 2:
            continue

        key = (counts.count(common), common)

        if key > best_key:
            best, best_key = delimiter, key

    return best


def read_csv_text(text):
    delimiter = sniff_delimiter(text)

    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    except csv.Error as exc:
        raise UploadProblem(f"файл не похож на CSV ({exc})") from None

    return rows


# ---------------------------------------------------------------------------
# Файлы
# ---------------------------------------------------------------------------

def _stem(filename):
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]

    return name.rsplit(".", 1)[0] if "." in name else name


def _extension(filename):
    name = filename.lower()

    return name[name.rfind("."):] if "." in name else ""


def _table(source, name, rows):
    cleaned, lines = _trim(rows)

    if not cleaned:
        return None

    if len(cleaned) > MAX_TABLE_ROWS:
        raise UploadProblem(f"в таблице больше {MAX_TABLE_ROWS} строк")

    return Table(source, name, cleaned, lines)


def _from_items(filename, stem, items):
    """Таблицы из [(название, строки, пометка)] (Word, PDF, фото)."""
    tables = []
    many = len(items) > 1

    for number, (title, rows, note) in enumerate(items, start=1):
        if title:
            name = f"{stem} / {title}"
        elif many:
            name = f"{stem} / таблица {number}"
        else:
            name = stem

        source = f"{filename} ({note})" if note else filename
        table = _table(source, name, rows)

        if table:
            tables.append(table)

    return tables


def _read_docx_file(filename, raw):
    try:
        found = read_docx(raw)
    except DocxError as exc:
        raise UploadProblem(str(exc)) from None

    if not found:
        raise UploadProblem(
            "в документе Word нет таблиц (читаются только таблицы)"
        )

    return _from_items(
        filename, _stem(filename), [(title, rows, "") for title, rows in found]
    )


def _read_pdf_file(filename, raw, scanner, problems):
    try:
        items, found_problems = read_pdf(raw, filename, scanner)
    except PdfError as exc:
        raise UploadProblem(str(exc)) from None

    if problems is not None:
        problems.extend(found_problems)
    elif not items:
        raise UploadProblem("; ".join(found_problems) or "нет таблиц")

    return _from_items(filename, _stem(filename), items)


def _read_image_file(filename, raw, scanner):
    if scanner is None:
        raise UploadProblem(
            "чтение фотографий здесь не настроено: сохраните таблицу как "
            ".xlsx или .csv"
        )

    try:
        items = scanner.read_image(filename, raw)
    except ocr_read.ScanError as exc:
        raise UploadProblem(str(exc)) from None

    return _from_items(filename, _stem(filename), items)


def read_one(filename, raw, scanner=None, problems=None):
    """Таблицы одного файла. UploadProblem — файл не читается.

    scanner — чтение фото и сканов (scan_read.Scanner) или None; problems —
    список, куда складываются неполные неудачи (одна страница PDF не
    прочиталась, а остальные да).
    """
    extension = _extension(filename)
    stem = _stem(filename)

    if extension in DOCX_EXTENSIONS or (
        extension not in XLSX_EXTENSIONS + CSV_EXTENSIONS + (".zip",)
        and is_docx(raw)
    ):
        return _read_docx_file(filename, raw)

    if extension in PDF_EXTENSIONS or raw[:5] == b"%PDF-":
        return _read_pdf_file(filename, raw, scanner, problems)

    if (
        extension in IMAGE_EXTENSIONS or ocr_read.image_kind(raw)
        or ocr_read.is_heic(raw)
    ) and extension not in CSV_EXTENSIONS:
        return _read_image_file(filename, raw, scanner)

    if extension in XLSX_EXTENSIONS or (
        raw[:2] == b"PK" and extension not in CSV_EXTENSIONS
        and extension != ".zip"
    ):
        try:
            sheets = read_xlsx(raw)
        except XlsxError as exc:
            raise UploadProblem(str(exc)) from None

        tables = []

        for sheet_name, rows in sheets:
            name = stem if len(sheets) == 1 else f"{stem} / {sheet_name}"
            table = _table(filename, name, rows)

            if table:
                tables.append(table)

        return tables

    if extension in OLD_WORD_EXTENSIONS or raw[:4] == b"\xd0\xcf\x11\xe0" and (
        extension == ".doc"
    ):
        raise UploadProblem(
            "старые форматы Word (.doc, .rtf, .odt) не читаются: "
            "сохраните документ как .docx"
        )

    if extension == ".xls" or raw[:4] == b"\xd0\xcf\x11\xe0":
        raise UploadProblem(
            "это старый формат Excel (.xls): сохраните файл как .xlsx или .csv"
        )

    if extension not in CSV_EXTENSIONS and extension:
        raise UploadProblem(
            f"тип файла «{extension}» не читается (нужен .xlsx, .csv или .zip)"
        )

    table = _table(filename, stem, read_csv_text(decode_text(raw)))

    return [table] if table else []


def _read_zip(filename, raw, scanner=None):
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise UploadProblem("ZIP-архив повреждён") from None

    tables = []
    problems = []

    with archive:
        entries = [
            info for info in archive.infolist()
            if not info.is_dir()
            and not info.filename.startswith("__MACOSX/")
            and not info.filename.rsplit("/", 1)[-1].startswith((".", "~$"))
        ]

        if len(entries) > MAX_ZIP_ENTRIES:
            raise UploadProblem(
                f"в архиве больше {MAX_ZIP_ENTRIES} файлов"
            )

        if sum(info.file_size for info in entries) > MAX_ZIP_UNPACKED:
            raise UploadProblem("архив слишком велик после распаковки")

        for info in entries:
            inner = info.filename

            if _extension(inner) == ".zip":
                problems.append(f"{inner}: архив внутри архива не читается")
                continue

            try:
                with archive.open(info) as handle:
                    data = handle.read(MAX_ZIP_UNPACKED + 1)

                if len(data) > MAX_ZIP_UNPACKED:
                    raise UploadProblem("файл слишком велик после распаковки")

                inner_problems = []
                found = read_one(inner, data, scanner, inner_problems)
                problems.extend(f"{inner}: {text}" for text in inner_problems)

            except UploadProblem as exc:
                problems.append(f"{inner}: {exc}")
                continue

            for table in found:
                tables.append(table._replace(
                    source=f"{filename} / {inner}",
                    name=table.name,
                ))

    return tables, problems


def read_files(files, scanner=None):
    """files — [(имя файла, байты)]. Возвращает (таблицы, проблемы).

    scanner — чтение фото и сканов (scan_read.Scanner); без него картинки и
    сканы PDF не читаются.

    Проблемы — строки вида «имя: что не так»; остальные файлы читаются дальше.
    """
    tables = []
    problems = []

    for filename, raw in files:
        if not raw:
            problems.append(f"{filename}: файл пустой")
            continue

        try:
            if _extension(filename) == ".zip":
                found, inner_problems = _read_zip(filename, raw, scanner)
                problems.extend(f"{filename} → {text}" for text in inner_problems)
            else:
                found_problems = []
                found = read_one(filename, raw, scanner, found_problems)
                problems.extend(f"{filename}: {text}" for text in found_problems)

                if not found and not found_problems:
                    problems.append(f"{filename}: в файле нет данных")

        except UploadProblem as exc:
            problems.append(f"{filename}: {exc}")
            continue

        tables.extend(found)

    return tables, problems


# ---------------------------------------------------------------------------
# Хранение между шагами (JSON)
# ---------------------------------------------------------------------------

def tables_to_json(tables):
    return [
        {
            "source": table.source, "name": table.name,
            "rows": table.rows, "lines": table.lines,
        }
        for table in tables
    ]


def tables_from_json(data):
    return [
        Table(
            item["source"], item["name"], item["rows"],
            item.get("lines") or list(range(1, len(item["rows"]) + 1)),
        )
        for item in data
    ]


def column_label(index):
    """0 -> A, 27 -> AB: так столбцы подписаны в Excel."""
    letters = ""
    index += 1

    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters

    return letters
