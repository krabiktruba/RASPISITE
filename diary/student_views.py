"""Журнал студента: страницы «Журнал» (карточки) и предмета (раунд 67)."""

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from schedule.access import full_name, own_group_id, own_teacher_id, user_role
from schedule.models import ROLE_STUDENT, Group
from schedule.practice_work import can_view as can_view_practice
from schedule.practice_work import practice_results

from .student_journal import (
    ALL_MONTHS,
    SCOPE_ALL,
    SCOPE_OWN,
    current_semester,
    pair_page,
    semester_label,
    subject_cards,
    view_scope,
)
from .student_overall import overall_page, semester_results


def _target(request, user_id):
    """Студент, чей журнал открыт, и что можно смотреть: (студент, scope, свой).

    Без user_id — собственный журнал студента. Не студенту такая страница не
    нужна (администратора и преподавателя ведём на их журнал), чужому —
    403, если прав нет.
    """
    if user_id is None:
        if user_role(request.user) != ROLE_STUDENT:
            return None, None, True

        return request.user, SCOPE_ALL, True

    student = get_object_or_404(
        get_user_model().objects.select_related("profile"), pk=user_id
    )

    if user_role(student) != ROLE_STUDENT:
        raise Http404("Это не студент.")

    scope = view_scope(request.user, student)

    if scope is None:
        raise PermissionDenied

    return student, scope, student.pk == request.user.pk


def _common(request, student, scope, mine):
    """Общее для обеих страниц: группа, семестр, сегодня, ссылки «в журнал»."""
    today = timezone.localdate()
    group_id = own_group_id(student)
    group = Group.objects.filter(pk=group_id).first() if group_id else None
    semester = current_semester(today)
    teacher_id = own_teacher_id(request.user) if scope == SCOPE_OWN else None

    return {
        "student": student,
        "student_name": full_name(student) or student.get_username(),
        "group": group,
        "group_id": group_id,
        "semester": semester,
        "semester_label": semester_label(semester) if semester else "",
        "today": today,
        "mine": mine,
        "scope_own": scope == SCOPE_OWN,
        "teacher_id": teacher_id,
    }


def _journal_url(student, mine):
    if mine:
        return reverse("my_journal")

    return reverse("student_journal", kwargs={"user_id": student.pk})


@login_required
def student_journal(request, user_id=None):
    """Карточки предметов студента за текущий семестр."""
    student, scope, mine = _target(request, user_id)

    if student is None:
        return redirect("diary_home")

    context = _common(request, student, scope, mine)
    semester = context["semester"]
    cards = []

    if semester and context["group_id"]:
        cards = subject_cards(
            student, context["group_id"], semester, context["today"],
            scope=scope, teacher_id=context["teacher_id"],
        )

        for card in cards:
            card["url"] = _pair_url(student, mine, card["pair_id"])

    context["cards"] = cards

    return render(request, "diary/student_journal.html", context)


def _pair_url(student, mine, pair_id, month=None):
    if mine:
        url = reverse("my_pair", kwargs={"pair_id": pair_id})
    else:
        url = reverse(
            "student_pair", kwargs={"user_id": student.pk, "pair_id": pair_id}
        )

    return f"{url}?month={month}" if month else url


@login_required
def student_pair(request, pair_id, user_id=None):
    """Страница предмета: оценки по датам, месяцами, и итоги по предмету."""
    student, scope, mine = _target(request, user_id)

    if student is None:
        return redirect("diary_home")

    context = _common(request, student, scope, mine)
    semester = context["semester"]
    page = None

    if semester and context["group_id"]:
        page = pair_page(
            student, context["group_id"], semester, pair_id,
            context["today"], request.GET.get("month", ""),
            scope=scope, teacher_id=context["teacher_id"],
        )

    if page is None:
        raise Http404("У студента нет такого предмета в этом семестре.")

    context.update(page)
    context["journal_url"] = _journal_url(student, mine)
    context["previous_url"] = (
        _pair_url(student, mine, pair_id, page["previous"])
        if page["previous"] else ""
    )
    context["following_url"] = (
        _pair_url(student, mine, pair_id, page["following"])
        if page["following"] else ""
    )
    context["all_url"] = _pair_url(student, mine, pair_id, ALL_MONTHS)

    for month in page["months"]:
        month["url"] = _pair_url(student, mine, pair_id, month["key"])

    return render(request, "diary/student_pair.html", context)


def _all_url(student, mine, month=None):
    if mine:
        url = reverse("my_all")
    else:
        url = reverse("student_all", kwargs={"user_id": student.pk})

    return f"{url}?month={month}" if month else url


@login_required
def student_all(request, user_id=None):
    """«Общий журнал»: предметы × даты текущего семестра и итоги по семестрам.

    Преподавателю, который видит только свои предметы, эта страница
    недоступна: она сводит все предметы студента.
    """
    student, scope, mine = _target(request, user_id)

    if student is None:
        return redirect("diary_home")

    if scope == SCOPE_OWN:
        raise PermissionDenied

    context = _common(request, student, scope, mine)
    semester = context["semester"]
    page = {
        "rows": [], "columns": [], "months": [],
        "history": semester_results(student),
    }

    if semester and context["group_id"]:
        page = overall_page(
            student, context["group_id"], semester, context["today"],
            request.GET.get("month", ""), scope=scope,
        )

        for row in page["rows"]:
            row["url"] = _pair_url(student, mine, row["pair_id"])

        for month in page["months"]:
            month["url"] = _all_url(student, mine, month["key"])

        page["previous_url"] = (
            _all_url(student, mine, page["previous"]) if page["previous"] else ""
        )
        page["following_url"] = (
            _all_url(student, mine, page["following"]) if page["following"] else ""
        )
        page["all_url"] = _all_url(student, mine, ALL_MONTHS)

    practice = practice_results(student)

    for item in practice:
        # ссылка только тем, кто вправе открыть практику студента
        item["linked"] = can_view_practice(request.user, item["item"])

    context.update(page)
    context["practice"] = practice
    context["journal_url"] = _journal_url(student, mine)

    return render(request, "diary/student_all.html", context)
