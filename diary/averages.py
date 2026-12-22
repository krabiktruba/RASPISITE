"""Журнал в режиме «только средние»: студенты × предметы и общий балл.

Считается одним запросом к таблице оценок, без разбора расписания по дням,
поэтому работает на любых периодах и числе групп, где полная таблица занятий
была бы слишком тяжёлой.

Что считается. Берутся только оценки (баллы) за период; «Н», «Б», «З» и «НЗ» в
среднее не входят. Среднее — взвешенное по типам оценок (diary.grading):
оценки одного типа усредняются, среднее типа умножается на его долю.
Предмет — название пары; одноимённые пары разных групп и преподавателей
сливаются в один столбец. «Общий» — то же правило по всем баллам студента
сразу (а не среднее средних по предметам), как «Средний» в полной таблице.
В зачётном предмете вместо среднего стоит последний итог: «З» или «НЗ».
Оценка учитывается, если она записана на дату из периода: если занятие потом
отменили или перенесли, а оценку не удалили, она останется в среднем (в
полной таблице такого занятия нет, и оценка не видна).

Кто что видит — то же правило, что в полной таблице: администратор и куратор
группы видят все оценки группы, остальные преподаватели — оценки только своих
занятий (пара преподавателя или оценка, которую поставил он сам).
"""

from django.db.models import Count, Q, Sum

from schedule.access import full_name

from .grading import Scale, count_of, merge, round_half_up
from .models import CREDIT_KINDS, MARK_SCORE, MARK_SHORT, Mark

# Если студентов больше, строки студентов не выводятся: остаются итоги групп
MAX_STUDENT_ROWS = 2000


def format_average(value):
    """«78,5» (округление от .5 вверх); без оценок — тире."""
    if value is None:
        return "—"

    return f"{round_half_up(value, 1):.1f}".replace(".", ",")


def _visible(full_ids, partial_ids, teacher_id):
    visible = Q(student_id__in=list(full_ids))

    if partial_ids and teacher_id is not None:
        visible |= Q(student_id__in=list(partial_ids)) & (
            Q(pair__teacher_id=teacher_id) | Q(teacher_id=teacher_id)
        )

    return visible


def score_sums(full_ids, partial_ids, teacher_id, first, last, subjects=(),
               scale=None):
    """Баллы по типам: {(студент, предмет): {id типа: [сумма, число]}}.

    full_ids — студенты, чьи оценки видны целиком; partial_ids — студенты
    групп, где преподаватель teacher_id видит только свои занятия.
    """
    scale = scale or Scale()
    queryset = Mark.objects.filter(
        _visible(full_ids, partial_ids, teacher_id),
        kind=MARK_SCORE,
        score__isnull=False,
        lesson_date__range=(first, last),
    )

    if subjects:
        queryset = queryset.filter(pair__pair_name__in=list(subjects))

    rows = queryset.values(
        "student_id", "pair__pair_name", "grade_type_id"
    ).annotate(total=Sum("score"), count=Count("pk"))
    result = {}

    for row in rows:
        buckets = result.setdefault(
            (row["student_id"], row["pair__pair_name"]), {}
        )
        bucket = buckets.setdefault(scale.key(row["grade_type_id"]), [0, 0])
        bucket[0] += row["total"]
        bucket[1] += row["count"]

    return result


def credit_results(full_ids, partial_ids, teacher_id, first, last,
                   subjects=()):
    """Итоги зачётных предметов: {(студент, предмет): «pass» или «fail»}.

    Побеждает последняя по дате и номеру пары отметка «З» или «НЗ».
    """
    queryset = Mark.objects.filter(
        _visible(full_ids, partial_ids, teacher_id),
        kind__in=CREDIT_KINDS,
        lesson_date__range=(first, last),
    )

    if subjects:
        queryset = queryset.filter(pair__pair_name__in=list(subjects))

    result = {}

    for row in queryset.order_by("lesson_date", "pair_number").values(
        "student_id", "pair__pair_name", "kind"
    ):
        result[(row["student_id"], row["pair__pair_name"])] = row["kind"]

    return result


def _cell(buckets, scale, credit=None):
    """Ячейка: среднее или (в зачётном предмете без баллов) «З» / «НЗ»."""
    count = count_of(buckets)

    if credit and not count:
        return {
            "text": MARK_SHORT[credit], "count": 0, "none": False,
            "credit": credit,
        }

    return {
        "text": format_average(scale.average(buckets)),
        "count": count,
        "none": not count,
        "credit": "",
    }


def build_averages(chosen, students, sums, subjects, scale=None,
                   credits=None):
    """Таблица средних.

    chosen — выбранные группы по порядку; students — профили студентов
    (в нужном порядке); sums — результат score_sums; subjects — предметы,
    которые обязаны быть столбцами (выбранные в фильтре), даже без оценок;
    credits — результат credit_results (необязательно).

    Возвращает словарь: subjects (столбцы), rows (студенты), groups (итоги
    групп, в том же порядке, что chosen), total (итог по всем).
    """
    scale = scale or Scale()
    credits = credits or {}
    columns = sorted(
        {name for _student, name in sums}
        | {name for _student, name in credits} | set(subjects),
        key=str.lower,
    )
    stripe = {group.pk: index % 2 for index, group in enumerate(chosen)}
    names = {group.pk: group.group_name for group in chosen}

    group_sums = {
        group.pk: {name: {} for name in columns} for group in chosen
    }
    group_students = {group.pk: 0 for group in chosen}
    rows = []

    for profile in students:
        cells = []
        student_buckets = {}

        for name in columns:
            buckets = sums.get((profile.user_id, name), {})
            cells.append(
                _cell(buckets, scale, credits.get((profile.user_id, name)))
            )
            merge(student_buckets, buckets)
            merge(group_sums[profile.group_id][name], buckets)

        group_students[profile.group_id] += 1
        rows.append({
            "user": profile.user,
            "name": full_name(profile.user, profile) or profile.user.get_username(),
            "group_id": profile.group_id,
            "group": names[profile.group_id],
            "stripe": "ab"[stripe[profile.group_id]],
            "cells": cells,
            "scores": count_of(student_buckets),
            "overall": format_average(scale.average(student_buckets)),
        })

    groups = []
    grand = {name: {} for name in columns}

    for group in chosen:
        cells = []
        group_all = {}

        for name in columns:
            buckets = group_sums[group.pk][name]
            cells.append(_cell(buckets, scale))
            merge(group_all, buckets)
            merge(grand[name], buckets)

        groups.append({
            "group": group,
            "students": group_students[group.pk],
            "scores": count_of(group_all),
            "cells": cells,
            "overall": format_average(scale.average(group_all)),
        })

    everything = {}

    for buckets in grand.values():
        merge(everything, buckets)

    hidden = len(students) > MAX_STUDENT_ROWS

    return {
        "subjects": columns,
        "rows": [] if hidden else rows,
        "groups": groups,
        "total": {
            "students": len(students),
            "scores": count_of(everything),
            "cells": [_cell(grand[name], scale) for name in columns],
            "overall": format_average(scale.average(everything)),
        },
        "rows_hidden": hidden,
    }
