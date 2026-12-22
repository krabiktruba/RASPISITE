"""Типы оценок: стартовый набор, правила, разбор формы и предпросмотр формулы.

Вес типа — доля типа в итоговой оценке, в процентах. Идея из твоих ответов
(C12.3): обычных оценок много, и вместе они весят, скажем, 25%; экзамен один
и весит 50%. Поэтому вес задан типу целиком, а не каждой оценке: оценки одного
типа сначала усредняются, потом среднее умножается на долю типа. Сам расчёт —
diary/grading.py; здесь веса хранятся, редактируются и показываются.
"""

from schedule.palette import fix_color, tones
from schedule.tags import color_or_default

from .models import (
    MAX_WEIGHT,
    TYPE_COMPUTED,
    TYPE_CREDIT,
    TYPE_SCORE,
    GradeType,
)

# Код типа, который стоит у оценок без явного типа и который нельзя скрыть
REGULAR = "regular"

# Экзамен и его пересдача (раунд 73): в расчёте берётся лучший результат
EXAM = "exam"
RETAKE = "retake"

# Типы, с которыми записываются результаты экзаменационных событий (даты без
# занятий): их оценки идут в итоги предмета, хотя столбца-занятия у них нет
RESULT_CODES = (EXAM, RETAKE, "coursework", "credit")

NAME_MAX = 60
DESCRIPTION_MAX = 200

# Стартовые типы. Цвета уже прошли через palette.fix_color. Веса баллов в
# сумме дают 100: 50% — текущий контроль, 50% — экзамен. Курсовой и зачёт в
# среднюю не входят (0), «итоговая» считается по формуле. Всё меняется в
# конструкторе.
INITIAL_TYPES = (
    {
        "code": REGULAR, "name": "Обычная", "color": "#666666", "weight": 20,
        "behavior": TYPE_SCORE,
        "description": "Оценка за ответ на занятии, работу в классе.",
    },
    {
        "code": "test", "name": "Контрольная", "color": "#df8020",
        "weight": 10, "behavior": TYPE_SCORE,
        "description": "Контрольная работа по пройденной теме.",
    },
    {
        "code": "lab", "name": "Лабораторная / практическая",
        "color": "#3ac571", "weight": 10, "behavior": TYPE_SCORE,
        "description": "Лабораторная или практическая работа.",
    },
    {
        "code": "selfwork", "name": "Самостоятельная", "color": "#dfb120",
        "weight": 10, "behavior": TYPE_SCORE,
        "description": "Самостоятельная работа.",
    },
    {
        "code": "coursework", "name": "Курсовой", "color": "#5a20df",
        "weight": 0, "behavior": TYPE_SCORE,
        "description": "Курсовая работа или проект; в среднюю не входит.",
    },
    {
        "code": "exam", "name": "Экзамен", "color": "#205cdf", "weight": 50,
        "behavior": TYPE_SCORE,
        "description": "Результат экзамена; он один за семестр.",
    },
    {
        "code": "credit", "name": "Зачёт", "color": "#20dfce", "weight": 0,
        "behavior": TYPE_CREDIT,
        "description": "Зачёт / не зачёт: только по зачётным предметам.",
    },
    {
        "code": "final", "name": "Итоговая за семестр", "color": "#df207e",
        "weight": 0, "behavior": TYPE_COMPUTED,
        "description": "Считается по формуле из долей типов, вручную не ставится.",
    },
)


def ensure_initial_types():
    """Создаёт недостающие стартовые типы (по коду); существующие не трогает."""
    have = set(
        GradeType.objects.exclude(code="").values_list("code", flat=True)
    )
    names = {name.lower() for name in GradeType.objects.values_list(
        "name", flat=True)}
    created = 0

    for position, item in enumerate(INITIAL_TYPES, start=1):
        if item["code"] in have:
            continue

        name = item["name"]

        # Имя уже занято чужим типом: добавляем пометку, а не падаем
        while name.lower() in names:
            name += " (стартовый)"

        GradeType.objects.create(**{**item, "name": name, "position": position})
        names.add(name.lower())
        created += 1

    return created


def type_by_code(code):
    """Системный тип оценки по коду; недостающий создаётся.

    Тип пересдачи заводится скрытым: баллы с ним ставит только раздел
    экзаменов, в списках выбора журнала его нет, веса у него нет (он
    заменяет экзамен, если выше).
    """
    found = GradeType.objects.filter(code=code).first()

    if found is not None:
        return found

    if code == RETAKE:
        name = "Пересдача экзамена"

        while GradeType.objects.filter(name__iexact=name).exists():
            name += " (стартовый)"

        return GradeType.objects.create(
            code=RETAKE, name=name, color="#205cdf", weight=0,
            behavior=TYPE_SCORE, is_hidden=True,
            position=len(INITIAL_TYPES) + 1,
            description="Баллы за пересдачу; идёт в расчёт, если выше экзамена.",
        )

    ensure_initial_types()

    return GradeType.objects.get(code=code)


def default_type():
    """Тип «обычная»: его получают оценки без явного типа."""
    found = GradeType.objects.filter(code=REGULAR).first()

    if found is None:
        ensure_initial_types()
        found = GradeType.objects.get(code=REGULAR)

    return found


def options_for(types, keep=None):
    """Типы для выбора из уже загруженного списка (без запроса в базу).

    Подходят типы с баллами, не скрытые. keep — тип, который уже стоит у
    столбца: он остаётся в списке, даже если скрыт.
    """
    result = [
        item for item in types
        if item.behavior == TYPE_SCORE and (not item.is_hidden or item == keep)
    ]

    if keep is not None and keep.behavior == TYPE_SCORE and keep not in result:
        result.append(keep)

    return sorted(result, key=lambda item: (item.position, item.type_id))


def selectable_types(keep=None):
    """Типы, которые можно выбрать для оценок баллами (запрос в базу)."""
    return options_for(GradeType.objects.all(), keep)


def tone_style(grade_type):
    """Строка style с цветами типа: --type-base, --type-soft, --type-ink."""
    color = color_or_default(grade_type.color if grade_type else "")

    try:
        parts = tones(color)
    except ValueError:
        parts = tones(color_or_default(""))

    return (
        f"--type-base: {parts['base']}; --type-soft: {parts['soft']}; "
        f"--type-ink: {parts['ink']}"
    )


def mark_marker(mark):
    """Метка типа для ячейки оценки: (style, подсказка) или ("", "").

    Метка нужна только оценкам баллами с типом, отличным от «обычной»:
    обычных большинство, и точка у каждой была бы шумом. Тип берётся из
    mark.grade_type, поэтому выборка оценок должна идти с select_related.
    """
    if mark is None or mark.kind != "score" or mark.grade_type_id is None:
        return "", ""

    grade_type = mark.grade_type

    if grade_type.code == REGULAR:
        return "", ""

    return tone_style(grade_type), type_hint(grade_type)


def type_hint(grade_type):
    """Подсказка при наведении на цвет: название, описание и вес типа."""
    if grade_type is None:
        return ""

    lines = [grade_type.name]

    if grade_type.description:
        lines.append(grade_type.description)

    if grade_type.behavior == TYPE_SCORE and grade_type.weight:
        lines.append(f"Вес: {grade_type.weight}%")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Форма конструктора
# ---------------------------------------------------------------------------

def clean_type_form(data, instance=None):
    """Проверяет поля формы типа: (значения, {поле: ошибка}).

    instance — редактируемый тип. У стартового типа поведение и код не
    меняются; название менять можно.
    """
    errors = {}
    values = {}

    name = " ".join((data.get("name") or "").split())

    if not name:
        errors["name"] = "Введите название типа."
    elif len(name) > NAME_MAX:
        errors["name"] = f"Название не длиннее {NAME_MAX} знаков."
    else:
        same = GradeType.objects.filter(name__iexact=name)

        if instance is not None:
            same = same.exclude(pk=instance.pk)

        if same.exists():
            errors["name"] = "Тип с таким названием уже есть."

    values["name"] = name

    description = " ".join((data.get("description") or "").split())

    if len(description) > DESCRIPTION_MAX:
        errors["description"] = f"Описание не длиннее {DESCRIPTION_MAX} знаков."

    values["description"] = description

    try:
        values["color"] = fix_color(data.get("color"))
    except ValueError as error:
        errors["color"] = str(error)

    raw_weight = (data.get("weight") or "").strip().rstrip("%").strip()

    if not raw_weight:
        raw_weight = "0"

    if not (raw_weight.isascii() and raw_weight.isdigit()):
        errors["weight"] = f"Вес — целое число процентов от 0 до {MAX_WEIGHT}."
    else:
        weight = int(raw_weight)

        if weight > MAX_WEIGHT:
            errors["weight"] = f"Вес не больше {MAX_WEIGHT}%."
        else:
            values["weight"] = weight

    return values, errors


def delete_blocker(grade_type):
    """Почему тип нельзя удалить (текст) или пустая строка, если можно."""
    if grade_type.is_system:
        return "Стартовый тип не удаляют: его можно скрыть."

    count = grade_type.marks.count()

    if count:
        return (
            f"По типу уже поставлено оценок: {count}. Скройте тип, и новые "
            "оценки с ним ставиться не будут."
        )

    return ""


def hide_blocker(grade_type):
    """Почему тип нельзя скрыть или пустая строка."""
    if grade_type.code == REGULAR:
        return "«Обычную» скрыть нельзя: она стоит у оценок без типа."

    return ""


# ---------------------------------------------------------------------------
# Предпросмотр формулы
# ---------------------------------------------------------------------------

def formula_preview(types):
    """Доли типов в итоговой: части, сумма и признак «сумма = 100%».

    В формулу входят типы с баллами и ненулевым весом (скрытые тоже: по ним
    остались оценки). Зачёт и считаемые типы в ней не участвуют.
    """
    parts = [
        {
            "name": item.name,
            "weight": item.weight,
            "hidden": item.is_hidden,
            "style": tone_style(item),
        }
        for item in types
        if item.behavior == TYPE_SCORE and item.weight > 0
    ]
    total = sum(part["weight"] for part in parts)

    return {
        "parts": parts,
        "total": total,
        "ok": total == MAX_WEIGHT,
        "text": " + ".join(
            f"{part['name']} {part['weight']}%" for part in parts
        ),
    }
