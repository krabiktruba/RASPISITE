"""Перевод баллов 0–100 в пятибалльную оценку (раунд 78).

Пока для практики. Границы одни на весь сайт. Модуль не зависит от Django.

    90–100 -> 5,  70–89 -> 4,  50–69 -> 3,  ниже 50 -> 2
"""

# (наименьший балл, оценка) от большего к меньшему: значения по умолчанию.
# Администратор меняет их в Кузне → «Настройки и сверка» (раунд 85): тогда
# вместо них действуют границы из bounds_provider (его подключает
# site_settings.connect()). Без подключения — эти, модуль от Django не зависит.
DEFAULT_BOUNDS = ((90, 5), (70, 4), (50, 3))
FIVE_BOUNDS = DEFAULT_BOUNDS
FIVE_LOWEST = 2

bounds_provider = None

FIVE_WORDS = {
    5: "отлично",
    4: "хорошо",
    3: "удовлетворительно",
    2: "неудовлетворительно",
}


def five_point(score):
    """Оценка по пятибалльной шкале; None, если баллов нет или они не число."""
    if score is None or isinstance(score, bool):
        return None

    try:
        value = float(score)
    except (TypeError, ValueError):
        return None

    table = bounds_provider() if bounds_provider else FIVE_BOUNDS

    for low, mark in table:
        if value >= low:
            return mark

    return FIVE_LOWEST


def five_word(score):
    """«отлично», «хорошо»…; пусто, если баллов нет."""
    mark = five_point(score)

    return FIVE_WORDS.get(mark, "")


def score_text(score):
    """«92 из 100 (5, отлично)» для текста; пусто, если баллов нет."""
    mark = five_point(score)

    if mark is None:
        return ""

    return f"{score} из 100 ({mark}, {FIVE_WORDS[mark]})"
