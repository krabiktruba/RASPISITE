"""Чтение таблиц из PDF (раунд 80).

Нужен пакет pdfplumber (pip install pdfplumber; чистый Python, работает на
этом же компьютере). Без него PDF не читается, и сайт говорит, что ставить.

* страница с текстом: таблицы ищутся по линиям сетки, а если линий нет —
  по выравниванию текста (менее надёжно: в предпросмотре видно, что вышло);
* таблица, продолжающаяся на следующей странице с тем же числом столбцов,
  склеивается, повторенная шапка пропускается;
* страница без текста (скан) читается как фотография через Scanner;
* ограничения: не больше MAX_PAGES страниц, пароль и повреждение — понятная
  ошибка.

Модуль не зависит от Django.
"""

import io

from .ocr_read import ScanError

MAX_PAGES = 40
RENDER_DPI = 200
MIN_TEXT_ROWS = 3


class PdfError(Exception):
    """PDF прочитать нельзя (текст понятен человеку)."""


def _pdfplumber():
    try:
        import pdfplumber
    except ImportError:
        raise PdfError(
            "для чтения PDF нужен пакет pdfplumber: pip install pdfplumber"
        ) from None

    return pdfplumber


def _clean(table):
    return [
        [("" if cell is None else str(cell)) for cell in row]
        for row in table
    ]


def _page_tables(page):
    """Таблицы страницы: по линиям, иначе по выравниванию текста."""
    found = [_clean(t) for t in page.extract_tables() if t]
    found = [t for t in found if any(any(cell for cell in row) for row in t)]

    if found:
        return found

    guessed = page.extract_tables({
        "vertical_strategy": "text", "horizontal_strategy": "text",
    })
    result = []

    for table in guessed:
        rows = _clean(table)
        width = max((len(row) for row in rows), default=0)

        if len(rows) >= MIN_TEXT_ROWS and width >= 2 and any(
            any(cell for cell in row) for row in rows
        ):
            result.append(rows)

    return result


def _page_png(page):
    image = page.to_image(resolution=RENDER_DPI).original
    out = io.BytesIO()
    image.convert("L").save(out, format="PNG")

    return out.getvalue()


def _glue(tables):
    """Склеивает продолжения таблиц: [(страница, строки)] -> [строки]."""
    result = []
    last_page = None

    for page_number, rows in tables:
        width = max((len(row) for row in rows), default=0)

        if (
            result and last_page == page_number - 1
            and max((len(row) for row in result[-1]), default=0) == width
        ):
            body = rows[1:] if rows and rows[0] == result[-1][0] else rows
            result[-1].extend(body)
        else:
            result.append(list(rows))

        last_page = page_number

    return result


def read_pdf(raw, filename="", scanner=None):
    """(таблицы [(название, строки, пометка)], проблемы [текст])."""
    plumber = _pdfplumber()

    try:
        pdf = plumber.open(io.BytesIO(raw))
    except Exception:  # noqa: BLE001 - у pdfplumber много видов ошибок
        raise PdfError("PDF повреждён или защищён паролем") from None

    tables = []
    scans = []
    problems = []

    with pdf:
        if len(pdf.pages) > MAX_PAGES:
            raise PdfError(
                f"в PDF больше {MAX_PAGES} страниц: разбейте файл на части"
            )

        for number, page in enumerate(pdf.pages, start=1):
            try:
                if not page.chars:
                    if scanner is None:
                        problems.append(
                            f"страница {number} — скан, чтение сканов не настроено"
                        )
                        continue

                    scans.append((number, _page_png(page)))
                    continue

                for rows in _page_tables(page):
                    tables.append((number, rows))
            except PdfError:
                raise
            except Exception:  # noqa: BLE001
                problems.append(f"страница {number}: не удалось прочитать")

    result = [
        ("", rows, "") for rows in _glue(tables)
    ]

    for number, png in scans:
        try:
            for title, rows, note in scanner.read_image(
                f"{filename} стр. {number}", png
            ):
                result.append((title or f"стр. {number}", rows, note))
        except ScanError as exc:
            problems.append(f"страница {number}: {exc}")

    if not result and not problems:
        problems.append("в PDF не найдено таблиц")

    return result, problems
