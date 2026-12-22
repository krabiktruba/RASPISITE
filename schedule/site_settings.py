"""Настройки сайта, которые меняет администратор (раунд 85).

Как решено (твой ответ: листа вопросов администрации не будет): значения по
умолчанию поставил я, их можно менять в Кузне → «Настройки и сверка».
Хранятся только изменённые значения (модель SiteSetting); пока строки нет,
действует DEFAULT. Календарь, семестры, каникулы и звонки живут в своих
разделах Кузни, здесь — то, что раньше было зашито в код.

Читать значение: site_settings.get("move_window_days").
"""

import time
from dataclasses import dataclass

from . import score_scale
from .limits import MOVE_WINDOW_DAYS

CACHE_SECONDS = 5

FIVE_5 = "five_5_from"
FIVE_4 = "five_4_from"
FIVE_3 = "five_3_from"
MOVE_WINDOW = "move_window_days"
MARK_EDIT_DAYS = "mark_edit_days"
ARCHIVE_YEARS = "archive_years"


@dataclass(frozen=True)
class Definition:
    key: str
    section: str
    label: str
    hint: str
    default: int
    low: int
    high: int
    unit: str = ""


DEFINITIONS = (
    Definition(
        FIVE_5, "Оценки", "«5» — от скольки баллов",
        "Перевод баллов 0–100 в пятибалльную оценку (практика, итоги). "
        "Должно быть больше, чем для «4».",
        score_scale.DEFAULT_BOUNDS[0][0], 2, 100, "баллов",
    ),
    Definition(
        FIVE_4, "Оценки", "«4» — от скольки баллов",
        "Должно быть больше, чем для «3».",
        score_scale.DEFAULT_BOUNDS[1][0], 1, 99, "баллов",
    ),
    Definition(
        FIVE_3, "Оценки", "«3» — от скольки баллов",
        "Ниже этого числа — «2».",
        score_scale.DEFAULT_BOUNDS[2][0], 1, 98, "баллов",
    ),
    Definition(
        MARK_EDIT_DAYS, "Оценки", "Сколько дней после занятия преподаватель "
        "может править оценки",
        "0 — без ограничения (как было). После срока оценки правит только "
        "администратор. Закрытие предмета (конец семестра) работает отдельно.",
        0, 0, 366, "дней",
    ),
    Definition(
        MOVE_WINDOW, "Расписание", "Окно переноса пары кликом",
        "Кликом пару можно перенести не дальше чем на столько дней вперёд; "
        "дальше — через форму переноса.",
        MOVE_WINDOW_DAYS, 1, 366, "дней",
    ),
    Definition(
        ARCHIVE_YEARS, "Архив", "Сколько лет хранить выпускные группы",
        "Страница «Архив выпускников» показывает, у каких групп срок хранения "
        "вышел. Сайт ничего не удаляет сам: решение за администратором.",
        5, 1, 75, "лет",
    ),
)

BY_KEY = {definition.key: definition for definition in DEFINITIONS}

_cache = {"at": 0.0, "values": {}}


def clear_cache():
    _cache["at"] = 0.0
    _cache["values"] = {}


def _stored():
    from .models import SiteSetting

    now = time.monotonic()

    if now - _cache["at"] > CACHE_SECONDS or not _cache["at"]:
        _cache["values"] = dict(SiteSetting.objects.values_list("key", "value"))
        _cache["at"] = now

    return _cache["values"]


def get(key):
    """Действующее значение настройки (хранимое или по умолчанию)."""
    definition = BY_KEY[key]
    value = _stored().get(key)

    if value is None or not definition.low <= value <= definition.high:
        return definition.default

    return value


def current():
    """{ключ: значение} всех настроек."""
    return {definition.key: get(definition.key) for definition in DEFINITIONS}


def bounds():
    """Границы пятибалльной шкалы ((90, 5), (70, 4), (50, 3)) для score_scale."""
    values = current()
    result = ((values[FIVE_5], 5), (values[FIVE_4], 4), (values[FIVE_3], 3))
    ordered = result[0][0] > result[1][0] > result[2][0]

    return result if ordered else score_scale.DEFAULT_BOUNDS


def validate(raw):
    """Разбирает присланные значения: ({ключ: число}, {ключ: ошибка}).

    Пустое поле — «вернуть стандартное значение» (в результате значения нет).
    """
    values = {}
    errors = {}

    for definition in DEFINITIONS:
        text = str(raw.get(definition.key, "")).strip()

        if text == "":
            continue

        if not text.lstrip("-").isdigit():
            errors[definition.key] = "Нужно целое число."
            continue

        number = int(text)

        if not definition.low <= number <= definition.high:
            errors[definition.key] = (
                f"От {definition.low} до {definition.high}."
            )
            continue

        values[definition.key] = number

    merged = {
        key: values.get(key, BY_KEY[key].default)
        for key in (FIVE_5, FIVE_4, FIVE_3)
    }

    if not {FIVE_5, FIVE_4, FIVE_3} & set(errors) and not (
        merged[FIVE_5] > merged[FIVE_4] > merged[FIVE_3]
    ):
        errors[FIVE_4] = (
            "Границы должны убывать: «5» больше «4», «4» больше «3»."
        )

    return values, errors


def save(raw, user_name=""):
    """Сохраняет настройки. Возвращает (изменения, ошибки).

    Строка, где значение равно стандартному или поле пустое, удаляется.
    Изменения — список (определение, было, стало) только по тем, что поменялись.
    """
    from django.db import transaction
    from django.utils import timezone

    from .models import SiteSetting

    values, errors = validate(raw)

    if errors:
        return [], errors

    before = current()
    changes = []

    with transaction.atomic():
        for definition in DEFINITIONS:
            number = values.get(definition.key)

            if number is None or number == definition.default:
                SiteSetting.objects.filter(key=definition.key).delete()
            else:
                SiteSetting.objects.update_or_create(
                    key=definition.key,
                    defaults={
                        "value": number,
                        "updated_at": timezone.now(),
                        "updated_by": user_name[:150],
                    },
                )

    clear_cache()
    after = current()

    for definition in DEFINITIONS:
        if before[definition.key] != after[definition.key]:
            changes.append(
                (definition, before[definition.key], after[definition.key])
            )

    return changes, {}


def rows():
    """Для страницы: определения с текущим значением и пометкой «изменено»."""
    values = current()

    return [
        {
            "definition": definition,
            "value": values[definition.key],
            "is_default": values[definition.key] == definition.default,
        }
        for definition in DEFINITIONS
    ]


def connect():
    """Подключает настройки к модулям, которые от Django не зависят."""
    score_scale.bounds_provider = bounds
