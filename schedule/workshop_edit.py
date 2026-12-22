"""Изменение и удаление записей в Кузне.

Модуль не отрисовывает страницы и не знает про формы: он перечисляет
записи для выбора, находит нужную, проверяет, можно ли её удалить, и
готовит предупреждение о том, что удалится вместе с ней.

Восемь разделов Кузни: теги групп, теги преподавателей, группы, пары,
семестры, дежурные, учебные годы и периоды
(преподавателей добавляют на странице «Пользователи»).
"""

from .dates import WEEKDAY_NAMES
from .models import (
    AcademicYear,
    Day,
    Duty,
    Group,
    GroupTag,
    Pair,
    PairGroup,
    Period,
    Profile,
    ScheduleChange,
    Semester,
    Teacher,
    TeacherTag,
)
from .weeks import compatible as weeks_compatible

EDIT_KEYS = (
    "group_tag", "teacher_tag", "group", "pair", "semester", "duty",
    "academic_year", "period",
)

# Разделы-теги: у каждого своя таблица
TAG_MODELS = {"group_tag": GroupTag, "teacher_tag": TeacherTag}

# ---------------------------------------------------------------------------
# Список записей и поиск
# ---------------------------------------------------------------------------

def _queryset(key):
    if key in TAG_MODELS:
        return TAG_MODELS[key].objects.order_by("tag_name", "tag_id")

    if key == "group":
        return Group.objects.order_by("group_name", "group_id")

    if key == "semester":
        return Semester.objects.order_by("semester_number")

    if key == "academic_year":
        return AcademicYear.objects.order_by("-start_date")

    if key == "period":
        return Period.objects.order_by("-start_date", "name", "period_id")

    if key == "duty":
        return Duty.objects.select_related("teacher").order_by(
            "weekday", "shift_id", "teacher__teacher_name", "duty_id"
        )

    return Pair.objects.select_related("teacher", "faculty").order_by(
        "pair_name", "teacher__teacher_name", "pair_id"
    )


def edit_items(key):
    """Все записи раздела в порядке показа."""
    return list(_queryset(key))


def item_label(key, obj):
    """Подпись записи в списке выбора."""
    if key == "group_tag":
        return obj.full_name

    if key in TAG_MODELS:
        return obj.tag_name

    if key == "group":
        return obj.group_name

    if key == "semester":
        return (
            f"{obj.semester_number} семестр · "
            f"{obj.start_date:%d.%m.%Y} — {obj.end_date:%d.%m.%Y}"
            + (" · 1-я неделя нижняя" if obj.swap_weeks else "")
        )

    if key == "academic_year":
        return (
            f"{obj.name} · {obj.start_date:%d.%m.%Y} — "
            f"{obj.end_date:%d.%m.%Y}"
        )

    if key == "period":
        return (
            f"{obj.name} · {obj.start_date:%d.%m.%Y} — "
            f"{obj.end_date:%d.%m.%Y}"
            + ("" if obj.for_all_groups else " · не весь колледж")
        )

    if key == "duty":
        return (
            f"{WEEKDAY_NAMES.get(obj.weekday, obj.weekday)} · "
            f"{obj.shift_id} смена · {obj.teacher.teacher_name}"
        )

    return (
        f"{obj.pair_name} · {obj.teacher.teacher_name} · "
        f"{obj.faculty.code}, {obj.course_id} курс"
    )


def find_item(key, raw_id):
    """Запись по номеру из адреса или формы; None, если её нет."""
    try:
        pk = int(raw_id)
    except (TypeError, ValueError):
        return None

    if pk <= 0 or pk > 2147483647:
        return None

    return _queryset(key).filter(pk=pk).first()


# ---------------------------------------------------------------------------
# Удаление: что мешает и что удалится вместе с записью
# ---------------------------------------------------------------------------

def delete_blocker(key, obj):
    """Текст причины, по которой запись нельзя удалить, или пустая строка."""
    # Факультет с группами или парами не удалить: на нём держатся их названия
    # и привязки. Остальное удаляется с предупреждением.
    if key == "group_tag":
        groups = Group.objects.filter(group_tag=obj).count()
        pairs = Pair.objects.filter(faculty=obj).count()

        if groups or pairs:
            parts = []

            if groups:
                parts.append(f"групп: {groups}")

            if pairs:
                parts.append(f"пар: {pairs}")

            return (
                "Факультет нельзя удалить, пока к нему относятся "
                + ", ".join(parts)
                + ". Сначала удалите их."
            )

    return ""


def _marks_of(pair):
    """Сколько записей дневника связано с парой (приложение diary)."""
    from django.apps import apps

    return apps.get_model("diary", "Mark").objects.filter(pair=pair).count()


def _parts(pairs):
    """«подпись — число» только для ненулевых значений."""
    return [f"{label} — {count}" for label, count in pairs if count]


def delete_warning(key, obj):
    """Что произойдёт при удалении (для подтверждения). Может быть пустым."""
    if key == "teacher_tag":
        count = Teacher.objects.filter(teacher_tag=obj).count()

        if count:
            return f"Тег будет снят у преподавателей: {count}."

    if key == "semester":
        return "Оценки и расписание не удаляются: пропадёт только период."

    if key == "academic_year":
        return (
            "Удалится только учебный год: семестры, расписание и оценки "
            "остаются."
        )

    if key == "period":
        return "Удалится только период: расписание и оценки не меняются."

    if key == "duty":
        return "Удалится только это дежурство, расписание не меняется."

    if key == "group":
        removed = _parts([
            ("занятия в расписании", Day.objects.filter(group=obj).count()),
            ("разовые правки", ScheduleChange.objects.filter(
                group=obj).count()),
            ("привязки пар", PairGroup.objects.filter(group=obj).count()),
        ])
        students = Profile.objects.filter(group=obj).count()
        text = []

        if removed:
            text.append("Вместе с группой удалятся: " + ", ".join(removed) + ".")
            text.append("Сами пары останутся.")

        if students:
            text.append(f"Студенты ({students}) останутся без группы.")

        return " ".join(text)

    if key == "pair":
        parts = _parts([
            ("занятия в расписании", Day.objects.filter(pair=obj).count()),
            ("разовые правки", ScheduleChange.objects.filter(
                pair=obj).count()),
            ("записи дневника", _marks_of(obj)),
        ])

        if parts:
            return "Вместе с парой удалятся: " + ", ".join(parts) + "."

    return ""


# ---------------------------------------------------------------------------
# Смена преподавателя у пары
# ---------------------------------------------------------------------------

def pair_teacher_conflict(pair, teacher):
    """Текст предупреждения, если новый преподаватель окажется в двух местах.

    Проверяется постоянное расписание: каждое занятие этой пары не должно
    совпасть по дню и номеру с другой парой того же преподавателя. Это только
    предупреждение: изменение всё равно сохраняется.
    """
    for slot in Day.objects.filter(pair=pair):
        other = next(
            (
                day for day in Day.objects.filter(
                    weekday_id=slot.weekday_id,
                    pair_number=slot.pair_number,
                    pair__teacher=teacher,
                ).exclude(pair=pair).select_related("group")
                if weeks_compatible(slot.week, day.week)
            ),
            None,
        )

        if other is not None:
            weekday = WEEKDAY_NAMES.get(slot.weekday_id, slot.weekday_id)

            return (
                f"{teacher.teacher_name} в это же время ведёт занятие у группы "
                f"{other.group.group_name} ({weekday}, пара "
                f"{slot.pair_number}). Проверьте расписание."
            )

    return ""
