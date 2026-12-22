"""Минимальная запись .xlsx без сторонних библиотек (раунд 62).

Нужна для выгрузок: один лист, строка заголовков (жирная, с заливкой),
закреплённые шапка и первые столбцы, фильтр, ширины столбцов. Числа
записываются числами, текст — строками (inlineStr), поэтому значения вроде
«=1+1» остаются текстом и формулами не становятся.

Формат: набор XML-файлов в zip. Проверено чтением через openpyxl.
"""

import io
import re
import zipfile
from xml.sax.saxutils import escape

CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)

# Стили: 0 — обычный, 1 — заголовок (жирный, серая заливка, перенос, по центру)
_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<fonts count="4"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="14"/><name val="Calibri"/></font>'
    '<font><i/><sz val="10"/><color rgb="FF555555"/><name val="Calibri"/></font></fonts>'
    '<fills count="3"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill>'
    '<fill><patternFill patternType="solid"><fgColor rgb="FFE5E7EB"/>'
    '<bgColor indexed="64"/></patternFill></fill></fills>'
    '<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>'
    '<border><left style="thin"><color auto="1"/></left><right style="thin"><color auto="1"/></right>'
    '<top style="thin"><color auto="1"/></top><bottom style="thin"><color auto="1"/></bottom>'
    '<diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="8">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" '
    'applyFont="1" applyFill="1" applyAlignment="1">'
    '<alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">'
    '<alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
    '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" '
    'applyBorder="1" applyAlignment="1">'
    '<alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1">'
    '<alignment vertical="top" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1">'
    '<alignment horizontal="center" vertical="top" wrapText="1"/></xf>'
    '<xf numFmtId="0" fontId="3" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
    '</cellXfs>'
    '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
    '</styleSheet>'
)

# Символы, которых в XML 1.0 быть не может
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")

SHEET_NAME_MAX = 31
_BAD_SHEET_CHARS = re.compile(r"[\[\]:*?/\\]")


def column_letter(index):
    """0 → A, 25 → Z, 26 → AA."""
    letters = ""
    index += 1

    while index:
        index, rest = divmod(index - 1, 26)
        letters = chr(65 + rest) + letters

    return letters


def sheet_title(name):
    """Имя листа: без запрещённых знаков, не длиннее 31 символа."""
    cleaned = _BAD_SHEET_CHARS.sub(" ", str(name)).strip().strip("'")

    return (cleaned or "Лист")[:SHEET_NAME_MAX]


def _cell(ref, value, style):
    attrs = f' r="{ref}"' + (f' s="{style}"' if style else "")

    if value is None or value == "":
        return f"<c{attrs}/>" if style else ""

    if isinstance(value, bool):
        return f'<c{attrs} t="b"><v>{int(value)}</v></c>'

    if isinstance(value, (int, float)):
        return f"<c{attrs}><v>{value!r}</v></c>"

    text = escape(_BAD_XML.sub("", str(value)))

    return (
        f'<c{attrs} t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
    )


def _sheet_xml(rows, widths, freeze_rows, freeze_cols):
    width = max((len(row) for row in rows), default=1)
    last = f"{column_letter(width - 1)}{max(len(rows), 1)}"
    parts = [(
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<dimension ref="A1:{last}"/>'
    )]

    if freeze_rows or freeze_cols:
        top_left = f"{column_letter(freeze_cols)}{freeze_rows + 1}"
        pane = "bottomRight" if freeze_rows and freeze_cols else (
            "bottomLeft" if freeze_rows else "topRight"
        )
        split = (
            (f' xSplit="{freeze_cols}"' if freeze_cols else "")
            + (f' ySplit="{freeze_rows}"' if freeze_rows else "")
        )
        parts.append(
            '<sheetViews><sheetView workbookViewId="0">'
            f'<pane{split} topLeftCell="{top_left}" activePane="{pane}" '
            'state="frozen"/>'
            f'<selection pane="{pane}"/></sheetView></sheetViews>'
        )
    else:
        parts.append('<sheetViews><sheetView workbookViewId="0"/></sheetViews>')

    parts.append('<sheetFormatPr defaultRowHeight="15"/>')

    if widths:
        parts.append("<cols>")

        for index, size in enumerate(widths, start=1):
            parts.append(
                f'<col min="{index}" max="{index}" width="{size}" customWidth="1"/>'
            )

        parts.append("</cols>")

    parts.append("<sheetData>")

    for number, row in enumerate(rows, start=1):
        style = 1 if number <= freeze_rows else 0
        cells = "".join(
            _cell(f"{column_letter(col)}{number}", value, style)
            for col, value in enumerate(row)
        )
        parts.append(f'<row r="{number}">{cells}</row>')

    parts.append("</sheetData>")

    if rows and freeze_rows:
        header = f"A{freeze_rows}:{last.rstrip('0123456789')}{len(rows)}"
        parts.append(f'<autoFilter ref="{header}"/>')

    parts.append("</worksheet>")

    return "".join(parts)


def build_xlsx(rows, *, title="Лист", widths=None, freeze_rows=1,
               freeze_cols=0):
    """Байты файла .xlsx: rows — список строк (числа, текст, None).

    freeze_rows — сколько верхних строк закрепить (они же оформляются как
    заголовок и получают автофильтр); freeze_cols — сколько левых столбцов.
    widths — ширины столбцов в знаках (необязательно).
    """
    rows = [list(row) for row in rows]

    return _package(_sheet_xml(rows, widths, freeze_rows, freeze_cols), title)


def _package(sheet, title):
    """Один лист (его XML) в готовый файл .xlsx."""
    name = escape(sheet_title(title), {'"': "&quot;"})
    buffer = io.BytesIO()

    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            "</Types>",
        )
        archive.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        archive.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{name}" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>",
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>",
        )
        archive.writestr("xl/styles.xml", _STYLES)
        archive.writestr("xl/worksheets/sheet1.xml", sheet)

    return buffer.getvalue()


# Стили печатных форм (номера в cellXfs): имя → номер
FORM_STYLES = {
    "plain": 0, "title": 2, "bold": 3, "head": 4, "cell": 5, "center": 6,
    "note": 7,
}


def _form_cell(value):
    """Ячейка формы: значение или (значение, имя стиля)."""
    if isinstance(value, tuple):
        value, name = value

        return value, FORM_STYLES[name]

    return value, 0


def _form_sheet_xml(rows, widths, merges, landscape):
    width = max((len(row) for row in rows), default=1)
    last = f"{column_letter(width - 1)}{max(len(rows), 1)}"
    parts = [(
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>'
        f'<dimension ref="A1:{last}"/>'
        '<sheetViews><sheetView workbookViewId="0"/></sheetViews>'
        '<sheetFormatPr defaultRowHeight="15"/>'
    )]

    if widths:
        parts.append("<cols>")

        for index, size in enumerate(widths, start=1):
            parts.append(
                f'<col min="{index}" max="{index}" width="{size}" customWidth="1"/>'
            )

        parts.append("</cols>")

    parts.append("<sheetData>")

    for number, row in enumerate(rows, start=1):
        cells = "".join(
            _cell(f"{column_letter(col)}{number}", *_form_cell(value))
            for col, value in enumerate(row)
        )
        parts.append(f'<row r="{number}">{cells}</row>')

    parts.append("</sheetData>")

    if merges:
        parts.append(f'<mergeCells count="{len(merges)}">')
        parts.extend(f'<mergeCell ref="{ref}"/>' for ref in merges)
        parts.append("</mergeCells>")

    parts.append(
        '<pageMargins left="0.5" right="0.5" top="0.6" bottom="0.6" '
        'header="0.3" footer="0.3"/>'
        f'<pageSetup paperSize="9" orientation="{"landscape" if landscape else "portrait"}" '
        'fitToWidth="1" fitToHeight="0"/>'
        "</worksheet>"
    )

    return "".join(parts)


def build_form_xlsx(rows, *, title="Форма", widths=None, merges=(),
                    landscape=False):
    """Печатная форма: .xlsx с заголовком, таблицей и подписями.

    rows — строки; ячейка — значение или (значение, стиль), стиль из
    FORM_STYLES: title, bold, head, cell, center, note. merges — диапазоны
    для объединения («A1:F1»). Лист рассчитан на печать: по ширине страницы,
    А4, книжная или альбомная.
    """
    rows = [list(row) for row in rows]

    return _package(_form_sheet_xml(rows, widths, merges, landscape), title)
