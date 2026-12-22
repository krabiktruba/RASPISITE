"""Экспорт и импорт данных Кузни в CSV.

Формат один и тот же в обе стороны: файл, который выдал экспорт, импорт
читает без правок. Произвольные CSV не принимаются: заголовки столбцов
должны совпадать с теми, что выдаёт экспорт.

Наборы данных (в порядке, в котором их удобно загружать):

    bells     — звонки: время пар и перемен по сменам;
    teachers  — преподаватели;
    groups    — группы (курс, смена, куратор, тег);
    pairs     — пары: предмет с преподавателем и группа, к которой пара
                привязана (общая пара — по строке на каждую группу; пара без
                группы записывается с пустой группой);
    schedule  — расписание: какая пара стоит в какой день и на какой паре.
                Столбцы «Неделя» (каждая / верхняя / нижняя) и «Кабинет»
                необязательны: в старых файлах без них пары идут каждую
                неделю, а кабинеты остаются как есть;
    diary     — оценки дневника (отдельная карточка Кузни; формат описан в
                diary/csv_marks.py). Загружается в двух режимах: «наложить»
                (записи из файла добавляются и обновляются, остальные
                остаются) и «заменить полностью» (все оценки удаляются и
                остаются только записи из файла).

Все наборы сразу выдаёт один ZIP (build_zip): внутри те же файлы, что и при
выгрузке по одному. Загружать их по-прежнему нужно по одному.

Файл: UTF-8 с BOM, разделитель «;» (так его открывает Excel). При загрузке
понимается и «,», а также кодировка Windows-1251 (Excel сохраняет в ней).

Импорт идёт по принципу «всё или ничего»: если в файле есть ошибки, не
сохраняется ни одна строка. Режим «только проверить» выполняет всё то же,
но в конце откатывает изменения. Ничего не удаляется: пустой набор строк
записи не стирает, а строки, которых нет в файле, остаются как были.
"""

import csv
import io
import zipfile
from datetime import datetime

from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Prefetch
from django.utils import timezone

from .dates import WEEKDAY_NAMES
from .group_names import (
    check_group_name,
    number_owner,
    owner_text,
)
from .limits import BREAK_COUNT, FIRST_PAIR, LAST_PAIR
from .models import (
    BreakHours,
    Course,
    Day,
    Group,
    GroupTag,
    Pair,
    PairGroup,
    Shift,
    StudyHours,
    Teacher,
    TeacherTag,
    Weekday,
)
from .rooms import clean_room, room_key
from .versions import current_start, current_starts
from .weeks import (
    MAX_SPLIT_CELLS_PER_DAY,
    WEEK_BY_NAME,
    WEEK_EVERY,
    WEEK_LABELS,
    WEEK_LOWER,
    WEEK_UPPER,
    split_limit_text,
)
from .weeks import (
    compatible as weeks_compatible,
)

DELIMITER = ";"
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_ROWS = 5000
# Оценок дневника много больше, чем строк справочников
DIARY_MAX_FILE_BYTES = 12 * 1024 * 1024
DIARY_MAX_ROWS = 100000

KIND_STUDY = "Пара"
KIND_BREAK = "Перемена"

BOM = "﻿"


class RowError(Exception):
    """Проблема в одной строке файла (текст попадёт в отчёт)."""


# ---------------------------------------------------------------------------
# Мелкие помощники
# ---------------------------------------------------------------------------

def _clean(value):
    """Строка без лишних пробелов по краям и внутри."""
    return " ".join(str(value or "").split())


def _need(data, column, limit=None):
    value = _clean(data[column])

    if not value:
        raise RowError(f"столбец «{column}» пуст")

    if limit and len(value) > limit:
        raise RowError(f"«{column}» длиннее {limit} символов")

    return value


def _number(data, column, low, high):
    raw = _clean(data[column])

    try:
        number = int(raw)
    except ValueError:
        raise RowError(f"«{column}» должно быть числом, а не «{raw}»") from None

    if not low <= number <= high:
        raise RowError(f"«{column}» должно быть от {low} до {high}")

    return number


def _time(data, column):
    raw = _clean(data[column])

    for pattern in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(raw, pattern).time()
        except ValueError:
            continue

    raise RowError(f"«{column}»: время «{raw}» нужно записать как ЧЧ:ММ")


def _one(queryset, missing, several):
    """Единственная запись из выборки или понятная ошибка."""
    items = list(queryset[:2])

    if not items:
        raise RowError(missing)

    if len(items) > 1:
        raise RowError(several)

    return items[0]


def _teacher(name):
    return _one(
        Teacher.objects.filter(teacher_name=name),
        f"преподаватель «{name}» не найден (сначала загрузите «Преподаватели»)",
        f"в базе несколько преподавателей «{name}», по ФИО не выбрать",
    )


def _group(name):
    return _one(
        Group.objects.filter(group_name=name),
        f"группа «{name}» не найдена (сначала загрузите «Группы»)",
        f"в базе несколько групп «{name}», по названию не выбрать",
    )


def _faculty(value):
    """Код или название -> факультет. Факультеты создаются только в Кузне."""
    value = _clean(value)

    found = GroupTag.objects.filter(code=value.upper()).first() or (
        GroupTag.objects.filter(tag_name__iexact=value).first()
    )

    if found is None:
        raise RowError(
            f"факультета «{value}» нет (сначала создайте его в Кузне: "
            f"код из двух букв, например ПО)"
        )

    return found


def _faculty_of_name(name):
    """Факультет по началу названия группы («ПО-207» → факультет с кодом ПО)."""
    code = name[:2]

    found = GroupTag.objects.filter(code=code).first()

    if found is None:
        raise RowError(
            f"название «{name}»: факультета с кодом «{code}» нет "
            f"(сначала создайте факультет в Кузне)"
        )

    return found


def _tag(model, value):
    """Название -> тег преподавателя (создаётся при необходимости).

    Тег группы здесь не создаётся: факультет без кода невозможен, их заводят
    только в Кузне. Пусто -> None. Если такой тег уже есть, берётся он
    (без учёта регистра).
    """
    if model is GroupTag:
        raise TypeError("факультеты создаются только в Кузне")

    value = _clean(value)

    if not value:
        return None

    if len(value) > 100:
        raise RowError(f"тег «{value}» слишком длинный")

    tag = model.objects.filter(tag_name__iexact=value).order_by("tag_id").first()

    if tag is None:
        tag = model.objects.create(tag_name=value)

    return tag


def _tag_text(tag):
    return tag.tag_name if tag else ""


def _weekday(data, column):
    raw = _clean(data[column])
    names = {WEEKDAY_NAMES[number].casefold(): number for number in range(1, 7)}

    if raw.casefold() in names:
        return names[raw.casefold()]

    if raw.isdigit() and 1 <= int(raw) <= 6:
        return int(raw)

    raise RowError(
        f"«{column}»: «{raw}» не учебный день (нужен понедельник–суббота)"
    )


def _duplicate(state, key, line):
    if key in state["seen"]:
        raise RowError(f"повторяет строку {state['seen'][key]}")

    state["seen"][key] = line


def _upsert(model, lookup, defaults, report):
    """Создаёт или обновляет запись; возвращает «created/updated/unchanged»."""
    obj = model.objects.filter(**lookup).first()

    if obj is None:
        model.objects.create(**lookup, **defaults)
        status = "created"

    elif any(getattr(obj, name) != value for name, value in defaults.items()):
        for name, value in defaults.items():
            setattr(obj, name, value)

        obj.save()
        status = "updated"

    else:
        status = "unchanged"

    report[status] += 1

    return status


# ---------------------------------------------------------------------------
# Наборы данных: экспорт
# ---------------------------------------------------------------------------

def _hhmm(value):
    return value.strftime("%H:%M")


def _export_bells():
    rows = [
        [KIND_STUDY, hours.shift_id, hours.pair_number,
         _hhmm(hours.pair_start_time), _hhmm(hours.pair_end_time)]
        for hours in StudyHours.objects.order_by("shift_id", "pair_number")
    ]

    rows += [
        [KIND_BREAK, hours.shift_id, hours.break_number,
         _hhmm(hours.break_start_time), _hhmm(hours.break_end_time)]
        for hours in BreakHours.objects.order_by("shift_id", "break_number")
    ]

    return rows


def _export_teachers():
    return [
        [teacher.teacher_name, _tag_text(teacher.teacher_tag)]
        for teacher in Teacher.objects.select_related(
            "teacher_tag"
        ).order_by("teacher_name", "teacher_id")
    ]


def _export_groups():
    return [
        [
            group.group_name,
            group.group_course_id,
            group.shift_id,
            group.group_curator.teacher_name if group.group_curator else "",
            group.group_tag.tag_name,
        ]
        for group in Group.objects.select_related(
            "group_curator", "group_tag"
        ).order_by("group_name", "group_id")
    ]


def _export_pairs():
    rows = []

    pairs = Pair.objects.select_related("teacher", "faculty").prefetch_related(
        Prefetch("groups", queryset=Group.objects.order_by("group_name"))
    ).order_by("pair_name", "teacher__teacher_name", "pair_id")

    for pair in pairs:
        names = [group.group_name for group in pair.groups.all()]

        for name in names or [""]:
            rows.append([
                name, pair.pair_name, pair.teacher.teacher_name,
                pair.faculty.code, pair.course_id,
            ])

    return rows


def _export_schedule():
    """Расписание групп. У группы с несколькими версиями выгружается одна —
    действующая сегодня (иначе ближайшая будущая, иначе последняя)."""
    starts = current_starts(
        list(Day.objects.values_list("group_id", flat=True).distinct()),
        timezone.localdate(),
    )

    return [
        [
            day.group.group_name,
            WEEKDAY_NAMES[day.weekday_id],
            day.pair_number,
            day.pair.pair_name,
            day.pair.teacher.teacher_name,
            WEEK_LABELS[day.week],
            day.room,
        ]
        for day in Day.objects.select_related(
            "group", "pair", "pair__teacher"
        ).order_by(
            "group__group_name", "weekday_id", "pair_number", "week"
        )
        if starts.get(day.group_id) == day.valid_from
    ]


# ---------------------------------------------------------------------------
# Наборы данных: загрузка одной строки
# ---------------------------------------------------------------------------

def _row_bells(line, data, report, state):
    kind = _clean(data["Вид"]).casefold()

    if kind not in (KIND_STUDY.casefold(), KIND_BREAK.casefold()):
        raise RowError(f"«Вид» должен быть «{KIND_STUDY}» или «{KIND_BREAK}»")

    is_break = kind == KIND_BREAK.casefold()
    shift_id = _number(data, "Смена", 1, 99)
    number = _number(
        data, "Номер", FIRST_PAIR, BREAK_COUNT if is_break else LAST_PAIR
    )
    start = _time(data, "Начало")
    end = _time(data, "Конец")

    if not Shift.objects.filter(pk=shift_id).exists():
        raise RowError(f"смены {shift_id} нет")

    if start >= end:
        raise RowError("начало должно быть раньше конца")

    _duplicate(state, (is_break, shift_id, number), line)

    if is_break:
        _upsert(
            BreakHours,
            {"shift_id": shift_id, "break_number": number},
            {"break_start_time": start, "break_end_time": end},
            report,
        )
    else:
        _upsert(
            StudyHours,
            {"shift_id": shift_id, "pair_number": number},
            {"pair_start_time": start, "pair_end_time": end},
            report,
        )


def _row_teachers(line, data, report, state):
    name = _need(data, "ФИО", 150)
    _duplicate(state, name, line)

    count = Teacher.objects.filter(teacher_name=name).count()

    if count > 1:
        raise RowError(f"в базе несколько преподавателей «{name}»")

    # None — столбца «Тег» в файле нет (умная загрузка): прежний тег остаётся
    defaults = {}

    if data["Тег"] is not None:
        tag = _tag(TeacherTag, data["Тег"])
        defaults["teacher_tag_id"] = tag.pk if tag else None

    _upsert(Teacher, {"teacher_name": name}, defaults, report)


def _row_groups(line, data, report, state):
    name = _need(data, "Название", 100)

    _duplicate(state, name, line)

    if Group.objects.filter(group_name=name).count() > 1:
        raise RowError(f"в базе несколько групп «{name}»")

    existing = Group.objects.filter(group_name=name).first()

    # None — столбца в файле нет (умная загрузка): у существующей группы
    # значение остаётся прежним, у новой берётся обычное (смена 1, без
    # куратора); курс новой группы в этом случае обязателен
    if data["Курс"] is None and existing:
        course_id = existing.group_course_id
    else:
        course_id = _number(data, "Курс", 1, 99)

    if data["Смена"] is None:
        shift_id = existing.shift_id if existing else 1
    else:
        shift_id = _number(data, "Смена", 1, 99)

    if not Course.objects.filter(pk=course_id).exists():
        raise RowError(f"курса {course_id} нет")

    if not Shift.objects.filter(pk=shift_id).exists():
        raise RowError(f"смены {shift_id} нет")

    if data["Куратор"] is None:
        curator_id = existing.group_curator_id if existing else None
    else:
        curator_name = _clean(data["Куратор"])
        curator_id = _teacher(curator_name).pk if curator_name else None

    # Название группы собирается из кода факультета, курса и номера, поэтому
    # факультет берётся из названия. Столбец «Факультет» необязателен: если
    # он есть, то обязан совпасть с названием
    try:
        check_group_name(name, course_id)
    except ValueError as error:
        raise RowError(f"название «{name}»: {error}") from None

    faculty = _faculty_of_name(name)

    if data["Факультет"] is not None and _clean(data["Факультет"]):
        named = _faculty(data["Факультет"])

        if named.pk != faculty.pk:
            raise RowError(
                f"факультет «{named.tag_name}» не совпадает с названием "
                f"группы «{name}» (код {faculty.code})"
            )

    if existing is None:
        number = int(name[4:])
        owner = number_owner(course_id, number)

        if owner is not None:
            raise RowError(owner_text(owner, course_id, number))

    elif existing.group_course_id != course_id and existing.pairs.exists():
        raise RowError(
            f"у группы «{name}» есть привязанные пары: курс сначала нужно "
            f"оставить прежним"
        )

    _upsert(
        Group,
        {"group_name": name},
        {
            "group_course_id": course_id,
            "shift_id": shift_id,
            "group_curator_id": curator_id,
            "group_tag_id": faculty.pk,
        },
        report,
    )


def _row_pairs(line, data, report, state):
    group_name = _clean(data["Группа"])
    group = _group(_need(data, "Группа", 100)) if group_name else None
    subject = _need(data, "Предмет", 150)
    teacher = _teacher(_need(data, "Преподаватель", 150))

    # Факультет и курс пары — те же, что у её группы. Без группы их нужно
    # написать в столбцах «Факультет» и «Курс»
    faculty_text = _clean(data.get("Факультет") or "")
    course_text = _clean(data.get("Курс") or "")

    if group is not None:
        faculty, course_id = group.group_tag, group.group_course_id

        if faculty_text and _faculty(faculty_text).pk != faculty.pk:
            raise RowError(
                f"факультет «{faculty_text}» не совпадает с группой "
                f"«{group.group_name}» (код {faculty.code})"
            )

        if course_text and int(_number(data, "Курс", 1, 99)) != course_id:
            raise RowError(
                f"курс {course_text} не совпадает с группой "
                f"«{group.group_name}» ({course_id} курс)"
            )
    else:
        if not faculty_text or not course_text:
            raise RowError(
                "у пары без группы нужны столбцы «Факультет» и «Курс»"
            )

        faculty = _faculty(faculty_text)
        course_id = _number(data, "Курс", 1, 99)

        if not Course.objects.filter(pk=course_id).exists():
            raise RowError(f"курса {course_id} нет")

    _duplicate(
        state,
        (group.pk if group else None, subject, teacher.pk, faculty.pk,
         course_id),
        line,
    )

    # Пара — это связка «предмет + преподаватель + факультет + курс»; одна
    # пара может быть привязана к нескольким группам. Существующее не
    # трогаем, недостающее добавляем
    pair = Pair.objects.filter(
        pair_name=subject, teacher=teacher, faculty=faculty,
        course_id=course_id,
    ).order_by("pair_id").first()
    created = pair is None

    if created:
        pair = Pair.objects.create(
            pair_name=subject, teacher=teacher, faculty=faculty,
            course_id=course_id,
        )

    if group is None:
        report["created" if created else "unchanged"] += 1
        return

    _upsert(PairGroup, {"pair": pair, "group": group}, {}, report)


def _week(data):
    """Значение столбца «Неделя»; нет столбца или пусто — каждая неделя."""
    raw = _clean(data.get("Неделя") or "").casefold()

    if raw in WEEK_BY_NAME:
        return WEEK_BY_NAME[raw]

    raise RowError(
        f"«Неделя»: «{raw}» не подходит (нужно: каждая, верхняя или нижняя)"
    )


def _row_schedule(line, data, report, state):
    group = _group(_need(data, "Группа", 100))
    weekday_id = _weekday(data, "День недели")
    number = _number(data, "Номер пары", FIRST_PAIR, LAST_PAIR)
    subject = _need(data, "Предмет", 150)
    teacher = _teacher(_need(data, "Преподаватель", 150))
    week = _week(data)

    # Нет столбца «Кабинет» — кабинет не трогаем
    room = None

    if data.get("Кабинет") is not None:
        try:
            room = clean_room(data["Кабинет"])
        except ValidationError as exc:
            raise RowError(f"«Кабинет»: {exc.messages[0]}") from None

        if room_key(room) == room_key(group.room):
            room = ""

    _duplicate(state, (group.pk, weekday_id, number, week), line)

    # Загрузка правит версию, действующую сегодня (или ближайшую)
    starts = state.setdefault("version_starts", {})

    if group.pk not in starts:
        starts[group.pk] = current_start(group.pk, timezone.localdate())

    start = starts[group.pk]

    pair = Pair.objects.filter(
        groups=group, pair_name=subject, teacher=teacher
    ).order_by("pair_id").first()

    if pair is None:
        raise RowError(
            f"к группе «{group.group_name}» не привязана пара «{subject}» "
            f"с преподавателем «{teacher.teacher_name}» "
            f"(сначала загрузите «Пары»)"
        )

    # В одной ячейке: либо пара «каждую неделю», либо верхняя и/или нижняя
    others = list(Day.objects.filter(
        group=group, weekday_id=weekday_id, pair_number=number,
        valid_from=start,
    ).exclude(week=week))

    if any(
        (week == WEEK_EVERY) != (other.week == WEEK_EVERY) for other in others
    ):
        raise RowError(
            "в этой ячейке уже есть пара другого вида недели: ячейка либо "
            "«каждая неделя», либо делится на верхнюю и нижнюю"
        )

    if any(other.pair_id == pair.pk for other in others):
        raise RowError(
            "одна и та же пара на верхней и нижней неделе: оставьте "
            "одну строку с неделей «каждая»"
        )

    # Не больше одной ячейки «верх/низ» в день. Новая разделённая ячейка
    # не принимается, если у группы в этот день уже есть другая; строки уже
    # разделённых ячеек (в том числе из старых файлов) загружаются как есть
    if week != WEEK_EVERY and not any(
        other.week != WEEK_EVERY for other in others
    ) and not Day.objects.filter(
        group=group, weekday_id=weekday_id, pair_number=number, week=week,
        valid_from=start,
    ).exists():
        split_numbers = set(
            Day.objects.filter(
                group=group, weekday_id=weekday_id, valid_from=start,
                week__in=(WEEK_UPPER, WEEK_LOWER),
            ).exclude(pair_number=number).values_list("pair_number", flat=True)
        )

        if len(split_numbers) >= MAX_SPLIT_CELLS_PER_DAY:
            raise RowError(split_limit_text(
                WEEKDAY_NAMES[weekday_id], split_numbers | {number}
            ))

    defaults = {"pair_id": pair.pk}

    if room is not None:
        defaults["room"] = room

    status = _upsert(
        Day,
        {
            "group": group, "weekday_id": weekday_id,
            "pair_number": number, "week": week, "valid_from": start,
        },
        defaults,
        report,
    )

    if status != "unchanged":
        state["touched"].add((weekday_id, number, teacher.pk))


def _after_schedule(report, state):
    """Преподаватель у двух групп в одно время — предупреждение."""
    for weekday_id, number, teacher_id in sorted(state["touched"]):
        days = list(
            Day.objects.filter(
                weekday_id=weekday_id,
                pair_number=number,
                pair__teacher_id=teacher_id,
            ).select_related("group", "pair__teacher").order_by(
                "group__group_name"
            )
        )

        # Верхняя неделя одной группы и нижняя другой друг другу не мешают
        names = sorted({
            day.group.group_name
            for day in days
            for other in days
            if day.group_id != other.group_id
            and weeks_compatible(day.week, other.week)
        })

        if names:
            # Только предупреждение: пара может быть общей (лекция)
            report["warnings"].append(
                f"{days[0].pair.teacher.teacher_name} в день "
                f"«{WEEKDAY_NAMES[weekday_id]}», пара {number} стоит сразу "
                f"у нескольких групп: {', '.join(names)}."
            )


# ---------------------------------------------------------------------------
# Реестр наборов
# ---------------------------------------------------------------------------

KINDS = {
    "bells": {
        "title": "Звонки",
        "headers": ["Вид", "Смена", "Номер", "Начало", "Конец"],
        "export": _export_bells,
        "row": _row_bells,
        "after": None,
    },
    "teachers": {
        "title": "Преподаватели",
        "headers": ["ФИО", "Тег"],
        "export": _export_teachers,
        "row": _row_teachers,
        "after": None,
    },
    "groups": {
        "title": "Группы",
        "headers": ["Название", "Курс", "Смена", "Куратор", "Факультет"],
        # Факультет виден из названия (ПО-207), столбец можно не писать
        "optional": ["Факультет"],
        "export": _export_groups,
        "row": _row_groups,
        "after": None,
    },
    "pairs": {
        "title": "Пары",
        "headers": [
            "Группа", "Предмет", "Преподаватель", "Факультет", "Курс",
        ],
        # Факультет и курс берутся у группы; столбцы нужны для пар без группы
        "optional": ["Факультет", "Курс"],
        "export": _export_pairs,
        "row": _row_pairs,
        "after": None,
    },
    "schedule": {
        "title": "Расписание",
        "headers": [
            "Группа", "День недели", "Номер пары", "Предмет", "Преподаватель",
            "Неделя", "Кабинет",
        ],
        # Старые файлы без этих столбцов по-прежнему загружаются
        "optional": ["Неделя", "Кабинет"],
        "export": _export_schedule,
        "row": _row_schedule,
        "after": _after_schedule,
    },
    "diary": {
        "title": "Дневник (оценки)",
        "headers": None,  # заполняется ниже из diary.csv_marks
        "export": None,
        "row": None,
        "after": None,
        "separate": True,
        "max_bytes": DIARY_MAX_FILE_BYTES,
        "max_rows": DIARY_MAX_ROWS,
    },
}


def _diary():
    """Модуль оценок дневника (импорт по требованию: diary зависит от schedule)."""
    from diary import csv_marks

    return csv_marks


def _export_diary():
    return _diary().export_rows()


def _row_diary(line, data, report, state):
    _diary().import_row(line, data, report, state, {
        "clean": _clean,
        "RowError": RowError,
        "number": _number,
        "need": _need,
        "duplicate": _duplicate,
    })


KINDS["diary"]["headers"] = [
    "Студент (логин)", "ФИО", "Дата", "Номер пары",
    "Предмет", "Преподаватель", "Оценка", "Поставил",
]
KINDS["diary"]["export"] = _export_diary
KINDS["diary"]["row"] = _row_diary


def kind_choices():
    """[(ключ, название)] для общей карточки: без наборов с отдельной карточкой."""
    return [
        (key, kind["title"]) for key, kind in KINDS.items()
        if not kind.get("separate")
    ]


def max_bytes(kind):
    """Наибольший размер файла этого набора."""
    return KINDS.get(kind, {}).get("max_bytes", MAX_FILE_BYTES)


# ---------------------------------------------------------------------------
# Экспорт
# ---------------------------------------------------------------------------

# Ячейка, начинающаяся с этих знаков, в Excel и LibreOffice читается как
# формула («=HYPERLINK(…)» из названия предмета выполнится у того, кто откроет
# выгрузку). В файл такие значения пишутся с апострофом впереди, при загрузке
# он снимается: выгрузка → загрузка возвращает те же данные.
FORMULA_CHARS = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(value):
    """Значение для ячейки файла: строки-«формулы» получают апостроф."""
    if isinstance(value, str) and value.startswith(FORMULA_CHARS):
        return "'" + value

    return value


def csv_unsafe(value):
    """Обратное к csv_safe: снимает апостроф, поставленный выгрузкой."""
    if (
        isinstance(value, str)
        and value.startswith("'")
        and value[1:].startswith(FORMULA_CHARS)
    ):
        return value[1:]

    return value


def build_csv(kind, template=False):
    """Содержимое файла (байты, UTF-8 с BOM). template — только заголовки."""
    spec = KINDS[kind]

    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=DELIMITER, lineterminator="\r\n")

    writer.writerow(spec["headers"])

    if not template:
        for row in spec["export"]():
            writer.writerow([csv_safe(cell) for cell in row])

    return (BOM + buffer.getvalue()).encode("utf-8")


def build_zip():
    """Один ZIP со всеми наборами: raspisite_<набор>.csv (как при выгрузке)."""
    buffer = io.BytesIO()

    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for kind in KINDS:
            archive.writestr(f"raspisite_{kind}.csv", build_csv(kind))

    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Чтение файла
# ---------------------------------------------------------------------------

def _decode(raw):
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue

    raise ValueError(
        "не удалось прочитать файл: нужна кодировка UTF-8 или Windows-1251"
    )


def _read_rows(text, headers, max_rows=MAX_ROWS, optional=()):
    """[(номер строки, {столбец: значение})]. Ошибки формата — ValueError."""
    lines = [line for line in text.splitlines() if line.strip()]

    if not lines:
        raise ValueError("файл пустой")

    delimiter = DELIMITER if DELIMITER in lines[0] else ","
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)

    found = None
    rows = []

    try:
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue

            # Excel нередко дописывает пустые столбцы справа
            row = list(row)

            while row and not row[-1].strip() and (
                found is None or len(row) > len(found)
            ):
                row.pop()

            if found is None:
                found = [_clean(cell).casefold() for cell in row]
                expected = [header.casefold() for header in headers]

                missing = [
                    h for h in headers
                    if h not in optional and h.casefold() not in found
                ]
                extra = [c for c in found if c not in expected]

                if missing or extra or len(set(found)) != len(found):
                    problems = []

                    if missing:
                        problems.append("нет столбцов: " + ", ".join(missing))

                    if extra:
                        problems.append("лишние столбцы: " + ", ".join(extra))

                    if len(set(found)) != len(found):
                        problems.append("столбцы повторяются")

                    raise ValueError(
                        "заголовок файла не подходит (" + "; ".join(problems)
                        + "). Нужны: " + ", ".join(
                            h for h in headers if h not in optional
                        )
                        + (
                            ". Можно добавить: " + ", ".join(optional)
                            if optional else ""
                        )
                    )

                continue

            if len(row) > len(found):
                raise ValueError(
                    f"в строке {reader.line_num} больше значений, "
                    f"чем столбцов"
                )

            row = [csv_unsafe(cell) for cell in row]
            row = row + [""] * (len(found) - len(row))
            by_name = dict(zip(found, row))

            rows.append((
                reader.line_num,
                {
                    header: by_name.get(header.casefold())
                    for header in headers
                },
            ))

            if len(rows) > max_rows:
                raise ValueError(f"в файле больше {max_rows} строк")

    except csv.Error as exc:
        raise ValueError(f"файл не похож на CSV ({exc})") from None

    return rows


# ---------------------------------------------------------------------------
# Импорт
# ---------------------------------------------------------------------------

def _new_report(kind, dry_run):
    spec = KINDS.get(kind)

    return {
        "kind": kind,
        "title": spec["title"] if spec else "",
        "dry_run": dry_run,
        "created": 0,
        "updated": 0,
        "unchanged": 0,
        "errors": [],
        "warnings": [],
        "deleted": 0,
        "replace": False,
        "fatal": "",
        "saved": False,
    }


def _ensure_weekdays():
    """Таблица Weekday должна содержать шесть учебных дней."""
    for number in range(1, 7):
        Weekday.objects.get_or_create(
            weekday_id=number,
            defaults={"weekday_name": WEEKDAY_NAMES[number]},
        )


def _diary_clear():
    """Удаляет все оценки дневника; возвращает, сколько было."""
    from diary.models import Mark

    count = Mark.objects.count()
    Mark.objects.all().delete()

    return count


def apply_rows(kind, rows, report):
    """Выполняет строки набора внутри уже открытой транзакции.

    rows — [(номер строки, {заголовок: значение})]. Ошибки и счётчики
    накапливаются в report; откат или сохранение решает вызывающий. Общая
    часть строгой загрузки CSV и умной загрузки (раунд 78).
    """
    spec = KINDS[kind]
    state = {"seen": {}, "touched": set()}

    for line, data in rows:
        try:
            # Своя точка отката у каждой строки: сбой одной строки
            # не ломает проверку остальных
            with transaction.atomic():
                spec["row"](line, data, report, state)

        except RowError as exc:
            report["errors"].append(f"Строка {line}: {exc}.")

        except DatabaseError as exc:
            report["errors"].append(
                f"Строка {line}: не удалось сохранить ({exc})."
            )

    if spec["after"] is not None and not report["errors"]:
        spec["after"](report, state)


def new_report(kind, dry_run=False):
    """Пустой отчёт набора (для умной загрузки)."""
    return _new_report(kind, dry_run)


def ensure_weekdays():
    _ensure_weekdays()


def import_csv(kind, raw, dry_run=False, replace=False, confirmed=False):
    """Загружает файл (байты) в выбранный набор. Возвращает отчёт.

    replace — только для дневника: сначала удалить все оценки, оставить лишь
    записи из файла (нужно confirmed — явное подтверждение).
    """
    report = _new_report(kind, dry_run)

    if kind not in KINDS:
        report["fatal"] = "неизвестный набор данных"
        return report

    if not raw:
        report["fatal"] = "файл пустой"
        return report

    spec = KINDS[kind]
    limit = spec.get("max_bytes", MAX_FILE_BYTES)

    if len(raw) > limit:
        report["fatal"] = f"файл больше {limit // (1024 * 1024)} МБ"
        return report

    replace = bool(replace) and bool(spec.get("separate"))
    report["replace"] = replace

    if replace and not confirmed:
        report["fatal"] = (
            "для полной замены поставьте галочку подтверждения: "
            "все существующие оценки будут удалены"
        )
        return report

    try:
        rows = _read_rows(
            _decode(raw), spec["headers"], spec.get("max_rows", MAX_ROWS),
            spec.get("optional", ()),
        )
    except ValueError as exc:
        report["fatal"] = str(exc)
        return report

    if not rows:
        report["fatal"] = "в файле нет строк с данными"
        return report

    try:
        with transaction.atomic():
            if kind == "schedule":
                _ensure_weekdays()

            if replace:
                report["deleted"] = _diary_clear()

            apply_rows(kind, rows, report)

            if report["errors"] or dry_run:
                transaction.set_rollback(True)

    except DatabaseError as exc:
        report["fatal"] = f"ошибка базы данных ({exc})"
        return report

    report["saved"] = not report["errors"] and not dry_run

    return report
