"""Журнал: оценки студентов нескольких групп за период (только просмотр).

Оценки ставятся в дневнике группы; журнал их только показывает: строки —
студенты выбранных групп, столбцы — проведённые занятия за период.

Период задаёт один из режимов:
  • «одна неделя» (по умолчанию, текущая; стрелки ← →);
  • курсы (курс N = семестры 2N-1 и 2N);
  • семестры (даты задаёт администратор в Кузне).
Курс и семестр взаимно исключают друг друга: если выбраны оба, берётся курс.
Без выбора берётся текущий семестр, а если семестры не заданы — текущая неделя.

Какие занятия видит пользователь: администратор и куратор группы — все,
остальные преподаватели — только свои.
"""

import hashlib
from collections import defaultdict
from datetime import timedelta
from urllib.parse import quote, unquote, urlencode

from django.core.cache import cache
from django.http import QueryDict

from schedule.access import full_name, own_teacher_id, user_role
from schedule.changes import FIRST_PAIR, LAST_PAIR, load_changes
from schedule.dates import WEEKDAY_SHORT, parse_date, short_label, week_start
from schedule.exams import exam_days
from schedule.models import (
    ROLE_ADMIN,
    ROLE_STUDENT,
    ROLE_TEACHER,
    Day,
    Group,
    Pair,
    PairGroup,
    Profile,
    ScheduleChange,
    Semester,
)
from schedule.semesters import semester_at, semesters_of_course
from schedule.versions import in_force
from schedule.weeks import load_semesters, week_filter, week_kind

from .averages import (
    build_averages,
    credit_results,
    format_average,
    score_sums,
)
from .grade_types import mark_marker
from .grading import Scale, count_of, merge, sum_of
from .lessons import (
    _resolve,
    holiday_dates,
    is_school_day,
    subject_notes,
    teacher_group_ids,
)
from .models import MARK_SCORE, Mark

COURSES = (1, 2, 3, 4)
SEMESTERS = tuple(range(1, 9))

# Защита полной таблицы от слишком больших выборок. Если занятия разбирать
# дольше (дней × групп) или таблица выйдет больше (студентов × столбцов),
# журнал сам переключается на «только средние» и говорит об этом.
GRID_MAX_DAY_GROUPS = 400
GRID_MAX_CELLS = 20000

# Если студентов в выбранных группах больше, группы показываются свёрнутыми
# и разворачиваются по одной (порциями); иначе всё открыто сразу
AUTO_EXPAND_STUDENTS = 80

# Сколько студентов подгружается за раз при «Развернуть»
ROWS_CHUNK = 30

# Сколько секунд хранятся посчитанные итоги группы (считаются по запросу)
STATS_TTL = 120

# Cookie с прошлым выбором: не больше столько знаков (лимит браузера — 4 КБ)
MAX_REMEMBERED = 3000


class Filters:
    """Разобранные параметры адреса."""

    def __init__(self, query, today, remembered=None):
        """query — адрес; remembered — прошлый выбор человека (QueryDict).

        Если форма не отправлена, а прошлый выбор есть, берётся он (кроме
        даты): журнал открывается так, как его оставили. Дату задаёт только
        адрес.
        """
        self.submitted = "f" in query
        self.restored = not self.submitted and remembered is not None
        source = remembered if self.restored else query
        # Без отправленной формы по умолчанию включена «одна неделя»
        self.week = (
            source.get("week") == "1" if self.submitted or self.restored
            else True
        )
        self.date = parse_date(query.get("date"), today)
        self.monday = week_start(self.date)
        # group=all — «все доступные группы»
        self.groups_all = "all" in source.getlist("group")
        self.groups = [] if self.groups_all else _ints(
            source.getlist("group"), None
        )
        self.subjects = [
            " ".join(value.split())
            for value in source.getlist("subject")
            if value.strip()
        ][:50]
        self.courses = _ints(source.getlist("course"), COURSES)
        self.semesters = _ints(source.getlist("semester"), SEMESTERS)
        self.notes = []
        self.averages = source.get("avg") == "1"

        if self.courses and self.semesters:
            self.semesters = []
            self.notes.append(
                "Курс и семестр одновременно выбрать нельзя: использован курс."
            )

    def params(self, **override):
        """Пары (имя, значение) для адреса; override заменяет week, date, groups."""
        pairs = [("f", "1")]
        week = override.get("week", self.week)

        if week:
            pairs.append(("week", "1"))
            pairs.append(("date", override.get("date", self.monday).isoformat()))

        pairs += [("course", n) for n in self.courses]
        pairs += [("semester", n) for n in self.semesters]
        if self.groups_all and "groups" not in override:
            pairs.append(("group", "all"))
        else:
            pairs += [("group", n) for n in override.get("groups", self.groups)]
        pairs += [
            ("subject", name) for name in override.get("subjects", self.subjects)
        ]

        if override.get("averages", self.averages):
            pairs.append(("avg", "1"))

        return pairs


# ---------------------------------------------------------------------------
# Что открыть, если человек ничего не выбирал
# ---------------------------------------------------------------------------

def default_groups(user, role, groups):
    """Группы по умолчанию: преподавателю — его кураторские, иначе все его.

    Администратору ничего не выбирается: у него слишком много групп, чтобы
    угадывать (дальше его выбор запоминается).
    """
    if role != ROLE_TEACHER:
        return []

    teacher_id = own_teacher_id(user)
    curated = [g.pk for g in groups if g.group_curator_id == teacher_id]

    return curated or [g.pk for g in groups]


def encode_remembered(user, filters):
    """Строка для cookie: прошлый выбор (без даты) с номером пользователя."""
    pairs = [p for p in filters.params() if p[0] != "date"]
    text = urlencode(pairs)

    if len(text) > MAX_REMEMBERED:
        text = urlencode([p for p in pairs if p[0] != "subject"])

    return quote(f"{user.pk}:{text}", safe="")


def decode_remembered(user, value):
    """QueryDict прошлого выбора или None (нет cookie, чужой, испорченный)."""
    if not value:
        return None

    owner, _sep, text = unquote(value).partition(":")

    if owner != str(user.pk) or not text:
        return None

    return QueryDict(text[:MAX_REMEMBERED + 200])


def _ints(values, allowed):
    result = []

    for value in values:
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue

        if allowed is not None and number not in allowed:
            continue

        if number > 0 and number not in result:
            result.append(number)

    return result


# ---------------------------------------------------------------------------
# Доступ и группы
# ---------------------------------------------------------------------------

def journal_role(user):
    """Роль, которой разрешён журнал, иначе None (студенту — только дневник)."""
    role = user_role(user)

    return role if role in (ROLE_ADMIN, ROLE_TEACHER) else None


def allowed_groups(user, role):
    """Группы, которые пользователь может выбрать, по названию."""
    groups = Group.objects.select_related("group_tag", "group_curator")

    if role == ROLE_TEACHER:
        groups = groups.filter(pk__in=teacher_group_ids(own_teacher_id(user)))

    return list(groups.order_by("group_name", "group_id"))


# ---------------------------------------------------------------------------
# Период
# ---------------------------------------------------------------------------

def resolve_period(filters, today):
    """Период журнала: (дни, подпись, режим недели, пояснения).

    Дни — учебные даты по порядку; даты из будущего не показываются
    (кроме режима недели: там видна вся неделя).
    """
    notes = list(filters.notes)
    week = filters.week
    numbers = []

    if not week:
        wanted = []

        for course in filters.courses:
            wanted += list(semesters_of_course(course))

        wanted += filters.semesters

        if not wanted:
            current = semester_at(today)

            if current is not None:
                wanted = [current.semester_number]

        semesters = list(
            Semester.objects.filter(semester_number__in=wanted)
            .order_by("start_date")
        )
        numbers = [item.semester_number for item in semesters]
        missing = sorted(set(wanted) - set(numbers))

        if missing:
            notes.append(
                "Не заданы даты семестров: "
                + ", ".join(str(n) for n in missing)
                + ". Задайте их в Кузне."
            )

        if not semesters:
            if not wanted:
                notes.append(
                    "Семестры не заданы, показана текущая неделя."
                )

            week = True

    if week:
        monday = filters.monday
        days = [monday + timedelta(days=offset) for offset in range(6)]
        label = f"{short_label(monday)} — {short_label(days[-1])}"

        return days, label, True, notes

    days = []

    for item in semesters:
        day = item.start_date
        last = min(item.end_date, today)

        while day <= last:
            days.append(day)
            day += timedelta(days=1)

    label = ", ".join(f"{n} сем." for n in numbers)

    return days, label, False, notes


# ---------------------------------------------------------------------------
# Занятия и таблица
# ---------------------------------------------------------------------------

def _lessons_of(groups, days):
    """Проведённые занятия групп за дни: [занятие], без отбора по преподавателю."""
    if not days or not groups:
        return []

    group_ids = [group.pk for group in groups]
    holidays = holiday_dates(days[0], days[-1])
    changes_by_date = defaultdict(list)

    for change in load_changes(days[0], days[-1]):
        changes_by_date[change.calendar.date].append(change)

        if change.new_calendar_id and change.new_calendar.date != change.calendar.date:
            changes_by_date[change.new_calendar.date].append(change)

    schedule = defaultdict(lambda: defaultdict(list))

    for record in Day.objects.filter(
        group_id__in=group_ids,
        pair_number__range=(FIRST_PAIR, LAST_PAIR),
    ).select_related("pair", "pair__teacher", "group"):
        schedule[record.group_id][record.weekday_id].append(record)

    semesters = load_semesters()
    lessons = []
    # В день экзаменационного события у группы обычных занятий нет
    off_exam = exam_days(group_ids, days[0], days[-1])

    for day in days:
        if not is_school_day(day, holidays):
            continue

        allowed = week_filter(week_kind(day, semesters))

        for group_id in group_ids:
            if (group_id, day) in off_exam:
                continue

            slots = {
                record.pair_number: record
                for record in schedule[group_id].get(day.isoweekday(), [])
                if record.week in allowed and in_force(record, day)
            }
            lessons += _resolve(
                group_id, day, slots, changes_by_date.get(day, [])
            )

    return lessons


def subject_options(role, teacher_id, groups, lessons=()):
    """Предметы, из которых можно выбрать: не зависят от выбранных групп.

    Администратору — все предметы. Преподавателю — его собственные и все
    предметы кураторских групп (там он видит все занятия); плюс предметы
    занятий, которые он проводит по замене.
    """
    if role == ROLE_ADMIN:
        names = set(Pair.objects.values_list("pair_name", flat=True))
    else:
        names = set(
            Pair.objects.filter(teacher_id=teacher_id)
            .values_list("pair_name", flat=True)
        )
        curated = [g.pk for g in groups if g.group_curator_id == teacher_id]

        if curated:
            names.update(
                PairGroup.objects.filter(group_id__in=curated)
                .values_list("pair__pair_name", flat=True)
            )

        names.update(
            ScheduleChange.objects.filter(new_teacher_id=teacher_id)
            .values_list("pair__pair_name", flat=True)
        )

    names.update(lesson["subject"] for lesson in lessons)

    return sorted(names, key=str.lower)


def _students(groups):
    """Студенты выбранных групп: группы по названию, внутри по алфавиту."""
    order = {group.pk: index for index, group in enumerate(groups)}
    profiles = Profile.objects.filter(
        group_id__in=list(order), role=ROLE_STUDENT, user__is_staff=False
    ).select_related("user")

    return sorted(
        profiles,
        key=lambda profile: (
            order[profile.group_id],
            profile.user.last_name.lower(),
            profile.user.first_name.lower(),
            profile.patronymic.lower(),
            profile.user.username.lower(),
        ),
    )


def prepare_journal(user, role, filters, today, *, collapse=False):
    """Общая часть журнала: группы, период, студенты, занятия и режим.

    collapse=True — вызов со страницы: если студентов больше
    AUTO_EXPAND_STUDENTS, полная таблица показывается свёрнутыми группами
    (collapsed). Выгрузка в CSV собирает всё целиком (collapse=False).
    """
    groups = allowed_groups(user, role)
    teacher_id = own_teacher_id(user)

    if filters.groups_all:
        chosen = list(groups)
    else:
        chosen = [group for group in groups if group.pk in filters.groups]

    sees_all = {
        group.pk: (
            role == ROLE_ADMIN
            or (teacher_id is not None and group.group_curator_id == teacher_id)
        )
        for group in chosen
    }

    days, period_label, week_mode, notes = resolve_period(filters, today)
    students = _students(chosen) if chosen else []
    collapsed = collapse and len(students) > AUTO_EXPAND_STUDENTS

    # Режим «только средние»: по просьбе или потому, что занятия за этот
    # период у стольких групп разбирать слишком долго
    averages = filters.averages
    auto = ""

    if not averages and len(days) * len(chosen) > GRID_MAX_DAY_GROUPS:
        averages, auto = True, "period"

    lessons = []

    if not averages:
        lessons = [
            lesson
            for lesson in _lessons_of(chosen, days)
            if sees_all[lesson["group_id"]]
            or lesson["teacher_id"] == teacher_id
        ]

    options = subject_options(role, teacher_id, groups, lessons)
    subjects = [name for name in filters.subjects if name in options]

    if subjects:
        lessons = [lesson for lesson in lessons if lesson["subject"] in subjects]

    ordered, day_heads = _columns(lessons, chosen, today)

    # Таблица получилась слишком большой: вместо неё средние. У свёрнутых
    # групп за раз рисуется только одна порция строк.
    at_once = ROWS_CHUNK if collapsed else len(students)

    if not averages and at_once * len(ordered) > GRID_MAX_CELLS:
        averages, auto = True, "size"

    if averages:
        ordered, day_heads = [], []
        collapsed = False

    return {
        "groups": groups,
        "chosen": chosen,
        "teacher_id": teacher_id,
        "sees_all": sees_all,
        "days": days,
        "period_label": period_label,
        "week_mode": week_mode,
        "notes": notes,
        "students": students,
        "averages": averages,
        "auto": auto,
        "options": options,
        "subjects": subjects,
        "ordered": ordered,
        "day_heads": day_heads,
        "collapsed": collapsed,
    }


def build_journal(user, role, filters, today, *, collapse=False):
    """Всё, что нужно странице журнала, одним словарём."""
    ctx = prepare_journal(user, role, filters, today, collapse=collapse)
    groups, chosen = ctx["groups"], ctx["chosen"]
    students, days = ctx["students"], ctx["days"]
    ordered, day_heads = ctx["ordered"], ctx["day_heads"]
    averages, auto, collapsed = ctx["averages"], ctx["auto"], ctx["collapsed"]
    notes, subjects = ctx["notes"], ctx["subjects"]
    scale = Scale()

    if averages:
        table = {"rows": [], "scores": [], "buckets": {}}
        avg = _averages(
            chosen, students, days, subjects, ctx["sees_all"],
            ctx["teacher_id"], scale,
        )
        scores_count = avg["total"]["scores"]
        overall = avg["total"]["overall"]
        stats = [
            {
                "group": item["group"],
                "students": item["students"],
                "lessons": None,
                "scores": item["scores"],
                "average": item["overall"],
            }
            for item in avg["groups"]
        ]

        if auto:
            notes.append(AUTO_NOTES[auto])
    elif collapsed:
        # Строки и итоги по оценкам считаются при «Развернуть», не заранее
        avg = None
        table = {"rows": [], "scores": [], "buckets": {}}
        scores_count = overall = None
        stats = _folded_stats(chosen, ordered, students)
    else:
        avg = None
        table = _rows(chosen, ordered, days, students, scale)
        scores_count = len(table["scores"])
        overall = format_average(scale.average(table["buckets"]))
        stats = _group_stats(chosen, ordered, table["rows"], scale)

    # Строки-разделители групп (когда групп несколько)
    if len(chosen) > 1:
        _mark_dividers(
            avg["rows"] if averages else table["rows"],
            avg["groups"] if averages else stats,
        )

    return {
        "groups": groups,
        "chosen": chosen,
        "subject_options": ctx["options"],
        "subjects": subjects,
        "columns": ordered,
        "subject_notes": subject_notes(ordered, user),
        "day_heads": day_heads,
        "rows": table["rows"],
        "scores_count": scores_count,
        "average": overall,
        "students_count": len(students),
        "group_stats": stats,
        "period_label": ctx["period_label"],
        "week_mode": ctx["week_mode"],
        "notes": notes,
        "has_columns": bool(ordered),
        "divider_span": 2 + len(ordered),
        "averages_mode": averages,
        "auto_averages": auto,
        "avg": avg,
        "collapsed": collapsed,
        "rows_chunk": ROWS_CHUNK,
        "link_groups": link_groups(ctx["sees_all"]),
    }


def link_groups(sees_all):
    """Группы, где имя студента — ссылка на его карточку (твой C10.7).

    Карточку студента открывают администратор и куратор его группы; обычному
    преподавателю она недоступна, поэтому у него имя — просто текст.
    """
    return sorted(pk for pk, allowed in sees_all.items() if allowed)


def _folded_stats(chosen, columns, students):
    """Итоги свёрнутых групп: только то, что известно без оценок."""
    counts = defaultdict(int)

    for profile in students:
        counts[profile.group_id] += 1

    return [
        {
            "group": group,
            "students": counts[group.pk],
            "lessons": sum(1 for c in columns if group.pk in c["groups"]),
            "scores": None,
            "average": None,
        }
        for group in chosen
    ]


# Ошибки подгрузки порции строк (их разбирает страница)
CHUNK_NOT_FOUND = "not_found"
CHUNK_FORBIDDEN = "forbidden"
CHUNK_NOT_FOLDED = "not_folded"


def journal_chunk(user, role, filters, today, group_id, offset):
    """Порция студентов одной свёрнутой группы: словарь или {"error": код}.

    Те же права и те же столбцы, что у страницы: ячейки должны совпасть с
    её шапкой. На первой порции (offset=0) считаются и итоги группы.
    """
    ctx = prepare_journal(user, role, filters, today, collapse=True)

    if group_id not in {group.pk for group in ctx["groups"]}:
        return {"error": CHUNK_FORBIDDEN}

    if not ctx["collapsed"]:
        return {"error": CHUNK_NOT_FOLDED}

    group = next((g for g in ctx["chosen"] if g.pk == group_id), None)

    if group is None:
        return {"error": CHUNK_NOT_FOUND}

    members = [p for p in ctx["students"] if p.group_id == group_id]
    offset = min(max(offset, 0), len(members))
    chunk = members[offset:offset + ROWS_CHUNK]
    table = _rows(ctx["chosen"], ctx["ordered"], ctx["days"], chunk, Scale())
    shown = offset + len(chunk)

    return {
        "rows": table["rows"],
        "next": shown if shown < len(members) else None,
        "shown": shown,
        "total": len(members),
        "stats": (
            group_totals(user, filters, today, ctx, group, members)
            if offset == 0 else None
        ),
        "link_date": filters.monday.isoformat() if ctx["week_mode"] else "",
        "link_groups": link_groups(ctx["sees_all"]),
    }


def group_totals(user, filters, today, ctx, group, members):
    """Оценок, сумма и средний балл группы за период.

    Считается по запросу (на первой порции), а потом хранится недолго
    (STATS_TTL): повторное «Развернуть» и обновление страницы не пересчитывают.
    Ключ зависит от человека и всех настроек: чужие права не подмешиваются.
    """
    raw = f"{user.pk}|{group.pk}|{today}|{urlencode(filters.params())}"
    key = "journal-totals:" + hashlib.sha1(raw.encode()).hexdigest()
    cached = cache.get(key)

    if cached is not None:
        return cached

    columns = ctx["ordered"]
    valid = {
        (c["pair_id"], c["day"], c["number"])
        for c in columns if group.pk in c["groups"]
    }
    scale = Scale()
    buckets = {}

    if valid and members and ctx["days"]:
        found = Mark.objects.filter(
            student_id__in=[p.user_id for p in members],
            lesson_date__range=(ctx["days"][0], ctx["days"][-1]),
            pair_id__in={item[0] for item in valid},
            kind=MARK_SCORE,
            score__isnull=False,
        ).values_list(
            "pair_id", "lesson_date", "pair_number", "score", "grade_type_id"
        )

        for pair_id, day, number, score, type_id in found.iterator():
            if (pair_id, day, number) in valid:
                scale.add(buckets, type_id, score)

    result = {
        "students": len(members),
        "lessons": len(valid),
        "scores": count_of(buckets),
        "sum": sum_of(buckets),
        "average": format_average(scale.average(buckets)),
        # Для итога по нескольким группам, который страница складывает сама:
        # среднее по типам не складывается из средних групп
        "buckets": buckets,
        "weights": scale.weights,
    }
    cache.set(key, result, STATS_TTL)

    return result


def _mark_dividers(rows, stats):
    """Первой строке каждой группы — её итоги: перед ней рисуется разделитель."""
    by_id = {item["group"].pk: item for item in stats}
    previous = None

    for row in rows:
        if row["group_id"] != previous:
            row["divider"] = by_id[row["group_id"]]
            previous = row["group_id"]


AUTO_NOTES = {
    "period": (
        "Для такого периода и числа групп полная таблица занятий слишком "
        "большая: показаны средние оценки. Выберите меньше групп или одну "
        "неделю, чтобы увидеть занятия."
    ),
    "size": (
        "Полная таблица получилась слишком большой: показаны средние оценки. "
        "Выберите меньше групп или более короткий период."
    ),
}


def _averages(chosen, students, days, subjects, sees_all, teacher_id,
              scale=None):
    """Средние оценки выбранных групп за период (запрос баллов и зачётов)."""
    scale = scale or Scale()

    if not days or not students:
        return build_averages(chosen, students, {}, subjects, scale)

    full = [p.user_id for p in students if sees_all[p.group_id]]
    partial = [p.user_id for p in students if not sees_all[p.group_id]]
    first, last = days[0], days[-1]
    sums = score_sums(
        full, partial, teacher_id, first, last, subjects, scale
    )
    credits = credit_results(
        full, partial, teacher_id, first, last, subjects
    )

    return build_averages(chosen, students, sums, subjects, scale, credits)


def _columns(lessons, chosen, today):
    """Столбцы таблицы по занятиям и шапка по дням: (столбцы, шапка дней)."""
    # Столбец — занятие (дата, номер, пара); у пары, общей для групп,
    # столбец один на все её группы
    columns = {}

    for lesson in lessons:
        key = (lesson["day"], lesson["number"], lesson["pair_id"])
        column = columns.get(key)

        if column is None:
            column = columns[key] = {
                "day": lesson["day"],
                "number": lesson["number"],
                "pair_id": lesson["pair_id"],
                "subject": lesson["subject"],
                "description": lesson["description"],
                "pair_teacher_id": lesson["pair_teacher_id"],
                "teacher": lesson["teacher"],
                "note": lesson["note"],
                "groups": set(),
            }

        column["groups"].add(lesson["group_id"])

    ordered = sorted(
        columns.values(),
        key=lambda column: (column["day"], column["number"], column["subject"]),
    )
    order = {group.pk: index for index, group in enumerate(chosen)}
    previous = None
    day_heads = []

    for column in ordered:
        column["first_of_day"] = column["day"] != previous
        column["day_iso"] = column["day"].isoformat()
        column["link_group"] = min(column["groups"], key=order.get)

        if column["first_of_day"]:
            day_heads.append({
                "name": WEEKDAY_SHORT[column["day"].isoweekday()],
                "label": short_label(column["day"]),
                "is_today": column["day"] == today,
                "count": 0,
            })

        day_heads[-1]["count"] += 1
        previous = column["day"]

    return ordered, day_heads


def _rows(chosen, columns, days, students, scale=None):
    """Строки таблицы: студент и его ячейки по столбцам."""
    if not students:
        return {"rows": [], "scores": [], "buckets": {}}

    scale = scale or Scale()

    marks = {}

    if columns:
        for mark in Mark.objects.select_related("grade_type").filter(
            student_id__in=[profile.user_id for profile in students],
            lesson_date__range=(days[0], days[-1]),
            pair_id__in={column["pair_id"] for column in columns},
        ):
            marks[(mark.student_id, mark.pair_id, mark.lesson_date,
                   mark.pair_number)] = mark

    stripe = {group.pk: index % 2 for index, group in enumerate(chosen)}
    names = {group.pk: group.group_name for group in chosen}
    rows = []
    all_scores = []
    all_buckets = {}

    for profile in students:
        cells = []
        scores = []
        buckets = {}

        for column in columns:
            if profile.group_id not in column["groups"]:
                cells.append({"none": True, "first_of_day": column["first_of_day"]})
                continue

            mark = marks.get((profile.user_id, column["pair_id"],
                              column["day"], column["number"]))

            if mark is not None and mark.kind == MARK_SCORE and mark.score is not None:
                scores.append(mark.score)
                scale.add(buckets, mark.grade_type_id, mark.score)

            type_style, type_hint = mark_marker(mark)
            cells.append({
                "none": False,
                "text": mark.label if mark else "",
                "kind": mark.kind if mark else "",
                "type_style": type_style,
                "type_hint": type_hint,
                "first_of_day": column["first_of_day"],
            })

        all_scores += scores
        merge(all_buckets, buckets)
        rows.append({
            "group_id": profile.group_id,
            "scores": len(scores),
            "score_values": scores,
            "buckets": buckets,
            "average": format_average(scale.average(buckets)),
            "user": profile.user,
            "name": full_name(profile.user, profile) or profile.user.get_username(),
            "group": names[profile.group_id],
            "stripe": "ab"[stripe[profile.group_id]],
            "cells": cells,
        })

    return {"rows": rows, "scores": all_scores, "buckets": all_buckets}


def _group_stats(chosen, columns, rows, scale=None):
    """Итоги по группам: студентов, занятий, оценок, средний балл."""
    scale = scale or Scale()
    stats = []

    for group in chosen:
        buckets = {}
        students = 0

        for row in rows:
            if row["group_id"] == group.pk:
                students += 1
                merge(buckets, row["buckets"])

        stats.append({
            "group": group,
            "students": students,
            "lessons": sum(1 for c in columns if group.pk in c["groups"]),
            "scores": count_of(buckets),
            "average": format_average(scale.average(buckets)),
        })

    return stats


def average(values):
    """Среднее арифметическое или None, если оценок нет."""
    return sum(values) / len(values) if values else None
