"""Страница события: допуск, список пересдачи и оценки (раунд 73)."""

from datetime import date, timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from schedule import pdf_io
from schedule.access import own_teacher_id, user_role
from schedule.exams import plate
from schedule.models import EXAM_CONSULT, ROLE_ADMIN, ExamEvent, Group
from schedule.xlsx_io import CONTENT_TYPE as XLSX_TYPE

from .exam_export import (
    MAX_RANGE_DAYS,
    build_consultations_pdf,
    build_consultations_xlsx,
    build_schedule_pdf,
    build_schedule_xlsx,
    build_sheet_pdf,
    build_sheet_xlsx,
    events_for,
)
from .exam_results import (
    MODE_CREDIT,
    MODE_NONE,
    add_to_retake,
    event_rows,
    is_retake,
    needs_admission,
    remove_from_retake,
    result_mode,
    retake_candidates,
    rule_text,
    save_admission,
    save_results,
)
from .models import AdmissionRule


def can_open(user, event):
    """Администратор, экзаменатор события и преподаватель предмета."""
    if user_role(user) == ROLE_ADMIN:
        return True

    teacher_id = own_teacher_id(user)

    return bool(teacher_id) and teacher_id in (
        event.examiner_id, event.pair.teacher_id
    )


def _report(request, saved, errors, done):
    for text in errors:
        messages.error(request, text)

    if saved and not errors:
        messages.success(request, done)
    elif not saved and not errors:
        messages.info(request, "Изменений нет.")


@login_required
def exam_event(request, event_id):
    """Ведомость события: допуск студентов, результат и список пересдачи."""
    event = get_object_or_404(
        ExamEvent.objects.select_related(
            "group", "pair", "pair__teacher", "examiner"
        ),
        pk=event_id,
    )

    if not can_open(request.user, event):
        raise PermissionDenied

    is_admin = user_role(request.user) == ROLE_ADMIN
    today = timezone.localdate()
    mode = result_mode(event)
    url = reverse("exam_event", kwargs={"event_id": event.pk})

    if request.method == "POST":
        post = request.POST
        action = post.get("action", "")

        if mode == MODE_NONE:
            messages.error(request, "У консультации нет допуска и оценок.")
        elif "remove_student" in post:
            if not is_admin:
                raise PermissionDenied

            student_id = post.get("remove_student", "")
            ok, error = (
                remove_from_retake(event, int(student_id))
                if student_id.isdigit() else (False, "Неизвестный студент.")
            )

            if ok:
                messages.success(request, "Студент убран из списка пересдачи.")
            else:
                messages.error(request, error)
        elif action == "admission":
            if not is_admin:
                raise PermissionDenied

            saved, errors = save_admission(event, post)
            _report(request, saved, errors, "Допуск сохранён.")
        elif action == "retake_add":
            if not is_admin:
                raise PermissionDenied

            saved, errors = add_to_retake(event, post.getlist("student"))
            _report(request, saved, errors, "Студенты добавлены в пересдачу.")
        else:
            saved, errors = save_results(event, request.user, post, today)
            _report(request, saved, errors, "Оценки сохранены.")

        return redirect(url)

    rule = AdmissionRule.current()
    rows = event_rows(event, rule)
    retake = is_retake(event)

    return render(request, "diary/exam_event.html", {
        "event": event,
        "plate_list": [plate(event)],
        "rows": rows,
        "rule": rule,
        "rule_text": rule_text(rule) if needs_admission(event) else "",
        "needs_admission": needs_admission(event),
        "is_retake": retake,
        "candidates": retake_candidates(event, rule) if retake and is_admin else [],
        "mode": mode,
        "is_credit": mode == MODE_CREDIT,
        "no_marks": mode == MODE_NONE,
        "is_admin": is_admin,
        "future": event.date > today,
        "back_url": reverse("group_exams", kwargs={"group_id": event.group_id})
        if is_admin else reverse("diary_home"),
        "hint": (
            "З, НЗ или Н" if mode == MODE_CREDIT else "0–100 или Н"
        ),
    })


# ---------------------------------------------------------------------------
# Список событий и печатные формы (раунд 74)
# ---------------------------------------------------------------------------

DEFAULT_SPAN_DAYS = 60
SHOW_CHOICES = (
    ("all", "Все события"),
    ("exams", "Без консультаций"),
    ("consult", "Только консультации"),
)


def _day(raw):
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


def _period(params, today):
    """Период из адресной строки; при ошибке — от сегодня на 60 дней."""
    first = _day(params.get("from"))
    last = _day(params.get("to"))

    if first is None or last is None or last < first:
        return today, today + timedelta(days=DEFAULT_SPAN_DAYS)

    if (last - first).days > MAX_RANGE_DAYS:
        last = first + timedelta(days=MAX_RANGE_DAYS)

    return first, last


def _group_param(params):
    raw = (params.get("group") or "").strip()

    return int(raw) if raw.isascii() and raw.isdigit() else None


def _consultation_mode(show):
    return {"consult": True, "exams": False}.get(show)


@login_required
def exam_overview(request):
    """События сессии: таблица за период и выгрузки в Excel."""
    today = timezone.localdate()
    user = request.user
    first, last = _period(request.GET, today)
    group_id = _group_param(request.GET)
    show = request.GET.get("show", "all")

    if show not in dict(SHOW_CHOICES):
        show = "all"

    rows = events_for(user, first, last)
    groups = sorted(
        {(row["group_id"], row["group"]) for row in rows},
        key=lambda item: item[1].casefold(),
    )

    if user_role(user) == ROLE_ADMIN:
        groups = [
            (group.pk, group.group_name)
            for group in Group.objects.order_by("group_name")
        ]

    if group_id:
        rows = [row for row in rows if row["group_id"] == group_id]

    mode = _consultation_mode(show)

    if mode is True:
        rows = [row for row in rows if row["kind"] == EXAM_CONSULT]
    elif mode is False:
        rows = [row for row in rows if row["kind"] != EXAM_CONSULT]

    is_admin = user_role(user) == ROLE_ADMIN
    teacher_id = own_teacher_id(user)

    for row in rows:
        row["sheet_url"] = (
            reverse("exam_event", kwargs={"event_id": row["id"]})
            if row["kind"] != EXAM_CONSULT and (
                is_admin
                or (teacher_id and teacher_id in (
                    row["examiner_id"], row["teacher_id"]
                ))
            ) else ""
        )

    query = {"from": first.isoformat(), "to": last.isoformat()}

    if group_id:
        query["group"] = group_id

    return render(request, "diary/exam_overview.html", {
        "rows": rows,
        "groups": groups,
        "group_id": group_id,
        "show": show,
        "show_choices": SHOW_CHOICES,
        "first": first.isoformat(),
        "last": last.isoformat(),
        "schedule_url": reverse("exam_export") + "?" + urlencode(
            {**query, "form": "schedule"}
        ),
        "consult_url": reverse("exam_export") + "?" + urlencode(
            {**query, "form": "consult"}
        ),
        "schedule_pdf_url": reverse("exam_export") + "?" + urlencode(
            {**query, "form": "schedule", "format": "pdf"}
        ),
        "consult_pdf_url": reverse("exam_export") + "?" + urlencode(
            {**query, "form": "consult", "format": "pdf"}
        ),
        "can_choose_group": is_admin or len(groups) > 1,
    })


def _no_pdf(request):
    """На сервере нет reportlab: говорим, что поставить, и возвращаем назад."""
    messages.error(request, pdf_io.NEED_REPORTLAB)

    return redirect(request.META.get("HTTP_REFERER") or "exam_overview")


@login_required
def exam_export(request):
    """Расписание сессии или график консультаций за период: .xlsx или PDF."""
    today = timezone.localdate()
    first, last = _period(request.GET, today)
    group_id = _group_param(request.GET)
    form = request.GET.get("form", "schedule")
    consult = form == "consult"
    as_pdf = request.GET.get("format") == "pdf"

    if as_pdf and not pdf_io.available():
        return _no_pdf(request)

    rows = events_for(
        request.user, first, last, group_id,
        consultations=True if consult else None,
    )
    group = Group.objects.filter(pk=group_id).first() if group_id else None
    name = group.group_name if group else ""

    if consult:
        build = build_consultations_pdf if as_pdf else build_consultations_xlsx
        filename = "consultations"
    else:
        build = build_schedule_pdf if as_pdf else build_schedule_xlsx
        filename = "session_schedule"

    extension = "pdf" if as_pdf else "xlsx"
    response = HttpResponse(
        build(rows, first, last, name),
        content_type=pdf_io.CONTENT_TYPE if as_pdf else XLSX_TYPE,
    )
    response["Content-Disposition"] = (
        f'attachment; filename="raspisite_{filename}_{first.isoformat()}'
        f'.{extension}"'
    )

    return response


@login_required
def exam_sheet_xlsx(request, event_id):
    """Ведомость события в .xlsx (права как у страницы события)."""
    event = get_object_or_404(
        ExamEvent.objects.select_related(
            "group", "pair", "pair__teacher", "examiner"
        ),
        pk=event_id,
    )

    if not can_open(request.user, event):
        raise PermissionDenied

    if result_mode(event) == MODE_NONE:
        raise Http404

    response = HttpResponse(
        build_sheet_xlsx(event, event_rows(event)), content_type=XLSX_TYPE
    )
    response["Content-Disposition"] = (
        f'attachment; filename="raspisite_sheet_{event.date.isoformat()}'
        f'_{event.pk}.xlsx"'
    )

    return response


@login_required
def exam_sheet_pdf(request, event_id):
    """Ведомость события в PDF (права как у страницы события)."""
    event = get_object_or_404(
        ExamEvent.objects.select_related(
            "group", "pair", "pair__teacher", "examiner"
        ),
        pk=event_id,
    )

    if not can_open(request.user, event):
        raise PermissionDenied

    if result_mode(event) == MODE_NONE:
        raise Http404

    if not pdf_io.available():
        return _no_pdf(request)

    response = HttpResponse(
        build_sheet_pdf(event, event_rows(event)),
        content_type=pdf_io.CONTENT_TYPE,
    )
    response["Content-Disposition"] = (
        f'attachment; filename="raspisite_sheet_{event.date.isoformat()}'
        f'_{event.pk}.pdf"'
    )

    return response
