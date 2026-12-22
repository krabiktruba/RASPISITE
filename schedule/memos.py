"""Записки в субботней карточке (раунд 60): права, видимость, получатели.

Записка назначается на неделю (хранится понедельник) и показывается в
субботней карточке этой недели. Видимость:
  админ        — все записки, адресованные группе (и личные);
  преподаватель — адресованные группе, кроме личных; личные — только свои;
  студент      — «общ», записки его группы и личные ему.
Куратор личные записки студентов не видит (твой ответ C8.3).
Править и удалять может автор и админ.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse

from .access import full_name, own_group_id, own_teacher_id
from .models import (
    MEMO_ALL,
    MEMO_GROUPS,
    MEMO_STUDENTS,
    NOTE_NOTE,
    ROLE_STUDENT,
    Group,
    Memo,
)
from .notifications import notify

# На сколько недель вперёд можно назначить записку
WEEKS_AHEAD_MAX = 52

# Сколько адресатов перечислять в подписи записки
TARGETS_SHOWN = 3

LABELS = {MEMO_ALL: "общ", MEMO_GROUPS: "группа", MEMO_STUDENTS: "лс"}

User = get_user_model()


def monday_of(day):
    return day - timedelta(days=day.weekday())


def saturday_of(monday):
    return monday + timedelta(days=5)


def can_write(user):
    """Писать записки могут админы и преподаватели."""
    return bool(
        user.is_authenticated and (user.is_staff or own_teacher_id(user))
    )


def can_edit(user, memo):
    """Править и удалять: автор и админ."""
    if not user.is_authenticated:
        return False

    if user.is_staff:
        return True

    return memo.author_id == user.pk and can_write(user)


def writable_groups(user):
    """Группы, которым пользователь может писать: админу все, преподавателю
    те, где он ведёт пару, куратор или заменял."""
    groups = Group.objects.select_related("group_course").order_by(
        "group_name", "group_id"
    )

    if user.is_staff:
        return groups

    teacher_id = own_teacher_id(user)

    if not teacher_id:
        return groups.none()

    from diary.lessons import teacher_group_ids

    return groups.filter(pk__in=teacher_group_ids(teacher_id))


def writable_students(groups):
    """Активные студенты этих групп (queryset) с профилем."""
    return User.objects.filter(
        is_active=True, is_staff=False, profile__role=ROLE_STUDENT,
        profile__group__in=list(groups),
    ).select_related("profile", "profile__group").order_by(
        "profile__group__group_name", "last_name", "first_name", "username"
    )


def person_name(user):
    return full_name(user) or user.get_username()


def _group_of_student(user):
    profile = getattr(user, "profile", None)

    return profile.group_id if profile else None


def _shown(names):
    names = list(names)
    text = ", ".join(names[:TARGETS_SHOWN])
    rest = len(names) - TARGETS_SHOWN

    return f"{text} и ещё {rest}" if rest > 0 else text


def _target_text(memo, group_names, student_names):
    if memo.scope == MEMO_ALL:
        return "все группы"

    if memo.scope == MEMO_GROUPS:
        return _shown(sorted(group_names))

    return _shown(sorted(student_names))


def _style(memo):
    return f"color: {memo.color};" if memo.color else ""


def visible_memos(user, groups, monday):
    """Записки недели для карточек групп: {group_id: [описания]}.

    Один запрос записок и два на их группы и студентов, сколько бы групп
    ни было на странице.
    """
    result = {group.pk: [] for group in groups}
    memos = list(
        Memo.objects.filter(week_start=monday)
        .select_related("author", "author__profile")
        .prefetch_related("groups", "students__profile")
    )

    if not memos or not result:
        return result

    teacher_id = own_teacher_id(user)
    student_group = own_group_id(user)

    for memo in memos:
        group_names = {g.pk: g.group_name for g in memo.groups.all()}
        students = list(memo.students.all())
        student_groups = {u.pk: _group_of_student(u) for u in students}
        text = _target_text(
            memo, group_names.values(),
            [person_name(u) for u in students],
        )

        for group in groups:
            if not _addressed(memo, group.pk, group_names, student_groups):
                continue

            if not _allowed(
                user, memo, group.pk, teacher_id, student_group,
                student_groups,
            ):
                continue

            result[group.pk].append({
                "memo": memo,
                "label": LABELS[memo.scope],
                "target": text,
                "style": _style(memo),
                "author": (
                    person_name(memo.author) if memo.author_id else "—"
                ),
                "can_edit": can_edit(user, memo),
            })

    for items in result.values():
        items.sort(key=lambda item: (
            not item["memo"].important,
            -item["memo"].created_at.timestamp(),
        ))

    return result


def _addressed(memo, group_id, group_names, student_groups):
    if memo.scope == MEMO_ALL:
        return True

    if memo.scope == MEMO_GROUPS:
        return group_id in group_names

    return group_id in student_groups.values()


def _allowed(user, memo, group_id, teacher_id, student_group, student_groups):
    if user.is_staff:
        return True

    if teacher_id:
        return memo.scope != MEMO_STUDENTS or memo.author_id == user.pk

    if memo.scope == MEMO_ALL:
        return True

    if student_group is None or student_group != group_id:
        return False

    if memo.scope == MEMO_GROUPS:
        return True

    return user.pk in student_groups


def recipients(memo):
    """Активные студенты, которым адресована записка (без автора)."""
    students = User.objects.filter(
        is_active=True, is_staff=False, profile__role=ROLE_STUDENT
    ).select_related("profile")

    if memo.scope == MEMO_GROUPS:
        students = students.filter(profile__group__in=memo.groups.all())
    elif memo.scope == MEMO_STUDENTS:
        students = students.filter(pk__in=memo.students.all())

    if memo.author_id:
        students = students.exclude(pk=memo.author_id)

    return students


def notify_memo(memo):
    """Уведомление студентам о записке. Только для «важных» (твой ответ C8.8)."""
    if not memo.important:
        return 0

    saturday = saturday_of(memo.week_start)
    by_group = {}

    for student in recipients(memo):
        by_group.setdefault(_group_of_student(student), []).append(student)

    sent = 0

    for group_id, students in by_group.items():
        url = (
            reverse("group_schedule", args=[group_id])
            + f"?date={saturday.isoformat()}"
            if group_id else ""
        )
        sent += notify(
            students, NOTE_NOTE, "Важная записка", memo.text,
            url=url, on_date=saturday,
        )

    return sent
