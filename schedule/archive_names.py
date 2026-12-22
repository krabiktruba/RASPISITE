"""Год выпуска из названия группы («ПО-407 (вып. 2027)»). Без Django (раунд 85)."""

import re

GRADUATED = re.compile(r"\(вып\. (\d{4})\)\s*$")


def graduated_year(name):
    """Год выпуска из названия или None."""
    match = GRADUATED.search(name or "")

    return int(match.group(1)) if match else None


def keep_until(year, years):
    """Год, по который группу хранят: выпуск 2027 и 5 лет → 2032."""
    return year + years
