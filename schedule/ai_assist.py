"""ИИ-помощник умной загрузки (раунд 79).

Что делает: если правила (import_map) не поняли таблицу, показывает модели
несколько первых строк и просит назвать тип данных, строку заголовков и
столбцы. Ответ модели — только подсказка: он проверяется строже, чем
человеческий ввод (тип из списка, столбцы существуют, не повторяются, все
обязательные найдены), превращается в обычный «план» и показывается в
предпросмотре, где его можно поправить. Данные ИИ не пишет никогда.

Где работает модель: любая, у которой есть OpenAI-совместимый адрес
«…/chat/completions» (Ollama, LM Studio, llama.cpp server и другие). Никаких
библиотек не нужно: запрос делается стандартным urllib. По умолчанию
разрешены только адреса на этом же компьютере и в локальной сети; внешний
адрес надо разрешить отдельно (AI_IMPORT_ALLOW_REMOTE=1).

Что уходит модели: до 12 строк и 15 столбцов, ячейки не длиннее 60 знаков.
Столбцы с ИИН, телефоном, почтой, адресом и датой рождения не отправляются, а
двенадцатизначные числа, телефоны и адреса почты внутри других ячеек
заменяются на метки. ФИО не считаются личными данными (так решено), оценки
не отправляются совсем: загружается только расписание.

Раунд 80: та же модель (или отдельная «зрячая», AI_IMPORT_VISION_MODEL)
может переписать таблицу с фотографии (transcribe_image). Картинку нельзя
«очистить» от личных данных, поэтому она уходит только на адрес этого же
компьютера или локальной сети, даже если внешний адрес разрешён для текста.

Модуль не зависит от Django (настройки читает get_config).
"""

import base64
import ipaddress
import json
import re
import urllib.error
import urllib.request
from collections import namedtuple
from urllib.parse import urlparse

from . import import_map

SAMPLE_ROWS = 12
SAMPLE_COLUMNS = 15
CELL_CHARS = 60
MAX_REPLY_BYTES = 2_000_000
DEFAULT_TIMEOUT = 30
VISION_MIN_TIMEOUT = 120
VISION_MAX_TABLES = 5
VISION_MAX_ROWS = 500
VISION_MAX_COLUMNS = 60
VISION_CELL_CHARS = 200

Config = namedtuple("Config", "url model key timeout allow_remote")


class AiError(Exception):
    """ИИ недоступен или ответил непригодно (текст для человека)."""


class AiUnavailable(AiError):
    """Сервер ИИ не отвечает или отказал: другим таблицам спрашивать нет смысла."""


# ---------------------------------------------------------------------------
# Настройки
# ---------------------------------------------------------------------------

def parse_config(url, model, key="", timeout="", allow_remote=False):
    """Config или None, если ИИ не подключён (нет адреса или модели)."""
    url = (url or "").strip()
    model = (model or "").strip()

    if not url or not model:
        return None

    try:
        seconds = int(str(timeout).strip() or DEFAULT_TIMEOUT)
    except ValueError:
        seconds = DEFAULT_TIMEOUT

    return Config(
        url.rstrip("/"), model, (key or "").strip(),
        min(max(seconds, 3), 300), bool(allow_remote),
    )


def get_config():
    """Настройки сайта (AI_IMPORT_*) или None, если ИИ не подключён."""
    from django.conf import settings

    return parse_config(
        getattr(settings, "AI_IMPORT_URL", ""),
        getattr(settings, "AI_IMPORT_MODEL", ""),
        getattr(settings, "AI_IMPORT_KEY", ""),
        getattr(settings, "AI_IMPORT_TIMEOUT", ""),
        getattr(settings, "AI_IMPORT_ALLOW_REMOTE", False),
    )


def vision_config():
    """Config «зрячей» модели (AI_IMPORT_VISION_MODEL) или None."""
    from django.conf import settings

    base = parse_config(
        getattr(settings, "AI_IMPORT_URL", ""),
        getattr(settings, "AI_IMPORT_VISION_MODEL", ""),
        getattr(settings, "AI_IMPORT_KEY", ""),
        getattr(settings, "AI_IMPORT_TIMEOUT", ""),
        False,
    )

    if base is None:
        return None

    # Разбор картинки занимает заметно дольше, чем разбор нескольких строк
    return base._replace(timeout=max(base.timeout, VISION_MIN_TIMEOUT))


def is_local_url(url):
    """Адрес на этом компьютере или в локальной сети (а не в интернете)."""
    host = (urlparse(url).hostname or "").lower()

    if host == "localhost":
        return True

    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False

    return address.is_loopback or address.is_private


def check_allowed(config):
    """AiError, если адрес внешний и это не разрешено явно."""
    scheme = urlparse(config.url).scheme

    if scheme not in ("http", "https"):
        raise AiUnavailable("адрес ИИ должен начинаться с http:// или https://")

    if not is_local_url(config.url) and not config.allow_remote:
        raise AiUnavailable(
            "адрес ИИ не локальный: данные ушли бы за пределы компьютера. "
            "Если так и задумано, включите AI_IMPORT_ALLOW_REMOTE=1"
        )


def status_text(config):
    """Строка для страницы загрузки: подключён ли ИИ и где он."""
    if config is None:
        return ""

    where = "локально" if is_local_url(config.url) else "внешний сервер"

    return f"{config.model} ({where})"


# ---------------------------------------------------------------------------
# Что уходит модели
# ---------------------------------------------------------------------------

_IIN = re.compile(r"(?<!\d)\d{12}(?!\d)")
_PHONE = re.compile(
    r"(?<![\d.])(?:\+?7|8)[\s\-()]*\d{3}[\s\-()]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)"
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def scrub_cell(text):
    """Ячейка без ИИН, телефонов и почты, не длиннее CELL_CHARS."""
    value = _EMAIL.sub("<почта>", str(text or ""))
    value = _PHONE.sub("<телефон>", value)
    value = _IIN.sub("<ИИН>", value)

    return value[:CELL_CHARS]


def _sensitive(text):
    value = str(text or "")

    return bool(_IIN.search(value) or _PHONE.search(value) or _EMAIL.search(value))


def sample_of(rows):
    """Что показать модели: [(номер строки, {номер столбца: текст})] и
    номера столбцов, оставленных в выборке.

    Столбцы с личными данными (по заголовку в первых строках или потому, что
    в большинстве ячеек ИИН, телефоны, почта) отбрасываются целиком.
    """
    shown = rows[:SAMPLE_ROWS]
    width = max((len(row) for row in shown), default=0)
    kept = []

    for column in range(min(width, SAMPLE_COLUMNS * 3)):
        cells = [
            row[column] for row in shown if column < len(row) and row[column]
        ]

        if not cells:
            continue

        if any(import_map.is_personal_header(cell) for cell in cells[:6]):
            continue

        if sum(_sensitive(cell) for cell in cells) * 2 > len(cells):
            continue

        kept.append(column)

    kept = kept[:SAMPLE_COLUMNS]
    result = []

    for number, row in enumerate(shown):
        cells = {
            column: scrub_cell(row[column])
            for column in kept
            if column < len(row) and row[column]
        }
        result.append((number, cells))

    return result, kept


KIND_HELP = {
    "bells": "звонки: время начала и конца пар (и перемен)",
    "teachers": "список преподавателей",
    "groups": "список учебных групп",
    "pairs": "какие предметы у каких групп ведут какие преподаватели",
    "schedule": "расписание: группа, день недели, номер пары, предмет, преподаватель",
}

SYSTEM_PROMPT = (
    "Ты помогаешь загружать таблицы в систему расписания колледжа. "
    "По нескольким первым строкам таблицы определи, что в ней, и в каких "
    "столбцах лежат нужные поля. Отвечай ТОЛЬКО одним JSON-объектом, без "
    "пояснений вокруг и без форматирования кодом."
)


def build_messages(sample):
    """Сообщения для модели по выборке из sample_of."""
    lines = []

    for number, cells in sample:
        parts = "; ".join(f"{column}={text}" for column, text in cells.items())
        lines.append(f"строка {number}: {parts or '(пусто)'}")

    kinds = []

    for key in import_map.KIND_ORDER:
        spec = import_map.SPECS[key]
        fields = ", ".join(import_map.targets_of(key))
        required = ", ".join(spec["required"])
        kinds.append(
            f'- "{key}": {KIND_HELP[key]}. Поля: {fields}. '
            f"Обязательные: {required}."
        )

    user = (
        "Типы таблиц:\n" + "\n".join(kinds) + "\n\n"
        "Таблица (в каждой строке: номер столбца=текст ячейки):\n"
        + "\n".join(lines) + "\n\n"
        "Верни JSON такого вида:\n"
        '{"kind": "<тип из списка или none>", '
        '"header_row": <номер строки с названиями столбцов>, '
        '"columns": {"<поле>": <номер столбца или null>, ...}, '
        '"comment": "<одна короткая фраза, почему так>"}\n'
        "Используй только номера столбцов и строк из таблицы выше. Если "
        "таблица не подходит ни под один тип, верни kind none."
    )

    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


# ---------------------------------------------------------------------------
# Разговор с моделью
# ---------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def post_json(url, payload, headers, timeout, local=True):
    """POST с JSON, ответ как словарь. Для локальных адресов прокси системы
    не используется, перенаправления не выполняются."""
    handlers = [_NoRedirect()]

    if local:
        handlers.append(urllib.request.ProxyHandler({}))

    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers=headers,
        method="POST",
    )

    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(MAX_REPLY_BYTES)
    except urllib.error.HTTPError as exc:
        raise AiUnavailable(f"ИИ-сервер ответил ошибкой {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise AiUnavailable(
            "ИИ-сервер не отвечает: запущен ли он и верны ли адрес и модель?"
        ) from None

    try:
        return json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise AiError("ИИ-сервер ответил не в том формате") from None


def chat(config, messages, post=None):
    """Текст ответа модели. post — для подмены в тестах."""
    check_allowed(config)

    headers = {"Content-Type": "application/json"}

    if config.key:
        headers["Authorization"] = f"Bearer {config.key}"

    payload = {
        "model": config.model, "messages": messages, "temperature": 0,
        "stream": False,
    }
    url = f"{config.url}/chat/completions"

    if post is None:
        data = post_json(
            url, payload, headers, config.timeout, local=is_local_url(url)
        )
    else:
        data = post(url, payload, headers, config.timeout)

    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise AiError("ИИ-сервер ответил не в том формате") from None

    if not isinstance(content, str) or not content.strip():
        raise AiError("ИИ ответил пустотой")

    return content


def extract_json(text):
    """Первый JSON-объект из ответа (модели любят окружать его словами и
    ограждением из обратных кавычек)."""
    start = text.find("{")
    end = text.rfind("}")

    if start < 0 or end <= start:
        raise AiError("ИИ ответил не по форме (нет JSON)")

    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        raise AiError("ИИ ответил не по форме (JSON не читается)") from None

    if not isinstance(data, dict):
        raise AiError("ИИ ответил не по форме")

    return data


def _index(value, limit):
    """Целое от 0 до limit-1 или None (булевы значения не годятся)."""
    if isinstance(value, bool):
        return None

    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())

    if isinstance(value, float) and value.is_integer():
        value = int(value)

    if isinstance(value, int) and 0 <= value < limit:
        return value

    return None


def plan_from_reply(data, table, shown=None):
    """Проверенный план из ответа модели или AiError.

    Модель могла придумать несуществующий тип, поле или номер: всё это
    отбрасывается; план принимается, только если найдены все обязательные
    поля типа. shown — номера столбцов, которые ей показали: скрытые
    (личные данные) выбрать нельзя.
    """
    kind = str(data.get("kind") or "").strip()

    if kind in ("", "none", "null"):
        raise AiError("ИИ не нашёл в таблице подходящих данных")

    if kind not in import_map.SPECS:
        raise AiError(f"ИИ назвал неизвестный тип «{kind[:40]}»")

    header_row = _index(data.get("header_row"), min(len(table.rows), SAMPLE_ROWS))

    if header_row is None:
        raise AiError("ИИ не указал строку заголовков")

    width = len(table.rows[header_row])
    columns = data.get("columns")

    if not isinstance(columns, dict):
        raise AiError("ИИ не указал столбцы")

    allowed = set(import_map.targets_of(kind))
    mapping = {}
    used = set()

    for target, value in columns.items():
        if target not in allowed:
            continue

        column = _index(value, width)

        if column is None or column in used:
            continue

        if shown is not None and column not in shown:
            continue

        mapping[target] = column
        used.add(column)

    missing = import_map.missing_required(kind, mapping)

    if missing:
        raise AiError(
            "ИИ не нашёл столбцы: " + ", ".join(missing)
        )

    comment = " ".join(str(data.get("comment") or "").split())[:200]

    return {
        "kind": kind, "header_row": header_row, "map": mapping,
        "auto": False, "by": "ai", "comment": comment,
    }


def suggest(table, config, post=None):
    """План для таблицы от ИИ; AiError, если не вышло."""
    sample, kept = sample_of(table.rows)

    if not sample or not any(cells for _n, cells in sample):
        raise AiError("в таблице нечего показать ИИ")

    reply = chat(config, build_messages(sample), post=post)

    return plan_from_reply(extract_json(reply), table, shown=set(kept))


# ---------------------------------------------------------------------------
# Таблица с фотографии (раунд 80)
# ---------------------------------------------------------------------------

_VISION_PROMPT = (
    "На изображении таблица (расписание, список преподавателей, групп или "
    "звонков колледжа). Перепиши её в точности как есть, ничего не исправляя "
    "и не додумывая: нечитаемую ячейку оставь пустой строкой. Объединённую "
    "ячейку повтори в каждой строке или столбце, которые она занимает. Ответь "
    "только JSON такого вида: "
    '{"tables": [{"title": "заголовок над таблицей или пусто", '
    '"rows": [["ячейка", "ячейка"], ["ячейка", "ячейка"]]}]}. '
    'Если таблицы нет, ответь {"tables": []}.'
)


def vision_messages(raw, mime):
    encoded = base64.b64encode(raw).decode("ascii")

    return [{
        "role": "user",
        "content": [
            {"type": "text", "text": _VISION_PROMPT},
            {"type": "image_url",
             "image_url": {"url": f"data:{mime};base64,{encoded}"}},
        ],
    }]


def tables_from_reply(data):
    """[(название, строки)] из ответа модели; AiError, если ответ негоден."""
    tables = data.get("tables")

    if not isinstance(tables, list):
        raise AiError("ИИ ответил не по форме: нет списка таблиц")

    result = []

    for item in tables[:VISION_MAX_TABLES]:
        rows = item.get("rows") if isinstance(item, dict) else None

        if not isinstance(rows, list):
            continue

        clean = []

        for row in rows[:VISION_MAX_ROWS]:
            if not isinstance(row, list):
                continue

            clean.append([
                " ".join(str(cell if cell is not None else "").split())
                [:VISION_CELL_CHARS]
                for cell in row[:VISION_MAX_COLUMNS]
            ])

        if not any(any(cell for cell in row) for row in clean):
            continue

        width = max(len(row) for row in clean)
        clean = [row + [""] * (width - len(row)) for row in clean]
        title = " ".join(str(item.get("title") or "").split())[:80]
        result.append((title, clean))

    return result


def transcribe_image(config, raw, mime, post=None):
    """Таблицы с картинки от «зрячей» модели: [(название, строки)].

    Картинка уходит только на локальный адрес (см. описание модуля).
    """
    if not is_local_url(config.url):
        raise AiUnavailable(
            "фотографии отправляются только на локальный ИИ: личные данные "
            "на снимке убрать нельзя"
        )

    reply = chat(config, vision_messages(raw, mime), post=post)

    return tables_from_reply(extract_json(reply))
