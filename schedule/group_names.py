"""Название группы: две заглавные русские буквы, дефис, три цифры (ПО-107).

Первая цифра — курс, две последние — порядковый номер группы (01–99).
Латиница не принимается: латинская «A» или «O» неотличимы на глаз от
русских, и две «одинаковые» группы оказались бы разными.
"""

import re

GROUP_NAME_RE = re.compile(r"^[А-ЯЁ]{2}-(\d)(\d{2})$")

FORMAT_HINT = (
    "Название группы — две заглавные русские буквы, дефис и три цифры, "
    "например ПО-107."
)


def is_standard_name(name):
    """Соответствует ли название принятому образцу (курс не проверяется)."""
    match = GROUP_NAME_RE.match(name or "")

    return bool(match) and match.group(2) != "00" and match.group(1) != "0"


def check_group_name(name, course_id=None):
    """Проверяет название. Бросает ValueError с текстом для пользователя.

    Курс сверяется только с первой цифрой названия: ПО-107 — первый курс.
    Если курс не выбран (None), проверяется один образец.
    """
    name = (name or "").strip()

    if not GROUP_NAME_RE.match(name):
        raise ValueError(FORMAT_HINT)

    if not is_standard_name(name):
        raise ValueError(
            "Порядковый номер группы — от 01 до 99, первая цифра — курс "
            "(от 1)."
        )

    if course_id is not None and int(name[3]) != course_id:
        raise ValueError(
            f"Первая цифра названия ({name[3]}) не совпадает с выбранным "
            f"курсом ({course_id})."
        )

    return name


# ---------------------------------------------------------------------------
# Название собирается из факультета, курса и номера (раунд 86)
# ---------------------------------------------------------------------------

NUMBER_HINT = "Номер группы — число от 01 до 99."


def parse_number(raw):
    """«7», «07» → 7. Бросает ValueError с текстом для пользователя."""
    text = str(raw if raw is not None else "").strip()

    if not text.isdigit() or len(text) > 2 or not 1 <= int(text) <= 99:
        raise ValueError(NUMBER_HINT)

    return int(text)


def make_name(code, course_id, number):
    """ПО + 2 + 7 → «ПО-207»."""
    return f"{code}-{course_id}{number:02d}"


def suffix_of(name):
    """Три цифры названия («ПО-207» → «207») или None."""
    match = GROUP_NAME_RE.match(name or "")

    return match.group(1) + match.group(2) if match else None


def number_owner(course_id, number, exclude_pk=None):
    """Группа, которая уже занимает этот номер, или None.

    Три цифры (курс и номер) не повторяются у разных факультетов: ПО-207 и
    ЮР-207 вместе быть не могут. А ПО-104 и ПО-204 — могут: курсы разные.
    """
    from .models import Group

    owners = Group.objects.filter(
        group_name__regex=rf"-{course_id}{number:02d}$"
    )

    if exclude_pk is not None:
        owners = owners.exclude(pk=exclude_pk)

    return owners.order_by("group_id").first()


def owner_text(owner, course_id, number):
    return (
        f"Номер {course_id}{number:02d} уже занят группой "
        f"{owner.group_name}: у разных факультетов номера не повторяются."
    )
