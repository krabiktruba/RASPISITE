"""Практика студента: дневник по дням, отчёт, оценка (раунд 76)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.views.decorators.http import require_POST

from ..models import (
    PRACTICE_ENTRY_BODY_MAX,
    PRACTICE_ENTRY_TITLE_MAX,
    PRACTICE_GRADE_NOTE_MAX,
    PRACTICE_IMAGE_MAX_BYTES,
    PRACTICE_REPORT_MAX,
    PracticeAssignment,
    PracticeImage,
)
from ..practice_work import (
    REPORT_LABELS,
    STATE_NONE,
    can_grade,
    can_view,
    can_write,
    diary_docx,
    diary_rows,
    docx_filename,
    get_report,
    grade_report,
    has_diary,
    report_docx,
    report_lines,
    report_state,
    save_entry,
    save_report,
    store_image,
    student_name,
    submit_report,
    suggest_date,
    work_url,
)

DOCX_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


def _load(request, assignment_id):
    """Практика студента, если человек вправе её видеть, иначе 404."""
    assignment = get_object_or_404(
        PracticeAssignment.objects.select_related(
            "practice", "practice__group", "practice__supervisor",
            "student", "student__profile", "supervisor",
        ),
        pk=assignment_id,
    )

    if not can_view(request.user, assignment):
        raise Http404

    return assignment


def _saved(url):
    """Адрес после успешного сохранения: по нему страница чистит черновик."""
    return f"{url}?saved=1"


def _entry_form(request, assignment, editing):
    """Значения формы записи дневника."""
    if request.method == "POST":
        return {
            "title": request.POST.get("title", ""),
            "date": request.POST.get("date", ""),
            "body": request.POST.get("body", ""),
            "id": editing.pk if editing else "",
        }

    if editing is not None:
        return {
            "title": editing.title,
            "date": editing.entry_date.isoformat(),
            "body": editing.body,
            "id": editing.pk,
        }

    return {
        "title": "", "date": suggest_date(assignment).isoformat(),
        "body": "", "id": "",
    }


def _common(assignment, user):
    report = get_report(assignment)
    state = report_state(report)

    return {
        "assignment": assignment,
        "practice": assignment.practice,
        "student_name": student_name(assignment),
        "supervisor": assignment.effective_supervisor,
        "report": report,
        "report_state": state,
        "report_label": REPORT_LABELS[state],
        "can_write": can_write(user, assignment),
        "can_grade": can_grade(user, assignment),
        "start": assignment.effective_start,
        "end": assignment.effective_end,
        "work_url": work_url(assignment),
        "report_url": reverse(
            "practice_report", kwargs={"assignment_id": assignment.pk}
        ),
    }


@login_required
def practice_work(request, assignment_id):
    """Дневник практики студента: список записей и форма записи."""
    assignment = _load(request, assignment_id)
    writer = can_write(request.user, assignment)
    url = work_url(assignment)
    editing = None
    errors = []
    edit_id = request.POST.get("entry") or request.GET.get("edit")

    if edit_id and str(edit_id).isdigit():
        editing = assignment.diary_entries.filter(pk=int(edit_id)).first()

    if request.method == "POST":
        if not writer:
            raise PermissionDenied

        action = request.POST.get("action")

        if action == "delete_entry":
            entry = assignment.diary_entries.filter(pk=edit_id).first() \
                if edit_id and str(edit_id).isdigit() else None

            if entry is not None:
                entry.delete()
                messages.success(request, "Запись удалена.")

            return redirect(url)

        entry, errors = save_entry(
            assignment, request.user, request.POST, entry=editing
        )

        if not errors:
            messages.success(request, "Запись сохранена.")

            return redirect(_saved(url))

    context = _common(assignment, request.user)
    context.update({
        "rows": diary_rows(assignment),
        "form": _entry_form(request, assignment, editing),
        "editing": editing,
        "errors": errors,
        "title_max": PRACTICE_ENTRY_TITLE_MAX,
        "body_max": PRACTICE_ENTRY_BODY_MAX,
        "note_max": PRACTICE_GRADE_NOTE_MAX,
        "lines": report_lines(assignment),
        "draft_key": f"practice-diary:{assignment.pk}:{editing.pk if editing else 'new'}",
        "saved": request.GET.get("saved") == "1",
    })

    return render(request, "practice_work.html", context)


@login_required
def practice_report(request, assignment_id):
    """Отчёт: редактор для автора, чтение для остальных."""
    assignment = _load(request, assignment_id)
    writer = can_write(request.user, assignment)
    url = reverse("practice_report", kwargs={"assignment_id": assignment.pk})

    if request.method == "POST":
        if not writer:
            raise PermissionDenied

        report, errors = save_report(assignment, request.POST.get("body", ""))

        if errors:
            for text in errors:
                messages.error(request, text)

            return redirect(url)

        if request.POST.get("action") == "submit":
            error, _sent = submit_report(assignment, report)

            if error:
                messages.error(request, error)

                return redirect(url)

            messages.success(request, "Отчёт сдан руководителю.")
        else:
            messages.success(request, "Отчёт сохранён.")

        return redirect(_saved(url))

    context = _common(assignment, request.user)
    context.update({
        "body": context["report"].body if context["report"] else "",
        "edited": context["report"].edited_at if context["report"] else None,
        "upload_url": reverse(
            "practice_image_upload", kwargs={"assignment_id": assignment.pk}
        ),
        "docx_url": reverse(
            "practice_report_docx", kwargs={"assignment_id": assignment.pk}
        ),
        "draft_key": f"practice-report:{assignment.pk}",
        "image_limit_mb": PRACTICE_IMAGE_MAX_BYTES // (1024 * 1024),
        "report_max": PRACTICE_REPORT_MAX,
        "lines": report_lines(assignment),
        "saved": request.GET.get("saved") == "1",
    })

    return render(request, "practice_report.html", context)


@login_required
def practice_report_docx(request, assignment_id):
    """Отчёт файлом Word."""
    assignment = _load(request, assignment_id)
    report = get_report(assignment)

    if report_state(report) == STATE_NONE and not has_diary(assignment):
        messages.info(request, "Отчёт и дневник пока пусты, скачивать нечего.")

        return redirect(work_url(assignment))

    response = HttpResponse(
        report_docx(assignment, report), content_type=DOCX_TYPE
    )
    response["Content-Disposition"] = content_disposition_header(
        True, docx_filename(assignment)
    )

    return response


@login_required
def practice_diary_docx(request, assignment_id):
    """Только дневник файлом Word."""
    assignment = _load(request, assignment_id)

    if not has_diary(assignment):
        messages.info(request, "В дневнике пока нет записей.")

        return redirect(work_url(assignment))

    response = HttpResponse(diary_docx(assignment), content_type=DOCX_TYPE)
    response["Content-Disposition"] = content_disposition_header(
        True, docx_filename(assignment, "Дневник")
    )

    return response


@login_required
@require_POST
def practice_image_upload(request, assignment_id):
    """Загрузка картинки в отчёт (из редактора). Ответ — JSON с адресом."""
    assignment = _load(request, assignment_id)

    if not can_write(request.user, assignment):
        raise PermissionDenied

    upload = request.FILES.get("file")

    if upload is None:
        return JsonResponse({"error": "Файл не получен."}, status=400)

    if upload.size > PRACTICE_IMAGE_MAX_BYTES:
        return JsonResponse(
            {"error": f"Картинка больше "
                      f"{PRACTICE_IMAGE_MAX_BYTES // (1024 * 1024)} МБ."},
            status=400,
        )

    image, error = store_image(assignment, upload.read())

    if image is None:
        return JsonResponse({"error": error}, status=400)

    return JsonResponse({
        "url": reverse("practice_image", kwargs={"image_id": image.pk}),
    })


@login_required
def practice_image(request, image_id):
    """Картинка отчёта: видна тем, кто видит практику студента."""
    image = get_object_or_404(
        PracticeImage.objects.select_related(
            "assignment", "assignment__practice",
            "assignment__practice__supervisor", "assignment__supervisor",
        ),
        pk=image_id,
    )

    if not can_view(request.user, image.assignment):
        raise Http404

    response = HttpResponse(
        bytes(image.content), content_type=image.content_type
    )
    response["Cache-Control"] = "private, max-age=86400"

    return response


@login_required
@require_POST
def practice_grade(request, assignment_id):
    """Оценка отчёта руководителем (или администратором)."""
    assignment = _load(request, assignment_id)

    if not can_grade(request.user, assignment):
        raise PermissionDenied

    _report, errors = grade_report(
        assignment, request.user, request.POST.get("score"),
        request.POST.get("comment"),
    )

    if errors:
        for text in errors:
            messages.error(request, text)
    else:
        messages.success(request, "Оценка сохранена.")

    return redirect(work_url(assignment))
