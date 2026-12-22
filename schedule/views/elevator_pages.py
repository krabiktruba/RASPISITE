"""Страницы «элеватора»: перевод групп на следующий курс (раунд 81).

Только администратор. Сначала виден список «было → станет», где каждую
группу можно оставить на курсе; применяется только то, что человек видел
(сверка отпечатка плана), и только с галочкой подтверждения.
"""

from itertools import groupby

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from .. import actionlog, elevator
from ..models import LOG_AREA_SYSTEM, LOG_OTHER, GroupTransition
from .common import staff_required

JOURNAL_ROWS = 20


def _choices(post):
    result = {}

    for key, value in post.items():
        if key.startswith("act_") and key[4:].isdigit():
            result[key[4:]] = value

    return result


def _log(text):
    actionlog.record(LOG_AREA_SYSTEM, LOG_OTHER, text, force=True)


def _journal():
    last = elevator.last_applied()

    return [
        {
            "transition": transition,
            "text": elevator.summary_text(transition),
            "can_undo": last is not None and last.pk == transition.pk,
        }
        for transition in GroupTransition.objects.all()[:JOURNAL_ROWS]
    ]


def _apply(request, plan):
    """Выполняет переход, если всё подтверждено. True — сделано."""
    if request.POST.get("seen") != plan["signature"]:
        messages.warning(
            request,
            "Список изменился с тех пор, как вы его смотрели. Проверьте его "
            "ниже и нажмите «Выполнить переход» ещё раз.",
        )
        return False

    if request.POST.get("confirm") != "1":
        messages.error(request, "Поставьте галочку подтверждения.")
        return False

    if elevator.recent_transition() and request.POST.get("again") != "1":
        messages.error(
            request,
            "Переход уже выполнялся недавно. Если это не ошибка, поставьте "
            "вторую галочку.",
        )
        return False

    try:
        transition = elevator.apply_plan(plan, request.user)
    except elevator.ElevatorError as exc:
        messages.error(request, f"Переход не выполнен: {exc}.")
        return False

    _log(
        f"Переход групп на следующий курс №{transition.pk}: "
        f"{elevator.summary_text(transition)}"
    )
    messages.success(
        request,
        f"Переход №{transition.pk} выполнен: "
        f"{elevator.summary_text(transition)}.",
    )

    return True


@staff_required
def elevator_home(request):
    """Список групп «было → станет», выполнение перехода и журнал."""
    choices = {}
    action = ""

    if request.method == "POST":
        choices = _choices(request.POST)
        action = request.POST.get("action", "")

    plan = elevator.build_plan(choices)

    if action == "apply" and _apply(request, plan):
        return redirect("elevator_home")

    blocks = [
        {"course": course, "entries": list(items)}
        for course, items in groupby(
            plan["entries"], key=lambda entry: entry["old_course"]
        )
    ]

    return render(request, "elevator_home.html", {
        "plan": plan,
        "blocks": blocks,
        "recent": elevator.recent_transition(),
        "journal": _journal(),
        "can_apply": bool(plan["movers"] or plan["graduates"])
        and not plan["problems"],
    })


@staff_required
def elevator_undo(request, transition_id):
    """Отмена последнего перехода: сначала видно, что вернётся."""
    transition = GroupTransition.objects.filter(pk=transition_id).first()

    if transition is None:
        raise Http404

    error = ""
    result = None

    try:
        result = elevator.undo(transition, request.user, dry_run=True)
    except elevator.ElevatorError as exc:
        error = str(exc)

    if request.method == "POST" and not error:
        if request.POST.get("confirm") != "1":
            messages.error(request, "Поставьте галочку подтверждения.")
        else:
            try:
                result = elevator.undo(transition, request.user)
            except elevator.ElevatorError as exc:
                messages.error(request, str(exc))
                return redirect("elevator_undo", transition_id=transition.pk)

            _log(
                f"Отмена перехода групп №{transition.pk}: возвращено групп "
                f"{len(result['restored'])}"
            )
            messages.success(request, f"Переход №{transition.pk} отменён.")
            return redirect("elevator_home")

    return render(request, "elevator_undo.html", {
        "transition": transition,
        "error": error,
        "result": result,
        "back": reverse("elevator_home"),
    })
