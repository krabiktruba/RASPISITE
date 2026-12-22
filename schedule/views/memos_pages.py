"""Записки: создать, изменить, удалить (раунд 60).

Записка показывается в субботней карточке недели (см. memos.py).
"""

import re
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from ..dates import parse_date, short_label
from ..memos import (
    WEEKS_AHEAD_MAX,
    can_edit,
    can_write,
    monday_of,
    notify_memo,
    person_name,
    saturday_of,
    writable_groups,
    writable_students,
)
from ..models import (
    MEMO_ALL,
    MEMO_GROUPS,
    MEMO_SCOPE_CHOICES,
    MEMO_STUDENTS,
    MEMO_TEXT_MAX,
    Memo,
)
from ..palette import fix_color
from .common import _int_param

COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _ids(values):
    result = set()

    for value in values:
        number = _int_param(value)

        if number:
            result.add(number)

    return result


def _back(group_id, saturday):
    """Куда вернуться: суббота этой недели в расписании группы."""
    if group_id:
        return redirect(
            reverse("group_schedule", args=[group_id])
            + f"?date={saturday.isoformat()}"
        )

    return redirect(reverse("groups") + f"?date={saturday.isoformat()}")


def _parse(request, memo, today):
    """Разбирает форму: (данные, список ошибок)."""
    post = request.POST
    user = request.user
    errors = []

    text = " ".join((post.get("text") or "").split())

    if not text:
        errors.append("Напишите текст записки.")
    elif len(text) > MEMO_TEXT_MAX:
        errors.append(
            f"Текст слишком длинный (не больше {MEMO_TEXT_MAX} символов)."
        )

    week = parse_date(post.get("week"), None)

    if week is None:
        errors.append("Укажите неделю: любую дату этой недели.")
        week = monday_of(today)
    else:
        week = monday_of(week)
        keeps_week = memo is not None and memo.week_start == week

        if week < monday_of(today) and not keeps_week:
            errors.append("Записку нельзя назначить на прошедшую неделю.")

        if week > monday_of(today) + timedelta(weeks=WEEKS_AHEAD_MAX):
            errors.append(
                f"Записку можно назначить не дальше чем на "
                f"{WEEKS_AHEAD_MAX} недель вперёд."
            )

    scope = post.get("scope")

    if scope not in dict(MEMO_SCOPE_CHOICES):
        scope = MEMO_GROUPS
        errors.append("Выберите, кому адресована записка.")

    allowed_groups = list(writable_groups(user))
    allowed_ids = {group.pk for group in allowed_groups}
    group_ids = _ids(post.getlist("groups")) & allowed_ids
    student_ids = set()

    if scope == MEMO_ALL and not user.is_staff:
        # У преподавателя «все» — это все его группы
        scope, group_ids = MEMO_GROUPS, set(allowed_ids)

    if scope == MEMO_GROUPS and not group_ids:
        errors.append("Выберите хотя бы одну группу.")

    if scope == MEMO_STUDENTS:
        group_ids = set()
        allowed_students = {
            student.pk for student in writable_students(allowed_groups)
        }
        student_ids = _ids(post.getlist("students")) & allowed_students

        if not student_ids:
            errors.append("Выберите хотя бы одного студента.")

    if scope == MEMO_ALL:
        group_ids = set()

    color = ""

    if user.is_staff and post.get("use_color") == "1":
        raw = (post.get("color") or "").strip()

        if COLOR_RE.match(raw):
            color = fix_color(raw)
        else:
            errors.append("Цвет нужно указать в виде #RRGGBB.")

    return {
        "text": text,
        "week_start": week,
        "scope": scope,
        "group_ids": group_ids,
        "student_ids": student_ids,
        "bold": post.get("bold") == "1",
        "italic": post.get("italic") == "1",
        "important": post.get("important") == "1",
        "color": color,
    }, errors


def _form_values(memo, request):
    """Что подставить в форму: из запроса (после ошибки) или из записки."""
    if request.method == "POST":
        post = request.POST

        return {
            "text": post.get("text", ""),
            "week": post.get("week", ""),
            "scope": post.get("scope", MEMO_GROUPS),
            "groups": _ids(post.getlist("groups")),
            "students": _ids(post.getlist("students")),
            "bold": post.get("bold") == "1",
            "italic": post.get("italic") == "1",
            "important": post.get("important") == "1",
            "use_color": post.get("use_color") == "1",
            "color": post.get("color", ""),
        }

    if memo is not None:
        return {
            "text": memo.text,
            "week": memo.week_start.isoformat(),
            "scope": memo.scope,
            "groups": {g.pk for g in memo.groups.all()},
            "students": {u.pk for u in memo.students.all()},
            "bold": memo.bold,
            "italic": memo.italic,
            "important": memo.important,
            "use_color": bool(memo.color),
            "color": memo.color,
        }

    week = parse_date(request.GET.get("week"), None) or timezone.localdate()
    group_id = _int_param(request.GET.get("group"))

    return {
        "text": "",
        "week": monday_of(week).isoformat(),
        "scope": MEMO_GROUPS,
        "groups": {group_id} if group_id else set(),
        "students": set(),
        "bold": False,
        "italic": False,
        "important": False,
        "use_color": False,
        "color": "",
    }


@login_required
def memo_form(request, memo_id=None):
    """Создание и правка записки (админ и преподаватель)."""
    if not can_write(request.user):
        raise PermissionDenied

    memo = None

    if memo_id is not None:
        memo = get_object_or_404(Memo, pk=memo_id)

        if not can_edit(request.user, memo):
            raise PermissionDenied

    today = timezone.localdate()
    back_group = _int_param(
        request.POST.get("back") or request.GET.get("group")
    )
    errors = []

    if request.method == "POST":
        data, errors = _parse(request, memo, today)

        if not errors:
            with transaction.atomic():
                was_important = memo.important if memo else False

                if memo is None:
                    memo = Memo(author=request.user)

                memo.text = data["text"]
                memo.week_start = data["week_start"]
                memo.scope = data["scope"]
                memo.bold = data["bold"]
                memo.italic = data["italic"]
                memo.important = data["important"]
                memo.color = data["color"]
                memo.save()
                memo.groups.set(data["group_ids"])
                memo.students.set(data["student_ids"])

            if memo.important and not was_important:
                notify_memo(memo)

            messages.success(
                request,
                f"Записка сохранена: неделя с {short_label(memo.week_start)}.",
            )

            return _back(back_group, saturday_of(memo.week_start))

    groups = list(writable_groups(request.user))
    values = _form_values(memo, request)
    students = []

    if request.user.is_staff or groups:
        students = [
            {
                "pk": student.pk,
                "name": person_name(student),
                "group": student.profile.group.group_name,
                "group_id": student.profile.group_id,
            }
            for student in writable_students(groups)
        ]

    return render(request, "memo_form.html", {
        "memo": memo,
        "values": values,
        "errors": errors,
        "groups": groups,
        "courses": sorted({group.group_course_id for group in groups}),
        "students": students,
        "scopes": [
            (MEMO_ALL, (
                "Все группы" if request.user.is_staff else "Все мои группы"
            )),
            (MEMO_GROUPS, "Выбранные группы"),
            (MEMO_STUDENTS, "Выбранные студенты"),
        ],
        "is_admin": request.user.is_staff,
        "text_max": MEMO_TEXT_MAX,
        "weeks_max": WEEKS_AHEAD_MAX,
        "back_group": back_group or "",
    })


@login_required
def memo_delete(request, memo_id):
    """Удаление записки автором или админом (только POST)."""
    memo = get_object_or_404(Memo, pk=memo_id)

    if request.method != "POST":
        raise Http404

    if not can_edit(request.user, memo):
        raise PermissionDenied

    saturday = saturday_of(memo.week_start)
    memo.delete()
    messages.success(request, "Записка удалена.")

    return _back(_int_param(request.POST.get("back")), saturday)
