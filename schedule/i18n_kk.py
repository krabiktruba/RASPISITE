"""Слой перевода на казахский язык (раунд 82). Django не нужен.

Как это устроено. Сайт написан по-русски, и переписывать каждую из трёх
тысяч строк под gettext, не имея возможности запустить сайт, слишком рискованно.
Поэтому русский текст остаётся исходным, а для казахского есть каталог
«русская фраза → қазақша» (файлы schedule/i18n/*.tsv, их можно открыть в
Excel). Когда человек выбрал казахский, готовая страница проходит через
translate_html: каждый кусок текста, который есть в каталоге, заменяется.
Чего в каталоге нет, остаётся по-русски (ничего не ломается, а список
недостающего выдаёт команда kk_missing).

Как фраза ищется в куске текста:

1. точное совпадение всего куска («Выйти»);
2. фраза с местами для подстановок: «Добавится: {}; обновится: {}» —
   {} это любое значение (число, имя), которое переносится в перевод; в
   казахском тексте порядок можно менять: {2} {1};
3. фразы из трёх и более слов (или от 14 знаков) ищутся и внутри более
   длинного куска текста, слева направо, длинные раньше коротких. Короткие
   фразы («Нет», «Группа») внутри длинного текста не заменяются: так
   не портится написанное людьми (заметки, отчёты).

Не переводится: содержимое script, style, textarea, pre, code, комментарии,
имена, числа и всё, чего нет в каталоге. Переводятся также title,
placeholder, aria-label, alt и подписи кнопок (input submit/button).
"""

import html
import json
import os
import re
from collections import defaultdict

CATALOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "i18n")
PLACEHOLDER = "{}"
SCAN_MIN_WORDS = 3
SCAN_MIN_CHARS = 14
WILD = r"(.{1,80}?)"
WILD_END = r"(\S+)"

_CYRILLIC = re.compile("[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]")
_SPACES = re.compile(r"\s+")
_LEADING_PUNCT = re.compile(r"^[\s:;,.)\]\-–—«(]+")
_NUMBERED = re.compile(r"\{(\d*)\}")
_WORD = re.compile(r"\w+")


def normalize(text):
    """Пробелы (в том числе неразрывные) сведены в один, края обрезаны."""
    return _SPACES.sub(" ", (text or "").replace("\xa0", " ")).strip()


def clean_key(text):
    """Ключ каталога: нормализован, без ведущей пунктуации."""
    return _LEADING_PUNCT.sub("", normalize(text))


class CatalogError(ValueError):
    """Строка каталога составлена неверно."""


def parse_tsv(text):
    """[(номер строки, русский, казахский)] из текста файла каталога.

    Пустые строки и строки с «#» пропускаются; строка без перевода тоже
    (так выглядит ещё не переведённое). Остальные столбцы — заметки.
    """
    result = []

    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue

        parts = line.rstrip("\n").split("\t")

        if len(parts) < 2 or not parts[1].strip():
            continue

        result.append((number, parts[0], parts[1]))

    return result


def check_pair(ru, kk):
    """Текст ошибки или пустая строка: согласованы ли места подстановок."""
    count = ru.count(PLACEHOLDER)
    found = _NUMBERED.findall(kk)

    if len(found) != count:
        return (
            f"подстановок {{}} в русском {count}, в казахском {len(found)}"
        )

    numbers = [int(item) for item in found if item]

    if numbers and (
        len(numbers) != count or sorted(numbers) != list(range(1, count + 1))
    ):
        return "номера подстановок {1}, {2}… должны идти без пропусков"

    if numbers and len(numbers) != len(found):
        return "нельзя смешивать {} и {1}"

    if "<" in kk or ">" in kk:
        return "в переводе не должно быть знаков < и >"

    return ""


def _fill(template, groups):
    """Подставляет значения в казахский шаблон ({} по порядку или {n})."""
    counter = iter(range(len(groups)))

    def put(match):
        number = match.group(1)
        index = int(number) - 1 if number else next(counter, None)

        if index is None or not 0 <= index < len(groups):
            return ""

        return groups[index]

    return _NUMBERED.sub(put, template)


def _pattern(ru, scan):
    """Регулярное выражение фразы с подстановками."""
    parts = ru.split(PLACEHOLDER)
    out = []

    for number, part in enumerate(parts):
        out.append(re.escape(part))

        if number < len(parts) - 1:
            if scan:
                out.append(WILD_END if number == len(parts) - 2
                           and not parts[-1] else WILD)
            else:
                out.append("(.*?)")

    body = "".join(out)

    if scan:
        if ru and (ru[-1].isalnum() or ru[-1] == "_"):
            body += r"(?!\w)"

        return re.compile(body)

    return re.compile(f"^{body}$", re.DOTALL)


class Catalog:
    def __init__(self):
        self.exact = {}
        self.whole = defaultdict(list)    # первое слово -> [(regex, kk)]
        self.whole_wild = []              # фразы, начинающиеся с {}
        self.scan = defaultdict(list)     # первое слово -> [(длина, regex, kk)]
        self.js = {}                      # фразы для скриптов (kk_js*.tsv)
        self.size = 0
        self.problems = []

    def add(self, ru, kk, where=""):
        ru = clean_key(ru)
        kk = normalize(kk)

        if not ru or not kk:
            return

        error = check_pair(ru, kk)

        if error:
            self.problems.append(f"{where}: «{ru[:50]}»: {error}")
            return

        if where.startswith("kk_js"):
            self.js[ru] = kk

        if PLACEHOLDER not in ru:
            self.exact[ru] = kk
            self.size += 1

            if self._scannable(ru):
                self._index_scan(ru, kk)

            return

        self.size += 1
        first = ru.split(PLACEHOLDER, 1)[0]

        if first and _WORD.match(first):
            word = _WORD.match(first).group(0)
            self.whole[word].append((_pattern(ru, False), kk))
            self.whole[word].sort(key=lambda item: -len(item[0].pattern))
        else:
            self.whole_wild.append((_pattern(ru, False), kk))
            self.whole_wild.sort(key=lambda item: -len(item[0].pattern))

        if first and _WORD.match(first) and self._scannable(ru):
            self._index_scan(ru, kk)

    @staticmethod
    def _scannable(ru):
        static = ru.replace(PLACEHOLDER, "")

        return (
            len(static.split()) >= SCAN_MIN_WORDS
            or len(static) >= SCAN_MIN_CHARS
        )

    def _index_scan(self, ru, kk):
        match = _WORD.match(ru)

        if match is None:
            return

        bucket = self.scan[match.group(0)]
        bucket.append((len(ru), _pattern(ru, True), kk))
        bucket.sort(key=lambda item: -item[0])

    def load(self, text, where=""):
        for number, ru, kk in parse_tsv(text):
            self.add(ru, kk, f"{where}:{number}")

    # -- поиск ------------------------------------------------------------

    def whole_node(self, text, depth=1):
        """Перевод всего куска целиком или None."""
        key = normalize(text)

        if not key or not _CYRILLIC.search(key):
            return None

        found = self.exact.get(key)

        if found is not None:
            return found

        first = _WORD.match(key)
        candidates = []

        if first:
            candidates.extend(self.whole.get(first.group(0), ()))

        candidates.extend(self.whole_wild)

        for regex, kk in candidates:
            match = regex.match(key)

            if match:
                groups = [
                    (self.whole_node(group, depth - 1) if depth > 0 else None)
                    or group
                    for group in match.groups()
                ]

                return _fill(kk, groups)

        return None

    def node(self, text):
        """Перевод куска текста: целиком или по фразам; None — нечего менять."""
        full = normalize(text)

        if not full or not _CYRILLIC.search(full):
            return None

        # Знаки в начале («: непрочитанных 3») остаются как были
        key = clean_key(full)
        prefix = full[:len(full) - len(key)]

        if not key:
            return None

        found = self.whole_node(key)

        if found is None:
            found = self._scan(key)

        return None if found is None else prefix + found

    def _scan(self, text):
        out = []
        position = 0
        copied = 0
        changed = False
        length = len(text)

        while position < length:
            char = text[position]

            if not (char.isalnum() or char == "_") or (
                position and (text[position - 1].isalnum() or text[position - 1] == "_")
            ):
                position += 1
                continue

            word = _WORD.match(text, position).group(0)

            for _size, regex, kk in self.scan.get(word, ()):
                match = regex.match(text, position)

                if match:
                    out.append(text[copied:position])
                    groups = [
                        self.whole_node(group) or group
                        for group in match.groups()
                    ]
                    out.append(_fill(kk, groups))
                    position = copied = match.end()
                    changed = True
                    break
            else:
                position += len(word)

        if not changed:
            return None

        out.append(text[copied:])

        return "".join(out)

    def json_value(self, value):
        """Рекурсивно переводит строки в данных JSON (только целиком)."""
        if isinstance(value, str):
            return self.whole_node(value) or value

        if isinstance(value, list):
            return [self.json_value(item) for item in value]

        if isinstance(value, dict):
            return {key: self.json_value(item) for key, item in value.items()}

        return value


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

_TOKEN = re.compile(
    r"(?P<opaque><(?P<tag>script|style|textarea|pre|code)\b[^>]*>.*?</(?P=tag)\s*>)"
    r"|(?P<comment><!--.*?-->)"
    r"|(?P<markup><[^>]*>)"
    r"|(?P<text>[^<]+)",
    re.DOTALL | re.IGNORECASE,
)
_ATTR = re.compile(
    r"""\b(?P<name>title|placeholder|aria-label|alt)=(?P<q>["'])(?P<value>.*?)(?P=q)""",
    re.DOTALL | re.IGNORECASE,
)
_BUTTON_VALUE = re.compile(
    r"""\bvalue=(?P<q>["'])(?P<value>.*?)(?P=q)""", re.DOTALL | re.IGNORECASE
)
_BUTTON_INPUT = re.compile(
    r"""^<input\b[^>]*\btype=["']?(submit|button|reset)\b""", re.IGNORECASE
)


def _swap_text(catalog, raw):
    """Перевод текстового куска разметки; исходный вид, если нечего менять."""
    core = raw.strip()

    if not core or not _CYRILLIC.search(core):
        return raw

    translated = catalog.node(html.unescape(core))

    if translated is None:
        return raw

    lead = raw[:len(raw) - len(raw.lstrip())]
    trail = raw[len(raw.rstrip()):]

    return lead + html.escape(translated, quote=False) + trail


def _swap_attrs(catalog, tag):
    def attr(match):
        value = match.group("value")

        if not _CYRILLIC.search(value):
            return match.group(0)

        translated = catalog.node(html.unescape(value))

        if translated is None:
            return match.group(0)

        return (
            f"{match.group('name')}={match.group('q')}"
            f"{html.escape(translated, quote=True)}{match.group('q')}"
        )

    tag = _ATTR.sub(attr, tag)

    if _BUTTON_INPUT.match(tag):
        def button(match):
            value = match.group("value")
            translated = catalog.node(html.unescape(value))

            if translated is None:
                return match.group(0)

            return (
                f"value={match.group('q')}"
                f"{html.escape(translated, quote=True)}{match.group('q')}"
            )

        tag = _BUTTON_VALUE.sub(button, tag)

    return tag


def translate_html(catalog, source):
    """Страница на казахском: текст и подписи заменены по каталогу."""
    out = []

    for match in _TOKEN.finditer(source):
        kind = match.lastgroup

        if kind == "text":
            out.append(_swap_text(catalog, match.group(0)))
        elif kind == "markup":
            tag = match.group(0)
            out.append(_swap_attrs(catalog, tag) if _CYRILLIC.search(tag) else tag)
        else:
            out.append(match.group(0))

    result = "".join(out)

    return re.sub(r"<html\b([^>]*?)\blang=([\"'])ru\2", r'<html\1lang="kk"', result, count=1)


def translate_json_text(catalog, source):
    """Текст JSON с переведёнными строками-значениями; исходный при сбое."""
    try:
        data = json.loads(source)
    except ValueError:
        return source

    return json.dumps(catalog.json_value(data), ensure_ascii=False)


# ---------------------------------------------------------------------------
# Загрузка каталога
# ---------------------------------------------------------------------------

_cache = {}


def load_catalog(directory=None):
    """Каталог из всех *.tsv папки; ошибки в строках — в catalog.problems."""
    directory = directory or CATALOG_DIR
    catalog = Catalog()

    if not os.path.isdir(directory):
        return catalog

    for name in sorted(os.listdir(directory)):
        if name.endswith(".tsv"):
            with open(os.path.join(directory, name), encoding="utf-8") as handle:
                catalog.load(handle.read(), name)

    return catalog


def js_script(catalog):
    """<script> со словарём для static/i18n.js (пустая строка, если фраз нет)."""
    if not catalog.js:
        return ""

    body = json.dumps(catalog.js, ensure_ascii=False)
    body = body.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")

    return f"<script>window.RASPI_KK={body};</script>"


def get_catalog():
    """Общий каталог (читается один раз; после правки файлов — перезапуск)."""
    if "kk" not in _cache:
        _cache["kk"] = load_catalog()

    return _cache["kk"]


def reset():
    _cache.clear()
