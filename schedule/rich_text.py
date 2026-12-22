"""Мини-Word для отчёта о практике: чистка HTML и модель документа (раунд 76).

Текст отчёта приходит из редактора в браузере, в том числе скопированный из
Word. Любой HTML разбирается в маленькую модель документа (абзацы,
заголовки, списки, таблицы, цитаты, картинки) и собирается обратно уже
«чистым». Так в базе лежит только безопасная разметка из белого списка, а
Word-файл строится из той же модели, поэтому отчёт на сайте и в Word
совпадает по структуре.

Что переносится: абзацы и разрывы строк, выравнивание, красная строка,
заголовки 1–4, жирный, курсив, подчёркнутый, зачёркнутый, верхний и нижний
индекс, ссылки, маркированные и нумерованные списки (в том числе «поддельные»
списки Word с вложенностью), таблицы с объединением ячеек, цитаты, линия,
картинки. Не переносятся: шрифты, размеры, цвета, заливка, колонтитулы,
сноски, поля страницы.

Модуль не зависит от Django: его можно проверять отдельно.
"""

import re
from dataclasses import dataclass, field
from html import escape
from html.parser import HTMLParser

IMAGE_URL = "/practice/image/{}/"
IMAGE_RE = re.compile(r"^/practice/image/(\d+)/$")

MAX_DEPTH = 40
MAX_HEADING = 4
MAX_SPAN = 50
MAX_HREF = 500
MAX_IMAGE_WIDTH = 2000
MIN_IMAGE_WIDTH = 8

ALIGNS = {"left": "", "start": "", "center": "center", "right": "right",
          "end": "right", "justify": "justify"}

# Теги, содержимое которых не нужно вовсе
SKIP_TAGS = {
    "script", "style", "head", "title", "xml", "template", "iframe", "object",
    "embed", "svg", "math", "noscript", "textarea", "select", "button",
    "form", "audio", "video", "canvas", "applet", "frameset", "map",
}
VOID_TAGS = {"br", "img", "hr", "meta", "link", "input", "area", "base",
             "col", "wbr", "source", "track", "param", "embed"}
INLINE_FLAGS = {
    "b": "bold", "strong": "bold",
    "i": "italic", "em": "italic", "cite": "italic", "dfn": "italic",
    "u": "underline", "ins": "underline",
    "s": "strike", "strike": "strike", "del": "strike",
    "sup": "sup", "sub": "sub",
}
CONTAINER_TAGS = {"li", "td", "th", "blockquote", "div", "table", "tr",
                  "ul", "ol", "tbody", "thead", "tfoot", "center"}
# До какого тега ищется открытый элемент для конечного тега
DEFAULT_BARRIER = {"td", "th", "li", "blockquote", "table"}
END_BARRIERS = {
    "td": {"table"}, "th": {"table"}, "tr": {"table"}, "table": set(),
    "ul": {"td", "th", "table"}, "ol": {"td", "th", "table"},
    "li": {"ul", "ol", "td", "th", "table"},
    "blockquote": {"td", "th", "table"},
}
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 4, "h6": 4}

_SPACES = re.compile(r"[ \t\r\n\f]+")
_LEVEL = re.compile(r"level\s*(\d+)", re.IGNORECASE)
_NUMBERED = re.compile(r"^\s*[\(\[]?([0-9]+|[A-Za-zА-Яа-я])[.)]")
_LENGTH = re.compile(r"^\s*(-?[0-9]*\.?[0-9]+)\s*(pt|px|cm|mm|in|em|rem)?\s*$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Модель документа
# ---------------------------------------------------------------------------


@dataclass
class Run:
    """Кусок абзаца: текст, разрыв строки или картинка."""

    kind: str = "text"  # text | br | img
    text: str = ""
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False
    sup: bool = False
    sub: bool = False
    href: str = ""
    src: str = ""
    width: int = 0
    alt: str = ""

    def style(self):
        return (self.bold, self.italic, self.underline, self.strike,
                self.sup, self.sub, self.href)


@dataclass
class Cell:
    colspan: int = 1
    rowspan: int = 1
    header: bool = False
    align: str = ""
    blocks: list = field(default_factory=list)


@dataclass
class Block:
    """Блок: p, h, ul, ol, table, quote или hr (для Word ещё pagebreak)."""

    kind: str
    level: int = 0
    align: str = ""
    indent: bool = False
    runs: list = field(default_factory=list)
    items: list = field(default_factory=list)   # ul/ol: список списков блоков
    rows: list = field(default_factory=list)    # table: список списков Cell
    blocks: list = field(default_factory=list)  # quote
    widths: list = field(default_factory=list)  # table: доли ширины столбцов
    # признаки «поддельного» списка Word, пока абзацы не сгруппированы
    word_level: int = 0
    word_ordered: bool = False


# ---------------------------------------------------------------------------
# Мелкие разборы
# ---------------------------------------------------------------------------


def _style(attrs):
    result = {}

    for part in (attrs.get("style") or "").split(";"):
        if ":" not in part:
            continue

        key, _sep, value = part.partition(":")
        result[key.strip().lower()] = value.strip().lower()

    return result


def _align(attrs, style):
    raw = style.get("text-align") or (attrs.get("align") or "").lower()

    return ALIGNS.get(raw.strip(), "")


def _length_px(value):
    """Длина CSS в пикселях (96 dpi) или None."""
    found = _LENGTH.match(value or "")

    if not found:
        return None

    number = float(found.group(1))
    unit = (found.group(2) or "px").lower()
    factor = {"px": 1, "pt": 4 / 3, "cm": 96 / 2.54, "mm": 96 / 25.4,
              "in": 96, "em": 16, "rem": 16}[unit]

    return number * factor


def _indent(style):
    value = _length_px(style.get("text-indent"))

    return bool(value and value > 0)


def _int(value, low, high, default):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return default

    return max(low, min(high, number))


def clean_href(value):
    """Адрес ссылки: только http, https и mailto."""
    value = re.sub(r"[\x00-\x20\x7f]+", "", value or "")

    if not value or len(value) > MAX_HREF:
        return ""

    if re.match(r"^(https?://|mailto:)", value, re.IGNORECASE):
        return value

    return ""


def image_id_of(src):
    """Номер картинки из адреса /practice/image/<id>/ или None."""
    found = IMAGE_RE.match(src or "")

    return int(found.group(1)) if found else None


def default_image_handler(src):
    """Без базы данных остаются только свои картинки сайта."""
    return src if image_id_of(src) is not None else None


# ---------------------------------------------------------------------------
# Разбор HTML
# ---------------------------------------------------------------------------


class _Frame:
    """Контейнер блоков: корень, пункт списка, ячейка, цитата."""

    def __init__(self, blocks):
        self.blocks = blocks
        self.cur = None  # открытый абзац


class _Entry:
    """Открытый элемент: тег, вид и что с ним связано."""

    def __init__(self, tag, kind, **data):
        self.tag = tag
        self.kind = kind  # inline | block | container | div | list | table | row
        self.data = data


class _Builder(HTMLParser):
    def __init__(self, image_handler):
        super().__init__(convert_charrefs=True)
        self.image_handler = image_handler or default_image_handler
        self.root = []
        self.frames = [_Frame(self.root)]
        self.open = []
        self.skip = None          # имя пропускаемого тега
        self.skip_depth = 0
        self.marker = None        # текст «поддельного» маркера Word
        self.word_block = None    # абзац со списком Word, ждущий маркер
        self._flags = None

    # --- служебное ---------------------------------------------------------

    @property
    def frame(self):
        return self.frames[-1]

    def _flag_state(self):
        if self._flags is None:
            state = {"bold": False, "italic": False, "underline": False,
                     "strike": False, "sup": False, "sub": False, "href": ""}

            for entry in self.open:
                if entry.kind == "inline":
                    for key, value in entry.data["flags"].items():
                        state[key] = value

            self._flags = state

        return self._flags

    def _div_align(self):
        for entry in reversed(self.open):
            if entry.kind == "div" and entry.data.get("align"):
                return entry.data["align"]

            if entry.kind in ("container", "table", "row", "list"):
                break

        return ""

    def _div_indent(self):
        for entry in reversed(self.open):
            if entry.kind == "div" and entry.data.get("indent"):
                return True

            if entry.kind in ("container", "table", "row", "list"):
                break

        return False

    def _pop_to(self, index):
        """Закрывает открытые элементы начиная с index до конца стека."""
        while len(self.open) > index:
            entry = self.open.pop()
            self._close(entry)

    def _close(self, entry):
        if entry.kind == "inline":
            self._flags = None
        elif entry.kind in ("block", "div"):
            self.frame.cur = None
        elif entry.kind == "container":
            self._pop_frame()
        elif entry.kind == "list":
            self.frame.cur = None

    def _pop_frame(self):
        frame = self.frames.pop()
        frame.blocks[:] = group_word_lists(frame.blocks)
        self.frame.cur = None

    def _find(self, tags, barrier=()):
        """Индекс ближайшего сверху открытого элемента из tags."""
        for index in range(len(self.open) - 1, -1, -1):
            tag = self.open[index].tag

            if tag in tags:
                return index

            if tag in barrier:
                return None

        return None

    def _close_paragraph(self):
        """Закрывает открытый абзац (явный или неявный) текущего контейнера."""
        for index in range(len(self.open) - 1, -1, -1):
            entry = self.open[index]

            if entry.kind == "block":
                self._pop_to(index)
                break

            if entry.kind in ("container", "table", "row", "list", "div"):
                break

        self.frame.cur = None

    def _new_block(self, block):
        self.frame.blocks.append(block)

        return block

    def _paragraph(self):
        """Абзац, в который можно добавлять текст (создаётся неявно)."""
        frame = self.frame

        if frame.cur is None:
            frame.cur = self._new_block(Block(
                "p", align=self._div_align(), indent=self._div_indent()
            ))

        return frame.cur

    def _add_run(self, run):
        self._paragraph().runs.append(run)

    # --- начало тега ---------------------------------------------------------

    def handle_starttag(self, tag, attrs):
        attrs = {key.lower(): (value or "") for key, value in attrs}

        if self.skip:
            if tag == self.skip:
                self.skip_depth += 1

            return

        if tag in SKIP_TAGS:
            if tag not in VOID_TAGS:
                self.skip, self.skip_depth = tag, 1

            return

        if len(self.open) >= MAX_DEPTH and tag not in VOID_TAGS:
            return

        style = _style(attrs)

        if tag in HEADINGS or tag == "p":
            self._start_paragraph(tag, attrs, style)
        elif tag in ("div", "center", "section", "article", "header", "footer",
                     "main", "address", "figure", "figcaption", "pre"):
            self._start_div(tag, attrs, style)
        elif tag in ("ul", "ol"):
            self._start_list(tag, attrs)
        elif tag == "li":
            self._start_item()
        elif tag == "table":
            self._start_table()
        elif tag in ("thead", "tbody", "tfoot", "caption", "colgroup"):
            pass
        elif tag == "tr":
            self._start_row()
        elif tag in ("td", "th"):
            self._start_cell(tag, attrs, style)
        elif tag == "blockquote":
            self._start_quote()
        elif tag == "hr":
            self._close_paragraph()
            self._new_block(Block("hr"))
        elif tag == "br":
            self._add_run(Run("br"))
        elif tag == "img":
            self._start_image(attrs, style)
        elif tag == "a":
            href = clean_href(attrs.get("href"))
            self._push_inline(tag, {"href": href})
        elif tag in INLINE_FLAGS:
            flags = {INLINE_FLAGS[tag]: True}
            flags.update(self._style_flags(style, tag))
            self._push_inline(tag, flags)
        elif tag in ("span", "font", "code", "tt", "kbd", "samp", "mark",
                     "small", "big", "abbr", "label", "q", "bdi", "bdo"):
            self._push_inline(tag, self._style_flags(style, tag))

    def _style_flags(self, style, tag):
        flags = {}
        weight = style.get("font-weight", "")

        if weight in ("bold", "bolder") or (weight.isdigit() and int(weight) >= 600):
            flags["bold"] = True
        elif tag in ("b", "strong") and (
            weight in ("normal", "lighter")
            or (weight.isdigit() and int(weight) < 600)
        ):
            flags["bold"] = False

        if style.get("font-style") in ("italic", "oblique"):
            flags["italic"] = True

        decoration = (
            style.get("text-decoration", "") + " "
            + style.get("text-decoration-line", "")
        )

        if "underline" in decoration:
            flags["underline"] = True

        if "line-through" in decoration:
            flags["strike"] = True

        align = style.get("vertical-align", "")

        if align == "super":
            flags["sup"] = True
        elif align == "sub":
            flags["sub"] = True

        return flags

    def _push_inline(self, tag, flags):
        self.open.append(_Entry(tag, "inline", flags=flags))
        self._flags = None

    def _start_paragraph(self, tag, attrs, style):
        self._close_paragraph()
        self.word_block = None
        level = HEADINGS.get(tag, 0)
        block = self._new_block(Block(
            "h" if level else "p", level=level,
            align=_align(attrs, style) or self._div_align(),
            indent=_indent(style) or self._div_indent(),
        ))
        self.frame.cur = block
        self.open.append(_Entry(tag, "block", block=block))

        mso = style.get("mso-list", "")

        if mso and mso != "none" and not level:
            found = _LEVEL.search(mso)
            block.word_level = int(found.group(1)) if found else 1
            self.word_block = block

    def _start_div(self, tag, attrs, style):
        self._close_paragraph()
        align = "center" if tag == "center" else _align(attrs, style)
        self.open.append(_Entry(
            tag, "div", align=align or self._div_align(),
            indent=_indent(style) or self._div_indent(),
        ))

    def _start_list(self, tag, attrs):
        self._close_paragraph()
        block = self._new_block(Block("ol" if tag == "ol" else "ul"))
        self.open.append(_Entry(tag, "list", block=block))

    def _start_item(self):
        index = self._find({"ul", "ol"}, barrier={"td", "th", "table"})

        if index is None:
            self._close_paragraph()
            block = self._new_block(Block("ul"))
            self.open.append(_Entry("ul", "list", block=block))
            index = len(self.open) - 1
        else:
            # закрыть предыдущий пункт этого списка
            self._pop_to(index + 1)

        block = self.open[index].data["block"]
        item = []
        block.items.append(item)
        self.frames.append(_Frame(item))
        self.open.append(_Entry("li", "container"))

    def _start_table(self):
        self._close_paragraph()
        block = self._new_block(Block("table"))
        self.open.append(_Entry("table", "table", block=block))

    def _table_index(self):
        return self._find({"table"})

    def _start_row(self):
        index = self._table_index()

        if index is None:
            return

        self._pop_to(index + 1)
        block = self.open[index].data["block"]
        row = []
        block.rows.append(row)
        self.open.append(_Entry("tr", "row", row=row))

    def _start_cell(self, tag, attrs, style):
        index = self._table_index()

        if index is None:
            return

        row_index = self._find({"tr"}, barrier={"table"})

        if row_index is None or row_index < index:
            self._start_row()
            row_index = len(self.open) - 1
        else:
            self._pop_to(row_index + 1)

        row = self.open[row_index].data["row"]
        cell = Cell(
            colspan=_int(attrs.get("colspan"), 1, MAX_SPAN, 1),
            rowspan=_int(attrs.get("rowspan"), 1, MAX_SPAN, 1),
            header=tag == "th",
            align=_align(attrs, style),
        )
        row.append(cell)
        self.frames.append(_Frame(cell.blocks))
        self.open.append(_Entry(tag, "container"))

    def _start_quote(self):
        self._close_paragraph()
        block = self._new_block(Block("quote"))
        self.frames.append(_Frame(block.blocks))
        self.open.append(_Entry("blockquote", "container"))

    def _start_image(self, attrs, style):
        src = self.image_handler((attrs.get("src") or "").strip())

        if not src:
            return

        width = _length_px(attrs.get("width") or style.get("width"))
        width = int(width) if width else 0

        if width:
            width = max(MIN_IMAGE_WIDTH, min(MAX_IMAGE_WIDTH, width))

        self._add_run(Run(
            "img", src=src, width=width, alt=(attrs.get("alt") or "")[:200]
        ))

    # --- конец тега ----------------------------------------------------------

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip:
                self.skip_depth -= 1

                if self.skip_depth <= 0:
                    self.skip = None

            return

        if tag in VOID_TAGS or tag in SKIP_TAGS:
            return

        names = {tag}

        if tag in ("td", "th"):
            names = {"td", "th"}
        elif tag in HEADINGS:
            names = set(HEADINGS)

        # нельзя «перепрыгнуть» ячейку или пункт списка ради чужого тега
        barrier = END_BARRIERS.get(tag, DEFAULT_BARRIER)
        index = self._find(names, barrier=barrier)

        if index is None:
            return

        self._pop_to(index)

    def handle_data(self, data):
        if self.skip:
            return

        if self.marker is not None:
            self.marker.append(data)

            return

        text = _SPACES.sub(" ", data)

        if not text:
            return

        if text == " " and self.frame.cur is None:
            return

        paragraph = self._paragraph()

        if text.startswith(" ") and (
            not paragraph.runs or _ends_open(paragraph.runs[-1])
        ):
            text = text.lstrip(" ")

            if not text:
                return

        state = self._flag_state()
        paragraph.runs.append(Run("text", text=text, **state))

    # --- условные комментарии Word ------------------------------------------

    def _condition(self, data):
        data = (data or "").strip().strip("[]").lower()

        if data.startswith("if") and "supportlists" in data.replace(" ", "") \
                and "!" in data:
            self.marker = []
        elif data.startswith("endif") and self.marker is not None:
            text = "".join(self.marker)
            self.marker = None

            if self.word_block is not None:
                self.word_block.word_ordered = bool(_NUMBERED.match(text))
                self.word_block = None

    def unknown_decl(self, data):
        self._condition(data)

    def handle_comment(self, data):
        self._condition(data)

    def close(self):
        super().close()
        self.marker = None
        self._pop_to(0)
        self.root[:] = group_word_lists(self.root)


def _ends_open(run):
    return run.kind == "br" or run.text.endswith(" ")


def group_word_lists(blocks):
    """Абзацы-«списки» Word превращает в настоящие вложенные списки."""
    result = []
    stack = []  # [(уровень, блок списка)]

    for block in blocks:
        if block.kind == "p" and block.word_level:
            level = block.word_level
            kind = "ol" if block.word_ordered else "ul"

            while stack and stack[-1][0] > level:
                stack.pop()

            if stack and stack[-1][0] == level and stack[-1][1].kind != kind:
                stack.pop()

            if not stack or stack[-1][0] < level:
                holder = Block(kind)

                if stack:
                    parent = stack[-1][1]

                    if not parent.items:
                        parent.items.append([])

                    parent.items[-1].append(holder)
                else:
                    result.append(holder)

                stack.append((level, holder))

            block.word_level = 0
            stack[-1][1].items.append([block])
        else:
            stack = []
            result.append(block)

    return result


def parse(text, image_handler=None):
    """HTML → список блоков. image_handler(src) → новый src или None."""
    builder = _Builder(image_handler)
    builder.feed(text or "")
    builder.close()

    return builder.root


# ---------------------------------------------------------------------------
# Нормализация и сборка HTML
# ---------------------------------------------------------------------------


def normalize_runs(runs):
    """Склеивает соседний текст с одинаковым стилем, чистит края."""
    merged = []

    for run in runs:
        if (
            merged and run.kind == "text" and merged[-1].kind == "text"
            and merged[-1].style() == run.style()
        ):
            merged[-1] = Run(**{**merged[-1].__dict__,
                                "text": merged[-1].text + run.text})
        else:
            merged.append(run)

    # Word дописывает в конец абзаца неразрывный пробел (<o:p>&nbsp;</o:p>):
    # он лишний, если в абзаце есть настоящий текст или картинка
    visible = any(
        run.kind == "img" or (run.kind == "text" and run.text.strip(" \xa0"))
        for run in merged
    )
    edge = " \xa0" if visible else " "

    while len(merged) > 1 and merged[-1].kind == "text" \
            and not merged[-1].text.strip(edge):
        merged.pop()

    if merged and merged[-1].kind == "text" and (visible or len(merged) > 1):
        last = merged[-1]
        merged[-1] = Run(**{**last.__dict__, "text": last.text.rstrip(edge)})

    # «хвостовые» переносы строки (их добавляет браузер) лишние, если есть текст
    while len(merged) > 1 and merged[-1].kind == "br":
        merged.pop()

    while merged and merged[0].kind == "text" and not merged[0].text.strip(" ") \
            and len(merged) > 1:
        merged.pop(0)

    return merged


def _is_blank(runs):
    """Абзац без содержимого (пустой или одни обычные пробелы)."""
    return not runs


def _block_style(block):
    parts = []

    if block.align:
        parts.append(f"text-align:{block.align}")

    if block.indent:
        parts.append("text-indent:1.25cm")

    return f' style="{";".join(parts)}"' if parts else ""


def _runs_html(runs):
    out = []

    for run in runs:
        if run.kind == "br":
            out.append("<br>")
        elif run.kind == "img":
            width = f' width="{run.width}"' if run.width else ""
            out.append(
                f'<img src="{escape(run.src, quote=True)}" '
                f'alt="{escape(run.alt, quote=True)}"{width}>'
            )
        else:
            text = escape(run.text, quote=False).replace("\xa0", "&nbsp;")
            opened = []

            if run.href:
                href = escape(run.href, quote=True)
                opened.append(
                    ("a", f' href="{href}" rel="noopener noreferrer"')
                )

            for flag, tag in (("bold", "strong"), ("italic", "em"),
                              ("underline", "u"), ("strike", "s"),
                              ("sup", "sup"), ("sub", "sub")):
                if getattr(run, flag):
                    opened.append((tag, ""))

            out.append(
                "".join(f"<{tag}{attr}>" for tag, attr in opened)
                + text
                + "".join(f"</{tag}>" for tag, _attr in reversed(opened))
            )

    return "".join(out)


def _inline_only(blocks):
    """Если в контейнере один простой абзац, его можно записать без <p>."""
    return (
        len(blocks) == 1 and blocks[0].kind == "p"
        and not blocks[0].align and not blocks[0].indent
    )


def _container_html(blocks):
    blocks = [b for b in _clean(blocks)]

    if not blocks:
        return "<br>"

    if _inline_only(blocks):
        return _runs_html(blocks[0].runs) or "<br>"

    return "".join(_block_html(b) for b in blocks)


def _clean(blocks):
    """Блоки без пустых абзацев; у остальных очищенные куски."""
    result = []

    for block in blocks:
        if block.kind in ("p", "h"):
            block.runs = normalize_runs(block.runs)

            if _is_blank(block.runs):
                continue

        result.append(block)

    return result


def _block_html(block):
    if block.kind == "p":
        return f"<p{_block_style(block)}>{_runs_html(block.runs)}</p>"

    if block.kind == "h":
        tag = f"h{max(1, min(MAX_HEADING, block.level))}"

        return f"<{tag}{_block_style(block)}>{_runs_html(block.runs)}</{tag}>"

    if block.kind in ("ul", "ol"):
        items = "".join(
            f"<li>{_container_html(item)}</li>" for item in block.items
        )

        return f"<{block.kind}>{items}</{block.kind}>"

    if block.kind == "table":
        rows = []

        for row in block.rows:
            cells = []

            for cell in row:
                tag = "th" if cell.header else "td"
                attrs = ""

                if cell.colspan > 1:
                    attrs += f' colspan="{cell.colspan}"'

                if cell.rowspan > 1:
                    attrs += f' rowspan="{cell.rowspan}"'

                if cell.align:
                    attrs += f' style="text-align:{cell.align}"'

                cells.append(f"<{tag}{attrs}>{_container_html(cell.blocks)}</{tag}>")

            if cells:
                rows.append(f"<tr>{''.join(cells)}</tr>")

        return f"<table><tbody>{''.join(rows)}</tbody></table>" if rows else ""

    if block.kind == "quote":
        return f"<blockquote>{_container_html(block.blocks)}</blockquote>"

    if block.kind == "hr":
        return "<hr>"

    return ""


def to_html(blocks):
    return "".join(_block_html(block) for block in _clean(blocks))


def sanitize(text, image_handler=None):
    """Чистый HTML из любого HTML (в том числе вставленного из Word)."""
    return to_html(parse(text, image_handler))


# ---------------------------------------------------------------------------
# Сведения о документе
# ---------------------------------------------------------------------------


def _walk_runs(blocks):
    for block in blocks:
        yield from block.runs

        for item in block.items:
            yield from _walk_runs(item)

        for row in block.rows:
            for cell in row:
                yield from _walk_runs(cell.blocks)

        yield from _walk_runs(block.blocks)


def image_ids(blocks):
    """Номера картинок сайта, которые есть в документе."""
    ids = []

    for run in _walk_runs(blocks):
        if run.kind == "img":
            number = image_id_of(run.src)

            if number is not None and number not in ids:
                ids.append(number)

    return ids


def has_content(blocks):
    """В документе есть видимый текст, картинка, таблица или линия."""
    for block in blocks:
        if block.kind in ("hr", "table"):
            return True

    return any(
        (run.kind == "img") or (run.kind == "text" and run.text.strip())
        for run in _walk_runs(blocks)
    )


def plain_text(blocks):
    """Весь текст документа одной строкой (для проверок и поиска)."""
    return " ".join(
        run.text for run in _walk_runs(blocks) if run.kind == "text"
    ).strip()
