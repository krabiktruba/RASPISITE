"""Какие русские строки есть на сайте (раунд 82). Django не нужен.

Читает шаблоны, код Python и скрипты и выдаёт «ключи» в том же виде, в каком
они хранятся в каталоге перевода (schedule/i18n/*.tsv): значения, которые
подставляются при показе (числа, имена), заменены на {}. По этому списку
команда kk_missing находит то, что ещё не переведено.
"""

import ast
import html
import os
import re

from .i18n_kk import _CYRILLIC, PLACEHOLDER, clean_key

_VAR = ""
_BREAK = ""

_TEMPLATE_VAR = re.compile(r"\{\{.*?\}\}", re.DOTALL)
_TEMPLATE_TAG = re.compile(r"\{%.*?%\}", re.DOTALL)
_TEMPLATE_COMMENT = re.compile(r"\{#.*?#\}", re.DOTALL)
_HTML_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_OPAQUE = re.compile(
    r"<(script|style|textarea|pre|code)\b[^>]*>.*?</\1\s*>", re.DOTALL | re.IGNORECASE
)
_MARKUP = re.compile(r"<[^>]*>")
_ATTR = re.compile(
    r"""\b(?:title|placeholder|aria-label|alt)=(["'])(.*?)\1""", re.DOTALL | re.IGNORECASE
)
_BUTTON = re.compile(
    r"""^<input\b[^>]*\btype=["']?(?:submit|button|reset)\b""", re.IGNORECASE
)
_BUTTON_VALUE = re.compile(r"""\bvalue=(["'])(.*?)\1""", re.DOTALL | re.IGNORECASE)

_PERCENT = re.compile(r"%(?:\([^)]*\))?[-#0 +]*\d*(?:\.\d+)?[sdifr]")
_BRACES = re.compile(r"\{[^{}]*\}")


def _fragments(text):
    """Куски русского текста внутри строки с метками _VAR и _BREAK."""
    result = []

    for part in text.split(_BREAK):
        part = html.unescape(part.replace(_VAR, PLACEHOLDER))
        key = clean_key(part)

        if key and _CYRILLIC.search(key):
            result.append(key)

    return result


def template_keys(source):
    """Ключи из текста шаблона Django."""
    text = _TEMPLATE_COMMENT.sub("", source)
    text = _HTML_COMMENT.sub("", text)
    text = _TEMPLATE_VAR.sub(_VAR, text)
    text = _TEMPLATE_TAG.sub(_BREAK, text)
    text = _OPAQUE.sub(_BREAK, text)
    keys = []

    for tag in _MARKUP.findall(text):
        for match in _ATTR.finditer(tag):
            keys.extend(_fragments(match.group(2)))

        if _BUTTON.match(tag):
            for match in _BUTTON_VALUE.finditer(tag):
                keys.extend(_fragments(match.group(2)))

    keys.extend(_fragments(_MARKUP.sub(_BREAK, text)))

    return keys


def _placeholders(text):
    text = _PERCENT.sub(PLACEHOLDER, text)

    return _BRACES.sub(PLACEHOLDER, text)


def python_keys(source):
    """Ключи из кода Python (строки, кроме документации модулей и функций)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []

    skip = set()

    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                              ast.AsyncFunctionDef))
            and node.body and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
        ):
            skip.add(id(node.body[0].value))

    keys = []

    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            parts = []

            for item in node.values:
                if isinstance(item, ast.Constant) and isinstance(item.value, str):
                    parts.append(item.value)
                else:
                    parts.append(PLACEHOLDER)
                    skip.add(id(item))

            text = "".join(parts)

            for item in node.values:
                skip.add(id(item))

            key = clean_key(text)

            if _CYRILLIC.search(key):
                keys.append(key)

        elif (
            isinstance(node, ast.Constant) and isinstance(node.value, str)
            and id(node) not in skip and _CYRILLIC.search(node.value)
        ):
            key = clean_key(_placeholders(node.value))

            if key:
                keys.append(key)

    return keys


_JS_STRING = re.compile(r"""(['"`])((?:\\.|(?!\1).)*)\1""")


def js_keys(source):
    keys = []

    for match in _JS_STRING.finditer(source):
        value = match.group(2)

        if _CYRILLIC.search(value):
            key = clean_key(re.sub(r"\$\{[^}]*\}", PLACEHOLDER, value))

            if key:
                keys.append(key)

    return keys


# Файлы, строки которых на экран не попадают как интерфейс: тестовые данные
# и слова для распознавания заголовков чужих таблиц
SKIP_FILES = (
    "database/seed_demo.py", "schedule/import_map.py",
    # письма уходят по почте, а не страницей: прослойка их не видит
    "schedule/mail.py", "schedule/docx_io.py", "schedule/group_names.py",
    "schedule/i18n_kk.py", "schedule/i18n_extract.py",
    "schedule/lang_middleware.py",
)

# Команды manage.py и настройки видит только администратор в консоли
SKIP_PREFIXES = ("schedule/management/", "config/")


def collect(root, include_python=True):
    """{ключ: {файл, …}} по всему проекту под папкой root."""
    found = {}

    for folder, dirs, files in os.walk(root):
        dirs[:] = [
            name for name in dirs
            if name not in ("__pycache__", "migrations", "node_modules", ".git",
                            "venv", ".venv", "media", "staticfiles")
        ]

        for name in files:
            path = os.path.join(folder, name)
            relative = os.path.relpath(path, root).replace(os.sep, "/")
            lower = name.lower()

            if relative in SKIP_FILES or relative.startswith(SKIP_PREFIXES):
                continue

            if lower.endswith(".html") and "templates" in relative:
                extractor = template_keys
            elif lower.endswith(".js") and "static" in relative:
                extractor = js_keys
            elif (
                include_python and lower.endswith(".py")
                and not lower.startswith(("test", "tests"))
                and "/tests/" not in relative and not lower.endswith("_test.py")
            ):
                extractor = python_keys
            else:
                continue

            try:
                with open(path, encoding="utf-8") as handle:
                    source = handle.read()
            except (OSError, UnicodeDecodeError):
                continue

            for key in extractor(source):
                found.setdefault(key, set()).add(relative)

    return found
