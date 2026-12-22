"""Word-файл (.docx) из модели документа (раунд 76).

Свой маленький писатель, как и xlsx_io: python-docx в проекте нет. Файл
собирается из тех же блоков, что показываются на сайте (rich_text.parse), так
что структура отчёта в Word совпадает с сайтом. Страница А4, поля 3 / 1,5 /
2 / 2 см, шрифт Times New Roman 14, полуторный интервал — обычные требования
к отчётам в колледже.
"""

import io
import re
import zipfile
from xml.sax.saxutils import escape

from .image_info import EXTENSIONS, sniff_image
from .rich_text import Block

PAGE_W, PAGE_H = 11906, 16838
MARGIN_LEFT, MARGIN_RIGHT, MARGIN_TOP, MARGIN_BOTTOM = 1701, 850, 1134, 1134
TEXT_WIDTH = PAGE_W - MARGIN_LEFT - MARGIN_RIGHT   # твипы
MAX_IMAGE_PX = round(TEXT_WIDTH / 15)              # 1 px = 15 твипов
MAX_IMAGE_HEIGHT_PX = 880
EMU_PER_PX = 9525
FIRST_LINE = 709          # красная строка 1,25 см
LIST_STEP = 720           # отступ уровня списка
MAX_LEVEL = 8

NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'
)
XML_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")

BULLETS = ("•", "–", "▪")


def _text(value):
    return escape(_BAD_XML.sub("", value or ""))


def _attr(value):
    return escape(_BAD_XML.sub("", value or ""), {'"': "&quot;"})


# ---------------------------------------------------------------------------
# Постоянные части файла
# ---------------------------------------------------------------------------


def _styles_xml():
    font = (
        '<w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" '
        'w:cs="Times New Roman" w:eastAsia="Times New Roman"/>'
    )
    headings = ""

    for level, size in ((1, 32), (2, 30), (3, 28), (4, 28)):
        headings += (
            f'<w:style w:type="paragraph" w:styleId="Heading{level}">'
            f'<w:name w:val="heading {level}"/><w:basedOn w:val="Normal"/>'
            '<w:next w:val="Normal"/><w:qFormat/><w:pPr><w:keepNext/>'
            '<w:spacing w:before="240" w:after="120" w:line="360" '
            f'w:lineRule="auto"/><w:outlineLvl w:val="{level - 1}"/></w:pPr>'
            f'<w:rPr><w:b/><w:bCs/><w:sz w:val="{size}"/>'
            f'<w:szCs w:val="{size}"/></w:rPr></w:style>'
        )

    return (
        XML_HEAD
        + f'<w:styles {NS}><w:docDefaults><w:rPrDefault><w:rPr>{font}'
        '<w:sz w:val="28"/><w:szCs w:val="28"/>'
        '<w:lang w:val="ru-RU" w:eastAsia="ru-RU" w:bidi="ar-SA"/></w:rPr>'
        '</w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="0" '
        'w:line="360" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/><w:qFormat/></w:style>'
        + headings
        + '<w:style w:type="paragraph" w:styleId="TableText">'
        '<w:name w:val="Table Text"/><w:basedOn w:val="Normal"/><w:qFormat/>'
        '<w:pPr><w:spacing w:before="20" w:after="20" w:line="240" '
        'w:lineRule="auto"/></w:pPr><w:rPr><w:sz w:val="24"/>'
        '<w:szCs w:val="24"/></w:rPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="ListParagraph">'
        '<w:name w:val="List Paragraph"/><w:basedOn w:val="Normal"/>'
        '<w:qFormat/></w:style>'
        '<w:style w:type="character" w:default="1" '
        'w:styleId="DefaultParagraphFont"><w:name w:val="Default Paragraph '
        'Font"/><w:uiPriority w:val="1"/><w:semiHidden/></w:style>'
        '<w:style w:type="character" w:styleId="Hyperlink">'
        '<w:name w:val="Hyperlink"/><w:basedOn w:val="DefaultParagraphFont"/>'
        '<w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr>'
        '</w:style></w:styles>'
    )


def _numbering_xml(ordered_ids):
    """Нумерация: 1 — маркеры, 2 — шаблон нумерованного списка, далее пересчёты."""
    bullets = ""
    numbers = ""
    formats = ("decimal", "lowerLetter", "decimal")

    for level in range(MAX_LEVEL + 1):
        left = LIST_STEP * (level + 1)
        indent = f'<w:pPr><w:ind w:left="{left}" w:hanging="360"/></w:pPr>'
        sign = BULLETS[level % len(BULLETS)]
        bullets += (
            f'<w:lvl w:ilvl="{level}"><w:start w:val="1"/>'
            f'<w:numFmt w:val="bullet"/><w:lvlText w:val="{sign}"/>'
            f'<w:lvlJc w:val="left"/>{indent}'
            '<w:rPr><w:rFonts w:ascii="Times New Roman" w:hAnsi="Times New Roman" '
            'w:hint="default"/></w:rPr></w:lvl>'
        )
        form = formats[level % len(formats)]
        text = f"%{level + 1}" + (")" if form == "lowerLetter" else ".")
        numbers += (
            f'<w:lvl w:ilvl="{level}"><w:start w:val="1"/>'
            f'<w:numFmt w:val="{form}"/><w:lvlText w:val="{text}"/>'
            f'<w:lvlJc w:val="left"/>{indent}</w:lvl>'
        )

    nums = '<w:num w:numId="1"><w:abstractNumId w:val="1"/></w:num>'

    for num_id in ordered_ids:
        nums += (
            f'<w:num w:numId="{num_id}"><w:abstractNumId w:val="2"/>'
            '<w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/>'
            '</w:lvlOverride></w:num>'
        )

    return (
        XML_HEAD + f'<w:numbering {NS}>'
        f'<w:abstractNum w:abstractNumId="1"><w:multiLevelType w:val="hybridMultilevel"/>{bullets}</w:abstractNum>'
        f'<w:abstractNum w:abstractNumId="2"><w:multiLevelType w:val="hybridMultilevel"/>{numbers}</w:abstractNum>'
        f'{nums}</w:numbering>'
    )


CONTENT_TYPES = (
    XML_HEAD
    + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Default Extension="png" ContentType="image/png"/>'
    '<Default Extension="jpeg" ContentType="image/jpeg"/>'
    '<Default Extension="gif" ContentType="image/gif"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
    '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
    '</Types>'
)

ROOT_RELS = (
    XML_HEAD
    + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
    '</Relationships>'
)

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


# ---------------------------------------------------------------------------
# Построитель документа
# ---------------------------------------------------------------------------


class _Writer:
    def __init__(self, get_image):
        self.get_image = get_image
        self.rels = []            # (id, тип, цель, внешняя)
        self.media = {}           # src -> (имя файла в пакете, байты)
        self.media_rel = {}       # src -> rId
        self.links = {}           # href -> rId
        self.ordered = []         # numId нумерованных списков
        self.drawing_id = 0
        self.next_num = 3

    # --- связи ---------------------------------------------------------------

    def _rel(self, kind, target, external=False):
        rid = f"rId{len(self.rels) + 10}"
        self.rels.append((rid, kind, target, external))

        return rid

    def _link(self, href):
        if href not in self.links:
            self.links[href] = self._rel("hyperlink", href, True)

        return self.links[href]

    # --- текст ---------------------------------------------------------------

    def _rpr(self, run, force_bold=False):
        parts = []

        if run.href:
            parts.append('<w:rStyle w:val="Hyperlink"/>')

        if run.bold or force_bold:
            parts.append("<w:b/><w:bCs/>")

        if run.italic:
            parts.append("<w:i/><w:iCs/>")

        if run.strike:
            parts.append("<w:strike/>")

        if run.underline:
            parts.append('<w:u w:val="single"/>')

        if run.sup:
            parts.append('<w:vertAlign w:val="superscript"/>')
        elif run.sub:
            parts.append('<w:vertAlign w:val="subscript"/>')

        return f"<w:rPr>{''.join(parts)}</w:rPr>" if parts else ""

    def _image(self, run):
        found = self.get_image(run.src)
        info = sniff_image(found[0]) if found else None

        if not info:
            return '<w:r><w:rPr><w:i/></w:rPr><w:t>[картинка недоступна]</w:t></w:r>'

        data = bytes(found[0])
        mime, width, height = info

        if run.src not in self.media:
            name = f"image{len(self.media) + 1}.{EXTENSIONS[mime]}"
            self.media[run.src] = (name, data)
            self.media_rel[run.src] = self._rel("image", f"media/{name}")

        target = run.width or width
        target = min(target, MAX_IMAGE_PX)
        scale = target / width
        shown_w, shown_h = target, height * scale

        if shown_h > MAX_IMAGE_HEIGHT_PX:
            shown_w *= MAX_IMAGE_HEIGHT_PX / shown_h
            shown_h = MAX_IMAGE_HEIGHT_PX

        cx, cy = max(1, round(shown_w * EMU_PER_PX)), max(1, round(shown_h * EMU_PER_PX))
        self.drawing_id += 1
        number = self.drawing_id
        rid = self.media_rel[run.src]
        name = self.media[run.src][0]

        return (
            '<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
            f'<wp:extent cx="{cx}" cy="{cy}"/>'
            f'<wp:docPr id="{number}" name="Рисунок {number}" descr="{_attr(run.alt)}"/>'
            '<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/>'
            '</wp:cNvGraphicFramePr><a:graphic>'
            '<a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
            f'<pic:pic><pic:nvPicPr><pic:cNvPr id="{number}" name="{name}"/>'
            '<pic:cNvPicPr/></pic:nvPicPr><pic:blipFill>'
            f'<a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch>'
            '</pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/>'
            f'<a:ext cx="{cx}" cy="{cy}"/></a:xfrm><a:prstGeom prst="rect">'
            '<a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData>'
            '</a:graphic></wp:inline></w:drawing></w:r>'
        )

    def runs(self, runs, force_bold=False):
        out = []
        index = 0

        while index < len(runs):
            run = runs[index]

            if run.kind == "text" and run.href:
                group = []

                while (
                    index < len(runs) and runs[index].kind == "text"
                    and runs[index].href == run.href
                ):
                    group.append(runs[index])
                    index += 1

                inner = "".join(self._text_run(item, force_bold) for item in group)
                out.append(
                    f'<w:hyperlink r:id="{self._link(run.href)}">{inner}</w:hyperlink>'
                )

                continue

            index += 1

            if run.kind == "br":
                out.append("<w:r><w:br/></w:r>")
            elif run.kind == "img":
                out.append(self._image(run))
            else:
                out.append(self._text_run(run, force_bold))

        return "".join(out)

    def _text_run(self, run, force_bold):
        if not run.text:
            return ""

        return (
            f'<w:r>{self._rpr(run, force_bold)}'
            f'<w:t xml:space="preserve">{_text(run.text)}</w:t></w:r>'
        )

    # --- абзацы --------------------------------------------------------------

    def paragraph(self, runs, style="", align="", indent=False, num=None,
                  left=0, border=False, bold=False, before=None):
        props = ""

        if style:
            props += f'<w:pStyle w:val="{style}"/>'

        if num:
            props += (
                f'<w:numPr><w:ilvl w:val="{num[1]}"/>'
                f'<w:numId w:val="{num[0]}"/></w:numPr>'
            )

        if border:
            props += (
                '<w:pBdr><w:bottom w:val="single" w:sz="6" w:space="1" '
                'w:color="808080"/></w:pBdr>'
            )

        if before is not None:
            props += f'<w:spacing w:before="{before}"/>'

        if indent or left:
            first = f' w:firstLine="{FIRST_LINE}"' if indent else ""
            lft = f' w:left="{left}"' if left else ""
            props += f"<w:ind{lft}{first}/>"

        if align:
            jc = "both" if align == "justify" else align
            props += f'<w:jc w:val="{jc}"/>'

        if runs and all(run.kind == "br" for run in runs):
            runs = []

        body = self.runs(runs, bold)

        return f"<w:p>{f'<w:pPr>{props}</w:pPr>' if props else ''}{body}</w:p>"

    # --- блоки ---------------------------------------------------------------

    def blocks(self, blocks, left=0, level=-1, table=False):
        return "".join(self.block(b, left, level, table) for b in blocks)

    def block(self, block, left, level, table):
        style = "TableText" if table else ""

        if block.kind == "p":
            return self.paragraph(
                block.runs, style=style, align=block.align,
                indent=block.indent and not table, left=left,
            )

        if block.kind == "h":
            return self.paragraph(
                block.runs, style=f"Heading{max(1, min(4, block.level))}",
                align=block.align, left=left,
            )

        if block.kind == "hr":
            return self.paragraph([], border=True, left=left)

        if block.kind == "pagebreak":
            return '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'

        if block.kind == "quote":
            return self.blocks(block.blocks, left + LIST_STEP, level, table)

        if block.kind in ("ul", "ol"):
            return self.list(block, level + 1, table)

        if block.kind == "table":
            return self.table(block)

        return ""

    def list(self, block, level, table):
        level = min(level, MAX_LEVEL)

        if block.kind == "ul":
            num_id = 1
        else:
            num_id = self.next_num
            self.next_num += 1
            self.ordered.append(num_id)

        out = []

        for item in block.items:
            first = True

            for sub in item:
                if sub.kind in ("p", "h") and first:
                    out.append(self.paragraph(
                        sub.runs, style="ListParagraph", align=sub.align,
                        num=(num_id, level),
                    ))
                    first = False
                elif sub.kind in ("ul", "ol"):
                    out.append(self.list(sub, level + 1, table))
                    first = False
                else:
                    out.append(self.block(
                        sub, LIST_STEP * (level + 1), level, table
                    ))
                    first = False

            if first:  # пустой пункт
                out.append(self.paragraph([], style="ListParagraph",
                                          num=(num_id, level)))

        return "".join(out)

    @staticmethod
    def _skip_continued(occupied, r, col, line):
        """Пропускает столбцы, занятые ячейками сверху (rowspan)."""
        while (r, col) in occupied:
            span = occupied[(r, col)]
            line.append((col, None, span, "continue"))
            col += span

        return col

    def table(self, block):
        rows = [row for row in block.rows if row]

        if not rows:
            return ""

        placed = []     # по строкам: [(col, cell|None, colspan, merge)]
        occupied = {}
        width = 0

        for r, row in enumerate(rows):
            col = 0
            line = []

            for cell in row:
                col = self._skip_continued(occupied, r, col, line)
                rowspan = min(cell.rowspan, len(rows) - r)
                merge = "restart" if rowspan > 1 else ""
                line.append((col, cell, cell.colspan, merge))

                for extra in range(1, rowspan):
                    occupied[(r + extra, col)] = cell.colspan

                col += cell.colspan

            col = self._skip_continued(occupied, r, col, line)
            placed.append(line)
            width = max(width, col)

        width = max(1, width)
        weights = block.widths if len(block.widths) == width else [1] * width
        widths = [TEXT_WIDTH * weight // sum(weights) for weight in weights]
        grid = "".join(f'<w:gridCol w:w="{size}"/>' for size in widths)
        border = "".join(
            f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="000000"/>'
            for side in ("top", "left", "bottom", "right", "insideH", "insideV")
        )
        out = [(
            f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/>'
            f'<w:tblBorders>{border}</w:tblBorders><w:tblLayout w:type="fixed"/>'
            '<w:tblCellMar><w:left w:w="100" w:type="dxa"/>'
            '<w:right w:w="100" w:type="dxa"/></w:tblCellMar></w:tblPr>'
            f'<w:tblGrid>{grid}</w:tblGrid>'
        )]

        for line in placed:
            used = sum(span for _col, _cell, span, _merge in line)
            out.append("<w:tr>")

            for col, cell, span, merge in line:
                size = sum(widths[col:col + span])
                out.append(self._cell(cell, span, merge, size))

            if used < width:
                out.append(self._cell(None, width - used, "", sum(widths[used:])))

            out.append("</w:tr>")

        out.append("</w:tbl>")
        # после таблицы нужен абзац, иначе Word склеит соседние таблицы
        out.append(self.paragraph([], style="TableText"))

        return "".join(out)

    def _cell(self, cell, span, merge, size):
        props = f'<w:tcW w:w="{size}" w:type="dxa"/>'

        if span > 1:
            props += f'<w:gridSpan w:val="{span}"/>'

        if merge == "restart":
            props += '<w:vMerge w:val="restart"/>'
        elif merge == "continue":
            props += "<w:vMerge/>"

        body = ""

        if cell is not None and merge != "continue":
            blocks = cell.blocks

            if cell.header:
                body = "".join(self._header_block(b, cell.align) for b in blocks)
            else:
                body = "".join(self._cell_block(b, cell.align) for b in blocks)

        if not body:
            body = self.paragraph([], style="TableText")

        return f"<w:tc><w:tcPr>{props}</w:tcPr>{body}</w:tc>"

    def _cell_block(self, block, cell_align):
        if block.kind == "p" and not block.align and cell_align:
            block = Block("p", align=cell_align, runs=block.runs)

        return self.block(block, 0, -1, True)

    def _header_block(self, block, cell_align):
        if block.kind in ("p", "h"):
            return self.paragraph(
                block.runs, style="TableText", bold=True,
                align=block.align or cell_align or "center",
            )

        return self._cell_block(block, cell_align)


# ---------------------------------------------------------------------------
# Сборка файла
# ---------------------------------------------------------------------------


def build_docx(blocks, get_image=None, title="", lines=()):
    """Байты .docx.

    blocks — результат rich_text.parse; get_image(src) → (байты, тип) или
    None; title — заголовок по центру; lines — строки «Подпись: значение».
    """
    writer = _Writer(get_image or (lambda _src: None))
    head = []

    if title:
        head.append(
            '<w:p><w:pPr><w:jc w:val="center"/><w:spacing w:after="240"/></w:pPr>'
            '<w:r><w:rPr><w:b/><w:bCs/><w:sz w:val="32"/><w:szCs w:val="32"/>'
            f'</w:rPr><w:t xml:space="preserve">{_text(title)}</w:t></w:r></w:p>'
        )

    for label, value in lines:
        head.append(
            f'<w:p><w:r><w:rPr><w:b/><w:bCs/></w:rPr>'
            f'<w:t xml:space="preserve">{_text(label)}: </w:t></w:r>'
            f'<w:r><w:t xml:space="preserve">{_text(value)}</w:t></w:r></w:p>'
        )

    if head:
        head.append("<w:p/>")

    body = writer.blocks(blocks)
    section = (
        f'<w:sectPr><w:pgSz w:w="{PAGE_W}" w:h="{PAGE_H}"/>'
        f'<w:pgMar w:top="{MARGIN_TOP}" w:right="{MARGIN_RIGHT}" '
        f'w:bottom="{MARGIN_BOTTOM}" w:left="{MARGIN_LEFT}" w:header="709" '
        'w:footer="709" w:gutter="0"/></w:sectPr>'
    )
    document = (
        XML_HEAD + f'<w:document {NS}><w:body>{"".join(head)}{body}{section}'
        '</w:body></w:document>'
    )

    rels = [
        ("rId1", "styles", "styles.xml", False),
        ("rId2", "numbering", "numbering.xml", False),
    ] + writer.rels
    rel_xml = XML_HEAD + (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(
            f'<Relationship Id="{rid}" Type="{REL}{kind}" Target="{_attr(target)}"'
            + (' TargetMode="External"' if external else "") + "/>"
            for rid, kind, target, external in rels
        )
        + "</Relationships>"
    )

    buffer = io.BytesIO()

    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as package:
        package.writestr("[Content_Types].xml", CONTENT_TYPES)
        package.writestr("_rels/.rels", ROOT_RELS)
        package.writestr("word/document.xml", document)
        package.writestr("word/_rels/document.xml.rels", rel_xml)
        package.writestr("word/styles.xml", _styles_xml())
        package.writestr("word/numbering.xml", _numbering_xml(writer.ordered))

        for name, data in writer.media.values():
            package.writestr(f"word/media/{name}", data)

    return buffer.getvalue()
