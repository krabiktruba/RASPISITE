"""Цвета настраиваемых элементов (периоды и другие, что задаёт админ).

Админ выбирает только оттенок. Насыщенность и яркость сайт задаёт сам, заранее:
так любой выбор выглядит опрятно и одинаково, а белый текст и светлые
подложки всегда читаются. Серые цвета остаются серыми (нейтральными).
"""

import colorsys

from .tags import normalize_color

BASE_LIGHTNESS = 0.50   # цвет полоски, точки, рамки
NEUTRAL_LIGHTNESS = 0.40
SOFT_LIGHTNESS = 0.92   # светлая подложка
INK_LIGHTNESS = 0.22    # тёмный текст того же оттенка
SATURATION_MIN = 0.45
SATURATION_MAX = 0.75
NEUTRAL_BELOW = 0.12    # насыщенность ниже этой считается серым

# Предустановки для периодов: ключ, подпись, исходный цвет (оттенок)
PERIOD_PRESETS = (
    ("break", "Каникулы", "#5b6472"),
    ("practice", "Практика", "#3b9be0"),
    ("session", "Сессия", "#2f9e5b"),
    ("holiday", "Праздник", "#e8b923"),
)


def _to_hls(value):
    red, green, blue = (int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))

    return colorsys.rgb_to_hls(red, green, blue)


def _to_hex(hue, lightness, saturation):
    red, green, blue = colorsys.hls_to_rgb(hue, lightness, saturation)

    return "#" + "".join(f"{round(part * 255):02x}" for part in (red, green, blue))


def _saturation(saturation):
    return min(max(saturation, SATURATION_MIN), SATURATION_MAX)


def fix_color(value):
    """Цвет с заранее заданными яркостью и насыщенностью (#rrggbb).

    Неверный цвет вызывает ValueError.
    """
    hue, _lightness, saturation = _to_hls(normalize_color(value))

    if saturation < NEUTRAL_BELOW:
        return _to_hex(0, NEUTRAL_LIGHTNESS, 0)

    return _to_hex(hue, BASE_LIGHTNESS, _saturation(saturation))


def tones(value):
    """Три тона одного оттенка: base (полоска), soft (подложка), ink (текст)."""
    hue, _lightness, saturation = _to_hls(normalize_color(value))

    if saturation < NEUTRAL_BELOW:
        return {
            "base": _to_hex(0, NEUTRAL_LIGHTNESS, 0),
            "soft": _to_hex(0, SOFT_LIGHTNESS, 0),
            "ink": _to_hex(0, INK_LIGHTNESS, 0),
        }

    strength = _saturation(saturation)

    return {
        "base": _to_hex(hue, BASE_LIGHTNESS, strength),
        "soft": _to_hex(hue, SOFT_LIGHTNESS, strength),
        "ink": _to_hex(hue, INK_LIGHTNESS, strength),
    }
