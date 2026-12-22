"""Как понять, что две записи — это один и тот же человек или одна группа.

Для умной загрузки (раунд 78): в файле написано «иванов и.и.», а в базе
«Иванов Иван Иванович»; в файле латинская «PO-107» или «по 107», а в базе
«ПО-107». Эти функции дают «ключ»: у одинаковых по смыслу записей он
одинаков. Модуль не зависит от Django.
"""

import re

# Латинские буквы, неотличимые на глаз от русских
LOOKALIKES = str.maketrans({
    "a": "а", "b": "в", "c": "с", "e": "е", "h": "н", "k": "к", "m": "м",
    "o": "о", "p": "р", "t": "т", "x": "х", "y": "у",
})

_DASHES = "‐‑‒–—―−"


def fold(text):
    """Строчные буквы, «ё» как «е», латиница-двойники как русские, один тип
    тире, одиночные пробелы."""
    text = str(text or "").replace("\xa0", " ")
    text = text.casefold().replace("ё", "е")

    for dash in _DASHES:
        text = text.replace(dash, "-")

    return " ".join(text.translate(LOOKALIKES).split())


def person_key(name):
    """(фамилия, инициалы) без учёта регистра, точек и пробелов.

    «Иванов Иван Иванович», «иванов и. и.», «Иванов И.И.» -> («иванов», «ии»).
    Одно слово — только фамилия.
    """
    words = re.findall(r"[^\W\d_]+", fold(name))

    if not words:
        return ("", "")

    return (words[0], "".join(word[0] for word in words[1:]))


def exact_key(name):
    """Ключ для точного совпадения: те же слова, без различия регистра."""
    return fold(name)


def group_key(name):
    """Ключ группы: без пробелов, тире и регистра, латиница как русская."""
    text = fold(name)

    return re.sub(r"[\s\-]+", "", text)


_GROUP_PARTS = re.compile(r"^([^\W\d_]{2})\W*?(\d{3})$")


def format_group_name(name):
    """Приводит название группы к образцу «ПО-107», если оно на него
    похоже («по 107», «PO107», «ПО–107»); иначе возвращает как есть
    (с чистыми пробелами)."""
    plain = " ".join(str(name or "").replace("\xa0", " ").split())
    match = _GROUP_PARTS.match(fold(plain).replace(" ", ""))

    if not match:
        return plain

    return f"{match.group(1).upper()}-{match.group(2)}"
