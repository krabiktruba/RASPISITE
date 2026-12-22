"""Страница «Практика» (раунд 75): список, форма практики и таблица студентов.

Отдельный раздел меню. Практику и данные студентов вводит администратор;
преподаватель видит своих студентов, студент — свою практику.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from ..access import ROLE_ADMIN, user_role
from ..dates import parse_date
from ..models import (
    PRACTICE_NAME_MAX,
    PRACTICE_NOTE_MAX,
    ROLE_STUDENT,
    Group,
    Practice,
    PracticeCompany,
    Profile,
    Teacher,
)
from ..practice import (
    STATE_LABELS,
    assignment_rows,
    check_practice,
    clean_text,
    notify_assignments,
    save_assignments,
    state_of,
    uncovered_days,
    visible_practices,
    visible_rows,
)
from ..practice_export import build_practice_xlsx
from ..xlsx_io import CONTENT_TYPE as XLSX_TYPE
from .common import _int_param, staff_required

SECTIONS = (
    ("now", "Идёт сейчас"),
    ("soon", "Предстоит"),
    ("past", "Завершённые"),
)


def _counts(practices):
    """{id группы: студентов} одним запросом."""
    ids = {practice.group_id for practice in practices}

    if not ids:
        return {}

    found = (
        Profile.objects.filter(
            role=ROLE_STUDENT, group_id__in=ids, user__is_active=True
        )
        .values("group_id")
        .annotate(total=Count("pk"))
    )

    return {item["group_id"]: item["total"] for item in found}


@login_required
def practice_home(request):
    """Практики, которые видит человек, по состоянию."""
    today = timezone.localdate()
    practices = list(
        visible_practices(request.user).annotate(
            filled=Count(
                "assignments", filter=~Q(assignments__company=""), distinct=True
            ),
        )
    )
    totals = _counts(practices)
    sections = {key: [] for key, _label in SECTIONS}

    for practice in practices:
        state = state_of(practice, today)
        sections[state].append({
            "practice": practice,
            "state": state,
            "state_label": STATE_LABELS[state],
            "students": totals.get(practice.group_id, 0),
            "filled": practice.filled,
            "url": reverse(
                "practice_detail", kwargs={"practice_id": practice.pk}
            ),
        })

    # Идущие и будущие — по началу, завершённые — свежие сверху
    sections["now"].sort(key=lambda i: (i["practice"].end_date, i["practice"].pk))
    sections["soon"].sort(key=lambda i: (i["practice"].start_date, i["practice"].pk))
    sections["past"].sort(
        key=lambda i: (i["practice"].end_date, i["practice"].pk), reverse=True
    )

    return render(request, "practice_home.html", {
        "sections": [
            {"key": key, "label": label, "items": sections[key]}
            for key, label in SECTIONS
        ],
        "total": len(practices),
        "is_admin": user_role(request.user) == ROLE_ADMIN,
    })


def _form_values(post, practice=None):
    if post is not None:
        return {
            "group": post.get("group", ""),
            "name": post.get("name", ""),
            "start_date": post.get("start_date", ""),
            "end_date": post.get("end_date", ""),
            "supervisor": post.get("supervisor", ""),
            "note": post.get("note", ""),
        }

    if practice is None:
        return {
            "group": "", "name": "", "start_date": "", "end_date": "",
            "supervisor": "", "note": "",
        }

    return {
        "group": practice.group_id,
        "name": practice.name,
        "start_date": practice.start_date.isoformat(),
        "end_date": practice.end_date.isoformat(),
        "supervisor": practice.supervisor_id or "",
        "note": practice.note,
    }


def _personal_dates_error(practice, start, end):
    """Личные даты студентов не должны выйти за новые даты практики."""
    names = {row["id"]: row["name"] for row in assignment_rows(practice)}
    bad = []

    for item in practice.assignments.all():
        outside = (
            (item.start_date and (item.start_date < start or item.start_date > end))
            or (item.end_date and (item.end_date < start or item.end_date > end))
        )

        if outside:
            bad.append(names.get(item.student_id, str(item.student_id)))

    if not bad:
        return ""

    return (
        "Личные даты вне новых дат практики у: " + ", ".join(bad)
        + ". Сначала поправь даты студентов."
    )


@staff_required
def practice_form(request, practice_id=None):
    """Создание и правка практики группы; удаление."""
    practice = (
        get_object_or_404(Practice.objects.select_related("group"), pk=practice_id)
        if practice_id else None
    )
    teachers = list(Teacher.objects.order_by("teacher_name"))
    errors = []
    warnings = []
    post = request.POST if request.method == "POST" else None

    if post is not None and post.get("action") == "delete" and practice:
        name = practice.name
        practice.delete()
        messages.success(request, f"Практика «{name}» удалена.")

        return redirect("practice_home")

    if post is not None:
        group = practice.group if practice else Group.objects.filter(
            pk=_int_param(post.get("group"))
        ).first()
        name = clean_text(post.get("name"))
        start = parse_date(post.get("start_date"), None)
        end = parse_date(post.get("end_date"), None)
        supervisor_id = _int_param(post.get("supervisor"))
        supervisor = next((t for t in teachers if t.pk == supervisor_id), None)
        note = clean_text(post.get("note"))

        if group is None:
            errors.append("Группа: выбери группу.")
        else:
            errors, warnings = check_practice(
                group, name, start, end, exclude=practice.pk if practice else None
            )

        if post.get("supervisor") and supervisor is None:
            errors.append("Руководитель: неизвестный преподаватель.")

        if len(note) > PRACTICE_NOTE_MAX:
            errors.append(f"Примечание: не длиннее {PRACTICE_NOTE_MAX} знаков.")

        if practice and start and end and not errors:
            clash = _personal_dates_error(practice, start, end)

            if clash:
                errors.append(clash)

        if not errors:
            if practice is None:
                practice = Practice(group=group)

            practice.name = name
            practice.start_date = start
            practice.end_date = end
            practice.supervisor = supervisor
            practice.note = note
            practice.save()
            messages.success(request, "Практика сохранена.")

            for text in warnings:
                messages.warning(request, text)

            return redirect("practice_detail", practice_id=practice.pk)

    return render(request, "practice_form.html", {
        "practice": practice,
        "form": _form_values(post, practice),
        "errors": errors,
        "warnings": warnings,
        "groups": Group.objects.order_by("group_name"),
        "teachers": teachers,
        "name_max": PRACTICE_NAME_MAX,
        "note_max": PRACTICE_NOTE_MAX,
    })


@login_required
def practice_detail(request, practice_id):
    """Практика: сведения и таблица студентов (редактирует администратор)."""
    practice = get_object_or_404(
        visible_practices(request.user), pk=practice_id
    )
    is_admin = user_role(request.user) == ROLE_ADMIN
    today = timezone.localdate()
    url = reverse("practice_detail", kwargs={"practice_id": practice.pk})

    if request.method == "POST":
        if not is_admin:
            raise PermissionDenied

        changed, errors, notices = save_assignments(practice, request.POST)

        if errors:
            for text in errors:
                messages.error(request, text)
        elif changed:
            notify_assignments(practice, notices)
            messages.success(request, f"Сохранено: {changed}.")
        else:
            messages.info(request, "Изменений нет.")

        return redirect(url)

    rows = visible_rows(request.user, assignment_rows(practice))
    state = state_of(practice, today)
    missing = uncovered_days(practice.group, practice.start_date, practice.end_date)

    return render(request, "practice_detail.html", {
        "practice": practice,
        "rows": rows,
        "is_admin": is_admin,
        "state": state,
        "state_label": STATE_LABELS[state],
        "teachers": Teacher.objects.order_by("teacher_name") if is_admin else [],
        "companies": PracticeCompany.objects.all() if is_admin else [],
        "can_export": user_role(request.user) != ROLE_STUDENT,
        "without_company": sum(1 for row in rows if not row["filled"]),
        "uncovered": len(missing) if is_admin else 0,
        "first_uncovered": missing[0] if missing and is_admin else None,
    })


@login_required
def practice_sheet_xlsx(request, practice_id):
    """Ведомость практики в Excel: админу все студенты, преподавателю свои."""
    if user_role(request.user) == ROLE_STUDENT:
        raise PermissionDenied

    practice = get_object_or_404(
        visible_practices(request.user).select_related("group", "supervisor"),
        pk=practice_id,
    )
    rows = visible_rows(request.user, assignment_rows(practice))
    response = HttpResponse(
        build_practice_xlsx(practice, rows), content_type=XLSX_TYPE
    )
    response["Content-Disposition"] = (
        f'attachment; filename="raspisite_practice_{practice.pk}.xlsx"'
    )

    return response
