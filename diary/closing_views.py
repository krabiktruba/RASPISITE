"""Страница «Законченные предметы» (раунд 68)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.utils import timezone

from schedule.access import user_role
from schedule.models import ROLE_ADMIN, ROLE_TEACHER

from .closing import close_subject, finished_subjects, reopen_subject

MISSING_SHOWN = 5


def _number(request, name):
    try:
        return int(request.POST.get(name, ""))
    except ValueError:
        return None


@login_required
def diary_finished(request):
    """Предметы, семестр которых кончился: закрыть или открыть заново.

    Администратор видит все, преподаватель — свои предметы. Закрывают и
    открывают через POST; открыть может только администратор.
    """
    role = user_role(request.user)

    if role not in (ROLE_ADMIN, ROLE_TEACHER):
        raise PermissionDenied

    today = timezone.localdate()

    if request.method == "POST":
        action = request.POST.get("action")

        if action == "close":
            done, text = close_subject(
                request.user, today, _number(request, "pair"),
                _number(request, "group"), _number(request, "semester"),
            )
        elif action == "reopen":
            done, text = reopen_subject(
                request.user, _number(request, "closure")
            )
        else:
            done, text = False, "Неизвестное действие."

        (messages.success if done else messages.error)(request, text)

        return redirect("diary_finished")

    blocks = finished_subjects(request.user, today)

    for block in blocks:
        for item in block["items"]:
            names = item["missing"]
            item["missing_shown"] = names[:MISSING_SHOWN]
            item["missing_more"] = max(0, len(names) - MISSING_SHOWN)

    return render(request, "diary/finished.html", {
        "blocks": blocks,
        "is_admin": role == ROLE_ADMIN,
    })
