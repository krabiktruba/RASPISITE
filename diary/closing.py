"""Законченные и закрытые предметы (раунд 68).

Как это устроено (твой ответ C3.2): когда семестр кончился (дата в Кузне),
предмет группы попадает в список «законченных». Закрыть его можно, когда у
каждого студента группы есть итог: у процентного предмета хотя бы одна
оценка баллами, у зачётного — «З» или «НЗ». У закрытого предмета оценки за
даты этого семестра в таблице группы не правятся. Закрыть может
администратор и преподаватель предмета, открыть заново — только
администратор.

Какие предметы считаются: те, по которым в семестре есть хотя бы одна оценка
(так список не зависит от расписания, которое со временем меняется).
"""

from collections import defaultdict

from schedule.access import full_name, own_teacher_id, user_role
from schedule.models import (
    GRADING_CREDIT,
    ROLE_ADMIN,
    ROLE_STUDENT,
    Group,
    Pair,
    Profile,
    Semester,
)

from .models import CREDIT_KINDS, MARK_SCORE, Mark, SubjectClosure

# ---------------------------------------------------------------------------
# Замок в таблице группы
# ---------------------------------------------------------------------------


def closed_ranges(group_id):
    """Закрытые предметы группы: [(пара, начало, конец семестра)]."""
    return [
        (closure.pair_id, closure.semester.start_date,
         closure.semester.end_date)
        for closure in SubjectClosure.objects.filter(
            group_id=group_id
        ).select_related("semester")
    ]


def is_locked(ranges, pair_id, day):
    """Закрыт ли предмет на дату занятия."""
    return any(
        pair == pair_id and first <= day <= last
        for pair, first, last in ranges
    )


# ---------------------------------------------------------------------------
# Что можно закрыть
# ---------------------------------------------------------------------------


def finished_semesters(today):
    """Семестры, которые уже кончились, новые первыми."""
    return list(
        Semester.objects.filter(end_date__lt=today).order_by("-end_date")
    )


def _can_see(user, role, pair):
    if role == ROLE_ADMIN:
        return True

    teacher_id = own_teacher_id(user)

    return bool(teacher_id) and pair.teacher_id == teacher_id


def _students_by_group(group_ids):
    """Студенты групп: {группа: [(id, ФИО)]} по алфавиту."""
    profiles = Profile.objects.filter(
        group_id__in=group_ids, role=ROLE_STUDENT, user__is_staff=False
    ).select_related("user")
    result = defaultdict(list)

    for profile in sorted(
        profiles,
        key=lambda item: (
            item.user.last_name.lower(), item.user.first_name.lower(),
            item.patronymic.lower(), item.user.username.lower(),
        ),
    ):
        result[profile.group_id].append((
            profile.user_id,
            full_name(profile.user, profile) or profile.user.get_username(),
        ))

    return result


def _has_result(pair, kinds_and_scores):
    """Есть ли итог у студента по предмету: баллы или «З»/«НЗ»."""
    if pair.grading == GRADING_CREDIT:
        return any(kind in CREDIT_KINDS for kind in kinds_and_scores)

    return MARK_SCORE in kinds_and_scores


def finished_subjects(user, today, semester_ids=None):
    """Законченные предметы для пользователя: список по семестрам.

    Возвращает [{semester, items: [{pair, group, closure, total, missing,
    can_close}]}], новые семестры первыми. missing — ФИО студентов без итога.
    """
    role = user_role(user)
    result = []

    for semester in finished_semesters(today):
        if semester_ids is not None and semester.pk not in semester_ids:
            continue

        marks = Mark.objects.filter(
            lesson_date__range=(semester.start_date, semester.end_date),
            student__profile__group__isnull=False,
        ).values_list(
            "pair_id", "student__profile__group_id", "student_id", "kind"
        )
        seen = defaultdict(lambda: defaultdict(set))

        for pair_id, group_id, student_id, kind in marks:
            seen[(pair_id, group_id)][student_id].add(kind)

        if not seen:
            continue

        pairs = {
            pair.pk: pair for pair in Pair.objects.filter(
                pk__in={pair_id for pair_id, _ in seen}
            ).select_related("teacher")
        }
        group_ids = {group_id for _, group_id in seen}
        groups = {
            group.pk: group for group in Group.objects.filter(pk__in=group_ids)
        }
        students = _students_by_group(group_ids)
        closures = {
            (closure.pair_id, closure.group_id): closure
            for closure in SubjectClosure.objects.filter(
                semester=semester
            ).select_related("closed_by")
        }
        items = []

        for (pair_id, group_id), by_student in seen.items():
            pair = pairs.get(pair_id)

            if pair is None or not _can_see(user, role, pair):
                continue

            members = students.get(group_id, [])
            missing = [
                name for student_id, name in members
                if not _has_result(pair, by_student.get(student_id, set()))
            ]
            items.append({
                "semester": semester,
                "pair": pair,
                "group": groups[group_id],
                "closure": closures.get((pair_id, group_id)),
                "total": len(members),
                "missing": missing,
                "can_close": bool(members) and not missing,
            })

        items.sort(key=lambda item: (
            item["group"].group_name.casefold(),
            item["pair"].pair_name.casefold(),
        ))

        if items:
            result.append({"semester": semester, "items": items})

    return result


# ---------------------------------------------------------------------------
# Действия
# ---------------------------------------------------------------------------


def close_subject(user, today, pair_id, group_id, semester_id):
    """Закрывает предмет. Возвращает (получилось, сообщение)."""
    groups = finished_subjects(user, today, {semester_id})

    for block in groups:
        for item in block["items"]:
            if item["pair"].pk != pair_id or item["group"].pk != group_id:
                continue

            if item["closure"] is not None:
                return False, "Предмет уже закрыт."

            if not item["can_close"]:
                return False, "Не у всех студентов есть итог."

            SubjectClosure.objects.create(
                pair=item["pair"], group=item["group"],
                semester=block["semester"], closed_by=user,
            )

            return True, (
                f"Закрыто: {item['pair'].pair_name}, "
                f"{item['group'].group_name}."
            )

    return False, "Такого законченного предмета нет."


def reopen_subject(user, closure_id):
    """Открывает предмет заново (только администратор)."""
    if user_role(user) != ROLE_ADMIN:
        return False, "Открыть закрытый предмет может только администратор."

    closure = SubjectClosure.objects.filter(pk=closure_id).select_related(
        "pair", "group"
    ).first()

    if closure is None:
        return False, "Такого закрытия нет."

    name = f"{closure.pair.pair_name}, {closure.group.group_name}"
    closure.delete()

    return True, f"Открыто заново: {name}."
