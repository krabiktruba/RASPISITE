"""Умная загрузка без ИИ: что за таблица и в каком столбце что лежит (раунд 78).

Работает по правилам, без нейросети:

* заголовок ищется среди первых строк (над ним могут быть название и дата);
* названия столбцов сравниваются со словарём синонимов («Дисциплина» =
  «Предмет», «Ауд.» = «Кабинет», «№ пары» = «Номер пары»);
* тип данных (звонки, преподаватели, группы, пары, расписание) выбирается
  по тому, какой набор нужных столбцов нашёлся;
* значения приводятся к виду, который понимает загрузка CSV: «пн» -> день 1,
  «1 пара» -> 1, «8.30» -> 08:30, «числитель» -> верхняя неделя.

Результат — «план»: словарь {kind, header_row, map, auto}. План хранится в
JSON, администратор может поменять тип и столбцы на странице предпросмотра.
Модуль не зависит от Django.
"""

import re

PAIR = "Пара"
BREAK = "Перемена"

# Порядок загрузки: от справочников к тому, что на них ссылается
KIND_ORDER = ("bells", "teachers", "groups", "pairs", "schedule")

SPECS = {
    "bells": {
        "title": "Звонки",
        "headers": ["Вид", "Смена", "Номер", "Начало", "Конец"],
        "required": ["Номер", "Начало", "Конец"],
        "defaults": {"Вид": PAIR, "Смена": "1"},
        "untouched": [],
        "extra": ["Время"],
        "weight": 2,
        "synonyms": {
            "Вид": ["вид", "тип", "вид занятия", "пара или перемена"],
            "Смена": ["смена", "номер смены"],
            "Номер": [
                "номер", "номер пары", "пара", "номер урока", "урок",
                "номер перемены", "перемена",
            ],
            "Начало": [
                "начало", "время начала", "начало пары", "начало занятия",
                "начало урока", "начинается",
            ],
            "Конец": [
                "конец", "окончание", "время окончания", "конец пары",
                "время конца", "окончание пары", "окончание урока",
                "заканчивается",
            ],
            "Время": [
                "время", "время пары", "время занятий", "время занятия",
                "часы", "время урока",
            ],
        },
    },
    "teachers": {
        "title": "Преподаватели",
        "headers": ["ФИО", "Тег"],
        "required": ["ФИО"],
        "defaults": {},
        "untouched": ["Тег"],
        "extra": [],
        "weight": 1,
        "synonyms": {
            "ФИО": [
                "фио", "ф и о", "преподаватель", "фио преподавателя",
                "фамилия имя отчество", "преподаватели", "педагог", "учитель",
                "фамилия и инициалы", "фамилия и.о.",
            ],
            "Тег": [
                "тег", "кафедра", "цикловая комиссия", "цк", "отделение",
                "категория", "цикл", "комиссия",
            ],
        },
    },
    "groups": {
        "title": "Группы",
        "headers": ["Название", "Курс", "Смена", "Куратор", "Факультет"],
        "required": ["Название"],
        "defaults": {},
        "untouched": ["Курс", "Смена", "Куратор", "Факультет"],
        "extra": [],
        "weight": 3,
        "synonyms": {
            "Название": [
                "название", "группа", "название группы", "наименование",
                "шифр группы", "шифр", "группы", "код группы",
            ],
            "Курс": ["курс", "номер курса"],
            "Смена": ["смена", "номер смены"],
            "Куратор": [
                "куратор", "классный руководитель", "кл руководитель",
                "руководитель группы", "эдвайзер", "куратор группы",
            ],
            "Факультет": [
                "факультет", "тег", "специальность", "направление",
                "отделение", "квалификация", "профессия",
            ],
        },
    },
    "pairs": {
        "title": "Пары (предмет + преподаватель)",
        "headers": [
            "Группа", "Предмет", "Преподаватель", "Факультет", "Курс",
        ],
        "required": ["Предмет", "Преподаватель"],
        "defaults": {},
        "untouched": ["Факультет", "Курс"],
        "extra": [],
        "weight": 4,
        "synonyms": {
            "Группа": ["группа", "группы", "название группы", "код группы"],
            "Предмет": [
                "предмет", "дисциплина", "название предмета", "предметы",
                "наименование дисциплины", "наименование предмета",
                "дисциплины", "модуль", "название дисциплины",
            ],
            "Преподаватель": [
                "преподаватель", "фио преподавателя", "педагог", "учитель",
                "преподаватели", "фио", "ведущий", "фамилия преподавателя",
            ],
            "Факультет": ["факультет", "специальность", "направление"],
            "Курс": ["курс", "номер курса"],
        },
    },
    "schedule": {
        "title": "Расписание",
        "headers": [
            "Группа", "День недели", "Номер пары", "Предмет", "Преподаватель",
            "Неделя", "Кабинет",
        ],
        "required": [
            "Группа", "День недели", "Номер пары", "Предмет", "Преподаватель",
        ],
        "defaults": {},
        "untouched": ["Неделя", "Кабинет"],
        "extra": [],
        "weight": 5,
        "synonyms": {
            "Группа": ["группа", "группы", "название группы", "код группы"],
            "День недели": [
                "день недели", "день", "дни", "дни недели", "дн", "день нед",
            ],
            "Номер пары": [
                "номер пары", "пара", "номер", "урок", "номер урока",
                "пары", "n пары", "время пары",
            ],
            "Предмет": [
                "предмет", "дисциплина", "название предмета", "предметы",
                "наименование дисциплины", "дисциплины", "название дисциплины",
            ],
            "Преподаватель": [
                "преподаватель", "фио преподавателя", "педагог", "учитель",
                "преподаватели", "фио", "фамилия преподавателя",
            ],
            "Неделя": [
                "неделя", "тип недели", "числитель знаменатель", "числ знам",
                "верх низ", "верхняя нижняя",
            ],
            "Кабинет": [
                "кабинет", "каб", "аудитория", "ауд", "помещение", "кабинеты",
                "номер кабинета", "номер аудитории",
            ],
        },
    },
}

# Столбцы с личными данными: они не загружаются никогда
PERSONAL = [
    "иин", "телефон", "тел", "мобильный", "моб", "адрес", "адрес проживания",
    "дата рождения", "день рождения", "д р", "паспорт", "email", "e mail",
    "почта", "электронная почта", "эл почта", "родители", "родитель",
]

HEADER_SCAN_ROWS = 25


def norm(text):
    """Для сравнения: строчные, «ё» как «е», буквы и цифры, «№» как «номер»."""
    value = str(text or "").casefold().replace("ё", "е")
    value = value.replace("№", " номер ")
    value = re.sub(r"[^0-9a-zа-я]+", " ", value)

    return " ".join(value.split())


def _score(header, synonym):
    """3 — совпало целиком; 2 — синоним целым словом внутри заголовка."""
    if header == synonym:
        return 3

    if f" {synonym} " in f" {header} ":
        return 2

    return 0


def _synonyms(kind):
    spec = SPECS[kind]

    return {
        target: [norm(item) for item in items]
        for target, items in spec["synonyms"].items()
    }


_SYNONYMS = {kind: _synonyms(kind) for kind in SPECS}
_PERSONAL = [norm(item) for item in PERSONAL]


def targets_of(kind):
    """Все цели загрузки: настоящие заголовки и дополнительные («Время»)."""
    spec = SPECS[kind]

    return list(spec["headers"]) + list(spec["extra"])


def match_columns(kind, headers):
    """{цель: номер столбца} для типа kind по заголовкам headers."""
    normalized = [norm(header) for header in headers]
    candidates = []

    for target, synonyms in _SYNONYMS[kind].items():
        for column, header in enumerate(normalized):
            if not header:
                continue

            best = max(
                ((_score(header, synonym), len(synonym)) for synonym in synonyms),
                default=(0, 0),
            )

            if best[0]:
                candidates.append((-best[0], -best[1], column, target))

    candidates.sort()
    mapping = {}
    taken = set()

    for _score_value, _length, column, target in candidates:
        if target in mapping or column in taken:
            continue

        mapping[target] = column
        taken.add(column)

    return mapping


def missing_required(kind, mapping):
    """Обязательные цели, для которых столбца нет."""
    required = list(SPECS[kind]["required"])

    # «Время» одной ячейкой («8:30–10:00») заменяет начало и конец
    if kind == "bells" and "Время" in mapping:
        required = [name for name in required if name not in ("Начало", "Конец")]

    return [name for name in required if name not in mapping]


def header_hits(row):
    """Сколько ячеек строки похожи на заголовки известных столбцов."""
    hits = 0

    for cell in row:
        text = norm(cell)

        if not text:
            continue

        found = any(
            _score(text, synonym)
            for synonyms in _SYNONYMS.values()
            for items in synonyms.values()
            for synonym in items
        ) or any(_score(text, item) for item in _PERSONAL)

        if found:
            hits += 1

    return hits


def find_header_row(rows):
    """Номер строки с заголовками или None."""
    best, best_hits = None, 0
    width = max((len(row) for row in rows), default=0)

    for index, row in enumerate(rows[:HEADER_SCAN_ROWS]):
        hits = header_hits(row)

        if hits > best_hits:
            best, best_hits = index, hits

    if best is None:
        return None

    if best_hits < 2 and width > 1:
        return None

    return best


def guess_kind(headers):
    """(тип или None, {цель: столбец}) по заголовкам."""
    best_kind, best_map, best_key = None, {}, (0, 0)

    for kind in SPECS:
        mapping = match_columns(kind, headers)

        if missing_required(kind, mapping):
            continue

        key = (len(mapping), SPECS[kind]["weight"])

        if key > best_key:
            best_kind, best_map, best_key = kind, mapping, key

    return best_kind, best_map


def auto_plan(table):
    """План по умолчанию: заголовок, тип и столбцы определены автоматически."""
    header_row = find_header_row(table.rows)

    if header_row is None:
        return {"kind": None, "header_row": None, "map": {}, "auto": True}

    kind, mapping = guess_kind(table.rows[header_row])

    return {
        "kind": kind, "header_row": header_row, "map": mapping, "auto": True,
    }


def plan_for_kind(table, kind, header_row=None):
    """План для выбранного человеком типа: столбцы подбираются заново."""
    if header_row is None:
        header_row = find_header_row(table.rows)

    if header_row is None:
        header_row = 0

    mapping = match_columns(kind, table.rows[header_row]) if kind else {}

    return {
        "kind": kind, "header_row": header_row, "map": mapping, "auto": False,
    }


def is_personal_header(text):
    """Похож ли заголовок на столбец с личными данными (ИИН, телефон…)."""
    value = norm(text)

    return bool(value) and any(_score(value, item) for item in _PERSONAL)


def personal_columns(table, plan):
    """Заголовки столбцов с личными данными (они не загружаются)."""
    header_row = plan.get("header_row")

    if header_row is None:
        return []

    used = set(plan.get("map", {}).values())
    found = []

    for column, header in enumerate(table.rows[header_row]):
        if column in used or not header:
            continue

        text = norm(header)

        if any(_score(text, item) for item in _PERSONAL):
            found.append(header)

    return found


# ---------------------------------------------------------------------------
# Значения
# ---------------------------------------------------------------------------

_ROMAN = {"i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5, "vi": 6, "vii": 7,
          "viii": 8, "ix": 9, "x": 10}

_WEEKDAYS = {
    "1": ("пн", "пон", "понедельник", "mon", "monday"),
    "2": ("вт", "вто", "вторник", "tue", "tuesday"),
    "3": ("ср", "сре", "среда", "среду", "wed", "wednesday"),
    "4": ("чт", "чет", "четверг", "thu", "thursday"),
    "5": ("пт", "пят", "пятница", "пятницу", "fri", "friday"),
    "6": ("сб", "суб", "суббота", "субботу", "sat", "saturday"),
}
_WEEKDAY_LOOKUP = {
    word: number for number, words in _WEEKDAYS.items() for word in words
}

_WEEKS = {
    "": "", "каждая": "каждая", "каждую": "каждая", "обе": "каждая",
    "еженедельно": "каждая", "всегда": "каждая", "все": "каждая",
    "каждую неделю": "каждая", "каждая неделя": "каждая",
    "верхняя": "верхняя", "верх": "верхняя", "верхн": "верхняя",
    "числитель": "верхняя", "числ": "верхняя", "чис": "верхняя",
    "нижняя": "нижняя", "низ": "нижняя", "нижн": "нижняя",
    "знаменатель": "нижняя", "знам": "нижняя",
}


def norm_int(text):
    """Целое из «1», «1.0», «1 пара», «№3», «II»; иначе текст как был."""
    value = str(text or "").strip()

    if not value:
        return value

    if re.fullmatch(r"\d{1,3}([.,]0+)?", value):
        return str(int(re.split(r"[.,]", value)[0]))

    lowered = value.casefold().strip(" .")

    if lowered in _ROMAN:
        return str(_ROMAN[lowered])

    numbers = re.findall(r"\d+", value)

    if len(numbers) == 1 and len(numbers[0]) <= 3:
        return str(int(numbers[0]))

    first = lowered.split()[0] if lowered.split() else ""

    if first in _ROMAN and len(lowered.split()) <= 3:
        return str(_ROMAN[first])

    return value


def norm_weekday(text):
    """«Пн», «понедельник», 1 -> «1»…«6»; непонятное остаётся как было."""
    value = str(text or "").strip()
    word = norm(value)

    if word in _WEEKDAY_LOOKUP:
        return _WEEKDAY_LOOKUP[word]

    if re.fullmatch(r"[1-7]([.,]0+)?", value):
        return value[0]

    return value


def norm_week(text):
    value = norm(text)

    return _WEEKS.get(value, str(text or "").strip())


def norm_bell_kind(text):
    value = norm(text)

    if value in ("пара", "урок", "занятие", "лекция", "pair", "lesson"):
        return PAIR

    if value in ("перемена", "перерыв", "break"):
        return BREAK

    return str(text or "").strip()


_TIME_RE = re.compile(r"^(\d{1,2})[:.\-hч ](\d{2})(?:[:.](\d{2}))?$")
_RANGE_RE = re.compile(
    r"^(\d{1,2}[:.]\d{2})(?::\d{2})?\s*(?:-|–|—|−|до)\s*(\d{1,2}[:.]\d{2})(?::\d{2})?$"
)


def norm_time(text):
    """«8.30», «8:30:00», «0,354» (доля суток) -> «08:30»."""
    value = str(text or "").strip()

    if not value:
        return value

    match = _TIME_RE.match(value)

    if match:
        hours, minutes = int(match.group(1)), int(match.group(2))

        if hours < 24 and minutes < 60:
            return f"{hours:02d}:{minutes:02d}"

        return value

    if re.fullmatch(r"0[.,]\d+", value):
        total = round(float(value.replace(",", ".")) * 1440)
        hours, minutes = divmod(total, 60)

        if hours < 24:
            return f"{hours:02d}:{minutes:02d}"

    return value


def split_time_range(text):
    """«8:30–10:00» -> («08:30», «10:00»); None, если это не промежуток."""
    match = _RANGE_RE.match(str(text or "").strip())

    if not match:
        return None

    start = norm_time(match.group(1))
    end = norm_time(match.group(2))

    return start, end


def _course_from_name(name):
    match = re.search(r"(\d)\d\d$", str(name or "").strip())

    return match.group(1) if match else ""


course_from_name = _course_from_name


_NORMALIZERS = {
    ("bells", "Вид"): norm_bell_kind,
    ("bells", "Смена"): norm_int,
    ("bells", "Номер"): norm_int,
    ("bells", "Начало"): norm_time,
    ("bells", "Конец"): norm_time,
    ("groups", "Курс"): norm_int,
    ("groups", "Смена"): norm_int,
    ("pairs", "Курс"): norm_int,
    ("schedule", "День недели"): norm_weekday,
    ("schedule", "Номер пары"): norm_int,
    ("schedule", "Неделя"): norm_week,
}

# Пустое значение в ячейке продолжает значение выше (объединённые ячейки)
_FILL_DOWN = {"schedule": ("Группа", "День недели")}


def convert(table, plan):
    """Строки таблицы в виде, который понимает загрузка CSV.

    Возвращает (rows, notes): rows — [(номер строки в файле, {заголовок:
    значение или None})]; None значит «не менять то, что уже в базе».
    notes — пояснения, что было сделано («курс взят из названия группы»).
    """
    kind = plan.get("kind")
    header_row = plan.get("header_row")

    if kind not in SPECS or header_row is None:
        return [], []

    spec = SPECS[kind]
    mapping = plan.get("map", {})
    notes = []
    rows = []
    seen = set()
    duplicates = 0
    filled = 0
    from_name = 0
    previous = {}

    for index in range(header_row + 1, len(table.rows)):
        source = table.rows[index]
        data = {}

        for target in spec["headers"]:
            column = mapping.get(target)

            if column is None:
                if target in spec["defaults"]:
                    data[target] = spec["defaults"][target]
                elif target in spec["untouched"]:
                    data[target] = None
                else:
                    data[target] = ""

                continue

            value = source[column] if column < len(source) else ""
            data[target] = value

        # «Время» одной ячейкой
        if kind == "bells" and "Время" in mapping:
            column = mapping["Время"]
            cell = source[column] if column < len(source) else ""
            span = split_time_range(cell)

            if span and "Начало" not in mapping and "Конец" not in mapping:
                data["Начало"], data["Конец"] = span

        # Заполнение вниз
        for target in _FILL_DOWN.get(kind, ()):
            if target in mapping:
                if data[target]:
                    previous[target] = data[target]
                elif previous.get(target):
                    data[target] = previous[target]
                    filled += 1

        for target, value in list(data.items()):
            function = _NORMALIZERS.get((kind, target))

            if function and value:
                data[target] = function(value)

        if kind == "groups" and not data["Курс"]:
            course = _course_from_name(data["Название"])

            if course:
                data["Курс"] = course
                from_name += 1

        # Строка, где во всех нужных столбцах пусто, — мусор (подписи, итоги)
        if not any(
            (source[column] if column < len(source) else "")
            for column in mapping.values()
        ):
            continue

        key = tuple(data.get(name) for name in spec["headers"])

        if key in seen:
            duplicates += 1
            continue

        seen.add(key)
        line = table.lines[index] if index < len(table.lines) else index + 1
        rows.append((line, data))

    if duplicates:
        notes.append(f"Одинаковых строк пропущено: {duplicates}.")

    if filled:
        notes.append(
            f"Пустых ячеек группы или дня заполнено значением сверху: {filled}."
        )

    if from_name:
        notes.append(
            f"Курс не был указан в {from_name} строках: взят из названия группы."
        )

    absent = [name for name in spec["defaults"] if name not in mapping]

    for name in absent:
        notes.append(
            f"Столбца «{name}» нет: везде принято «{spec['defaults'][name]}»."
        )

    return rows, notes
