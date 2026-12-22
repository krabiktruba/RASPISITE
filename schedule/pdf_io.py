"""PDF для печати: печатные формы и таблицы (раунд 84).

Библиотека — reportlab (pip install reportlab). Она нужна только для PDF:
без неё сайт работает, а кнопки PDF отвечают понятным сообщением
(см. available()). Шрифт DejaVu Sans лежит в schedule/fonts: он есть на любом
компьютере, умеет кириллицу и казахские буквы (Ә Ғ Қ Ң Ө Ұ Ү Һ І).

Формы описываются так же, как для xlsx_io.build_form_xlsx: строки, в ячейке
значение или (значение, стиль), объединения вида «A1:E1». Поэтому одна и та
же функция sheet_rows даёт и Excel, и PDF.
"""

import io
import os
import re
from datetime import date
from xml.sax.saxutils import escape

try:  # pragma: no cover - наличие пакета зависит от компьютера
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.pagesizes import landscape as landscape_of
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    HAVE_REPORTLAB = True
except ImportError:  # pragma: no cover
    HAVE_REPORTLAB = False

CONTENT_TYPE = "application/pdf"
NEED_REPORTLAB = "Для PDF нужен пакет reportlab: pip install reportlab"

FONT = "RaspiSans"
FONT_BOLD = "RaspiSans-Bold"
FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")

_CELL = re.compile(r"^([A-Z]+)(\d+)$")
_registered = False


def available():
    return HAVE_REPORTLAB


def _register_fonts():
    global _registered

    if _registered:
        return

    pdfmetrics.registerFont(
        TTFont(FONT, os.path.join(FONT_DIR, "DejaVuSans.ttf"))
    )
    pdfmetrics.registerFont(
        TTFont(FONT_BOLD, os.path.join(FONT_DIR, "DejaVuSans-Bold.ttf"))
    )
    pdfmetrics.registerFontFamily(
        FONT, normal=FONT, bold=FONT_BOLD, italic=FONT, boldItalic=FONT_BOLD
    )
    _registered = True


def _column_index(letters):
    index = 0

    for char in letters:
        index = index * 26 + (ord(char) - 64)

    return index - 1


def _span(ref):
    """«A3:E3» → ((0, 2), (4, 2)) для TableStyle (колонка, строка с нуля)."""
    first, last = ref.split(":")
    a = _CELL.match(first)
    b = _CELL.match(last)

    return (
        (_column_index(a.group(1)), int(a.group(2)) - 1),
        (_column_index(b.group(1)), int(b.group(2)) - 1),
    )


def _text(value):
    if value is None:
        return ""

    if isinstance(value, float) and value.is_integer():
        value = int(value)

    return escape(str(value)).replace("\n", "<br/>")


def _footer(title):
    stamp = date.today().strftime("%d.%m.%Y")

    def draw(canvas, doc):
        canvas.saveState()
        canvas.setFont(FONT, 7)
        canvas.setFillColor(colors.HexColor("#6b7280"))
        width, _ = doc.pagesize
        canvas.drawString(doc.leftMargin, 8 * mm, f"RASPISITE · {title} · {stamp}")
        canvas.drawRightString(
            width - doc.rightMargin, 8 * mm, f"{canvas.getPageNumber()}"
        )
        canvas.restoreState()

    return draw


def _document(buffer, title, landscape, margin=12):
    size = landscape_of(A4) if landscape else A4

    return SimpleDocTemplate(
        buffer, pagesize=size, title=title, author="RASPISITE",
        leftMargin=margin * mm, rightMargin=margin * mm,
        topMargin=margin * mm, bottomMargin=15 * mm,
    )


def _style(name, **kwargs):
    base = {"fontName": FONT, "fontSize": 9, "leading": 11.5}
    base.update(kwargs)

    return ParagraphStyle(name, **base)


# ---------------------------------------------------------------------------
# Печатные формы (как build_form_xlsx)
# ---------------------------------------------------------------------------

def _form_styles(font_size):
    leading = font_size * 1.3

    return {
        "title": _style("t", fontName=FONT_BOLD, fontSize=font_size + 4,
                        leading=leading + 5, alignment=TA_CENTER),
        "bold": _style("b", fontName=FONT_BOLD, fontSize=font_size,
                       leading=leading),
        "plain": _style("p", fontSize=font_size, leading=leading),
        "note": _style("n", fontSize=font_size - 1, leading=leading,
                       textColor=colors.HexColor("#4b5563")),
        "head": _style("h", fontName=FONT_BOLD, fontSize=font_size,
                       leading=leading, alignment=TA_CENTER),
        "cell": _style("c", fontSize=font_size, leading=leading,
                       alignment=TA_LEFT),
        "center": _style("m", fontSize=font_size, leading=leading,
                         alignment=TA_CENTER),
    }


def build_form_pdf(rows, *, title="Форма", widths=None, merges=(),
                   landscape=False, font_size=9):
    """Байты PDF печатной формы (А4, книжная или альбомная).

    rows — как для build_form_xlsx; widths — относительные ширины колонок
    (в тех же «символах», что в Excel); merges — «A1:E1». Строка таблицы,
    все ячейки которой «head», повторяется на каждой странице.
    """
    if not HAVE_REPORTLAB:
        raise RuntimeError(NEED_REPORTLAB)

    _register_fonts()
    rows = [list(row) for row in rows] or [[]]
    columns = max(max(len(row) for row in rows), 1)
    styles = _form_styles(font_size)
    buffer = io.BytesIO()
    doc = _document(buffer, title, landscape)
    available_width = doc.width
    weights = list(widths or [])[:columns]
    weights += [10] * (columns - len(weights))
    total = float(sum(weights)) or 1.0
    col_widths = [available_width * weight / total for weight in weights]

    data = []
    commands = [
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 1.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
    ]
    repeat = 0

    for number, row in enumerate(rows):
        cells = []

        for column in range(columns):
            value = row[column] if column < len(row) else ""
            style_name = "plain"

            if isinstance(value, tuple):
                value, style_name = value

            style_name = style_name if style_name in styles else "plain"
            cells.append(Paragraph(_text(value), styles[style_name]))

            if style_name in ("head", "cell", "center") and column < len(row):
                cell = (column, number)
                commands.append(("BOX", cell, cell, 0.5, colors.black))

                if style_name == "head":
                    commands.append(
                        ("BACKGROUND", cell, cell, colors.HexColor("#e5e7eb"))
                    )

        heads = [
            isinstance(value, tuple) and value[1] == "head" for value in row
        ]

        if row and all(heads) and not repeat:
            repeat = number + 1

        data.append(cells)

    for ref in merges:
        start, end = _span(ref)
        commands.append(("SPAN", start, end))

    table = Table(data, colWidths=col_widths, repeatRows=repeat)
    table.setStyle(TableStyle(commands))
    doc.build(
        [table], onFirstPage=_footer(title), onLaterPages=_footer(title)
    )

    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Большая таблица (журнал): столбцы делятся на листы, первые повторяются
# ---------------------------------------------------------------------------

def _column_sizes(header, body, first_columns, font_size):
    sizes = []

    for index, title in enumerate(header):
        longest = stringWidth(str(title), FONT_BOLD, font_size)

        for row in body:
            if index < len(row):
                longest = max(longest, stringWidth(str(row[index]), FONT, font_size))

        limit = 62 * mm if index < first_columns else 30 * mm
        sizes.append(min(longest + 8, limit))

    return sizes


def _chunks(sizes, first_columns, width):
    """Номера столбцов по листам: первые first_columns есть на каждом листе."""
    fixed = list(range(min(first_columns, len(sizes))))
    fixed_width = sum(sizes[i] for i in fixed)
    pages = []
    current = []
    used = fixed_width

    for index in range(len(fixed), len(sizes)):
        if current and used + sizes[index] > width:
            pages.append(fixed + current)
            current, used = [], fixed_width

        current.append(index)
        used += sizes[index]

    if current or not pages:
        pages.append(fixed + current)

    return pages


def build_grid_pdf(header, body, *, title, subtitle="", first_columns=2,
                   font_size=7.5, landscape=True):
    """Байты PDF широкой таблицы (журнал): А4 альбомная, шапка на каждой
    странице, а столбцы, не поместившиеся в ширину, идут отдельными листами
    (первые first_columns — студент и группа — повторяются)."""
    if not HAVE_REPORTLAB:
        raise RuntimeError(NEED_REPORTLAB)

    _register_fonts()
    buffer = io.BytesIO()
    doc = _document(buffer, title, landscape, margin=10)
    sizes = _column_sizes(header, body, first_columns, font_size)
    leading = font_size * 1.25
    head_style = _style("gh", fontName=FONT_BOLD, fontSize=font_size,
                        leading=leading, alignment=TA_CENTER)
    cell_style = _style("gc", fontSize=font_size, leading=leading)
    center_style = _style("gm", fontSize=font_size, leading=leading,
                          alignment=TA_CENTER)
    title_style = _style("gt", fontName=FONT_BOLD, fontSize=12, leading=15)
    sub_style = _style("gs", fontSize=8, leading=10,
                       textColor=colors.HexColor("#4b5563"))
    story = []
    pages = _chunks(sizes, first_columns, doc.width)

    for page_number, columns in enumerate(pages):
        if page_number:
            from reportlab.platypus import PageBreak

            story.append(PageBreak())

        story.append(Paragraph(_text(title), title_style))

        if subtitle:
            story.append(Paragraph(_text(subtitle), sub_style))

        if len(pages) > 1:
            story.append(Paragraph(
                f"Часть {page_number + 1} из {len(pages)}", sub_style
            ))

        story.append(Spacer(1, 3 * mm))
        data = [[Paragraph(_text(header[i]), head_style) for i in columns]]

        for row in body:
            data.append([
                Paragraph(
                    _text(row[i] if i < len(row) else ""),
                    cell_style if i < first_columns else center_style,
                )
                for i in columns
            ])

        widths = [sizes[i] for i in columns]
        scale = min(1.0, doc.width / sum(widths))
        widths = [w * scale for w in widths]
        table = Table(data, colWidths=widths, repeatRows=1)
        table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#9ca3af")),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#dbe4f7")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 2.5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 2.5),
            ("TOPPADDING", (0, 0), (-1, -1), 1.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1),
             [colors.white, colors.HexColor("#f6f8fc")]),
        ]))
        story.append(table)

    doc.build(story, onFirstPage=_footer(title), onLaterPages=_footer(title))

    return buffer.getvalue()
