"""Страница «Уведомления» (раунд 50): читать, отмечать, удалять."""

from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from ..models import NOTE_KIND_CHOICES, Notification
from .common import _int_param, _page_numbers

NOTES_PER_PAGE = 30


def _own(request):
    return Notification.objects.filter(user=request.user)


def _safe_next(request):
    """Куда вернуться после действия: только своя страница уведомлений."""
    target = request.POST.get("next", "")
    base = reverse("notifications")

    if target.startswith(base) and not target.startswith("//"):
        return target

    return base


def _safe_url(request, url):
    """Адрес уведомления, если он ведёт внутрь сайта."""
    if (
        url.startswith("/")
        and not url.startswith("//")
        and url_has_allowed_host_and_scheme(
            url, allowed_hosts={request.get_host()}
        )
    ):
        return url

    return None


def _handle_post(request):
    action = request.POST.get("action", "")
    mine = _own(request)
    now = timezone.now()
    note_id = _int_param(request.POST.get("id"))
    note = mine.filter(pk=note_id).first() if note_id else None

    if action == "read" and note:
        mine.filter(pk=note.pk, read_at__isnull=True).update(read_at=now)
    elif action == "unread" and note:
        mine.filter(pk=note.pk).update(read_at=None)
    elif action == "delete" and note:
        note.delete()
    elif action == "open" and note:
        mine.filter(pk=note.pk, read_at__isnull=True).update(read_at=now)
        target = _safe_url(request, note.url)

        if target:
            return redirect(target)
    elif action == "read_all":
        count = mine.filter(read_at__isnull=True).update(read_at=now)
        messages.success(
            request,
            f"Отмечено прочитанными: {count}." if count
            else "Непрочитанных уведомлений нет.",
        )
    elif action == "delete_read":
        count, _detail = mine.filter(read_at__isnull=False).delete()
        messages.success(
            request,
            f"Удалено прочитанных: {count}." if count
            else "Прочитанных уведомлений нет.",
        )

    return redirect(_safe_next(request))


def _parse_filters(get):
    kinds = {value for value, _label in NOTE_KIND_CHOICES}
    kind = get.get("kind", "")

    return {
        "kind": kind if kind in kinds else "",
        "unread": get.get("unread") == "1",
    }


@login_required
def notifications(request):
    if request.method == "POST":
        return _handle_post(request)

    filters = _parse_filters(request.GET)
    rows = _own(request)
    unread_total = rows.filter(read_at__isnull=True).count()

    if filters["kind"]:
        rows = rows.filter(kind=filters["kind"])

    if filters["unread"]:
        rows = rows.filter(read_at__isnull=True)

    paginator = Paginator(
        rows.order_by("-created_at", "-pk"), NOTES_PER_PAGE
    )
    page_obj = paginator.get_page(request.GET.get("page"))
    params = {}

    if filters["kind"]:
        params["kind"] = filters["kind"]

    if filters["unread"]:
        params["unread"] = "1"

    return render(request, "notifications.html", {
        "rows": page_obj.object_list,
        "page_obj": page_obj,
        "page_numbers": _page_numbers(paginator, page_obj),
        "filters": filters,
        "filter_query": urlencode(params),
        "has_filters": bool(params),
        "found_count": paginator.count,
        "unread_total": unread_total,
        "kind_choices": NOTE_KIND_CHOICES,
        "next_url": request.get_full_path(),
    })
