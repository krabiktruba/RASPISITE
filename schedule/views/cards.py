"""Карточки студента, преподавателя и группы."""

from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Prefetch
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse

from ..access import (
    can_view_group_students,
    can_view_student,
    full_name,
    own_group_id,
    own_teacher_id,
    user_role,
)
from ..models import (
    ROLE_STUDENT,
    ROLE_TEACHER,
    Group,
    Pair,
    Profile,
    Teacher,
)


@login_required
def student_card(request, user_id):
    """Профиль студента: ФИО, логин, группа, куратор и тег группы.

    Видят администратор, сам студент и куратор его группы; остальным 403.
    Если такого пользователя нет или он не студент — 404.
    """
    student = get_object_or_404(
        get_user_model().objects.select_related("profile"), pk=user_id
    )

    if user_role(student) != ROLE_STUDENT:
        raise Http404("Это не студент.")

    if not can_view_student(request.user, student):
        raise PermissionDenied

    group = None
    group_id = own_group_id(student)

    if group_id:
        group = Group.objects.select_related(
            "group_tag", "group_curator"
        ).filter(pk=group_id).first()

    context = {
        "student": student,
        "student_name": full_name(student) or student.get_username(),
        "group": group,
        "curator": group.group_curator if group else None,
        "from_users": request.user.is_staff,
        "edit_url": _user_row_url(student) if request.user.is_staff else None,
    }

    return render(request, "student_card.html", context)


def _user_row_url(account):
    """Список пользователей, отфильтрованный по логину, с выделенной строкой."""
    return reverse("users") + "?" + urlencode(
        {"q": account.get_username(), "new": account.pk}
    )


def _name_sort_key(profile):
    user = profile.user

    return (
        user.last_name.lower(), user.first_name.lower(),
        profile.patronymic.lower(), user.username.lower(),
    )


@login_required
def teacher_card(request, teacher_id):
    """Профиль преподавателя: тег, учётная запись, группы и пары.

    Открыть может любой вошедший (расписание преподавателя и так общее),
    но логин (почту) видят только администратор и сам преподаватель.
    Старые записи без учётной записи тоже открываются: это история.
    """
    teacher = get_object_or_404(
        Teacher.objects.select_related("teacher_tag"),
        pk=teacher_id,
    )
    profile = Profile.objects.filter(
        teacher=teacher, role=ROLE_TEACHER
    ).select_related("user").first()
    account = profile.user if profile else None
    is_self = own_teacher_id(request.user) == teacher.pk
    show_login = account is not None and (request.user.is_staff or is_self)

    curated = list(
        Group.objects.filter(group_curator=teacher)
        .select_related("group_tag")
        .order_by("group_name", "group_id")
    )
    pairs = list(
        Pair.objects.filter(teacher=teacher)
        .prefetch_related(Prefetch(
            "groups", queryset=Group.objects.order_by("group_name", "group_id")
        ))
        .order_by("pair_name", "pair_id")
    )

    context = {
        "teacher": teacher,
        "account": account,
        "show_login": show_login,
        "has_account": account is not None,
        "curated_groups": curated,
        "pairs": pairs,
        "from_users": request.user.is_staff,
        # «Редактировать»: строка преподавателя в списке пользователей
        "edit_url": (
            _user_row_url(account)
            if request.user.is_staff and account is not None
            else None
        ),
    }

    return render(request, "teacher_card.html", context)


@login_required
def group_card(request, group_id):
    """Профиль группы: куратор, тег, студенты, пары и преподаватели.

    Открыть может любой вошедший. Список студентов видят администратор и
    куратор группы, остальным показывается только их число.
    """
    group = get_object_or_404(
        Group.objects.select_related(
            "group_tag", "group_curator",
            "group_curator__teacher_tag",
            "group_course", "shift",
        ),
        pk=group_id,
    )

    students_qs = Profile.objects.filter(
        group=group, role=ROLE_STUDENT, user__is_staff=False
    ).select_related("user")
    show_students = can_view_group_students(request.user, group)
    students = []

    if show_students:
        for profile in sorted(students_qs, key=_name_sort_key):
            students.append({
                "user": profile.user,
                "name": full_name(profile.user, profile)
                or profile.user.get_username(),
            })

        student_count = len(students)
    else:
        student_count = students_qs.count()

    pairs = list(
        Pair.objects.filter(groups=group)
        .select_related("teacher", "teacher__teacher_tag")
        .order_by("pair_name", "pair_id")
    )

    context = {
        "group": group,
        "curator": group.group_curator,
        "show_students": show_students,
        "students": students,
        "student_count": student_count,
        "pairs": pairs,
        "from_users": request.user.is_staff,
    }

    return render(request, "group_card.html", context)
