"""Страница «Журнал действий» (раунд 49): кто, когда и что изменил."""

from datetime import date
from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render

from ..actionlog import KEEP_DAYS
from ..models import (
    LOG_ACTION_CHOICES,
    LOG_AREA_CHOICES,
    ActionLog,
    Group,
)
from .common import _int_param, _page_numbers, staff_required

LOG_PER_PAGE = 50
Q_MAX = 100


def _parse_date(value):
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError:
        return None


def _parse_log_filters(get, group_ids, actors):
    """Только допустимые значения фильтров; всё остальное — «не выбрано»."""
    areas = {value for value, _label in LOG_AREA_CHOICES}
    actions = {value for value, _label in LOG_ACTION_CHOICES}
    area = get.get("area", "")
    action = get.get("action", "")
    actor = get.get("user", "")
    group = _int_param(get.get("group"))
    first = _parse_date(get.get("from"))
    last = _parse_date(get.get("to"))

    if first and last and first > last:
        first, last = last, first

    return {
        "area": area if area in areas else "",
        "action": action if action in actions else "",
        "user": actor if actor in actors else "",
        "group": group if group in group_ids else None,
        "from": first,
        "to": last,
        "q": " ".join(get.get("q", "").split())[:Q_MAX],
    }


def _filter_log(queryset, filters):
    if filters["area"]:
        queryset = queryset.filter(area=filters["area"])

    if filters["action"]:
        queryset = queryset.filter(action=filters["action"])

    if filters["user"]:
        queryset = queryset.filter(actor_name=filters["user"])

    if filters["group"]:
        queryset = queryset.filter(group_id=filters["group"])

    if filters["from"]:
        queryset = queryset.filter(created_at__date__gte=filters["from"])

    if filters["to"]:
        queryset = queryset.filter(created_at__date__lte=filters["to"])

    if filters["q"]:
        queryset = queryset.filter(
            Q(summary__icontains=filters["q"])
            | Q(group_name__icontains=filters["q"])
            | Q(actor_name__icontains=filters["q"])
        )

    return queryset


def _filter_query(filters):
    """Фильтры для ссылок на другие страницы списка."""
    params = {}

    for key in ("area", "action", "user", "q"):
        if filters[key]:
            params[key] = filters[key]

    if filters["group"]:
        params["group"] = filters["group"]

    for key in ("from", "to"):
        if filters[key]:
            params[key] = filters[key].isoformat()

    return urlencode(params)


@staff_required
def action_log(request):
    groups = list(Group.objects.order_by("group_name", "pk"))
    actors = list(
        ActionLog.objects.exclude(actor_name="")
        .order_by("actor_name").values_list("actor_name", flat=True)
        .distinct()
    )
    filters = _parse_log_filters(
        request.GET, {group.pk for group in groups}, set(actors)
    )
    paginator = Paginator(
        _filter_log(
            ActionLog.objects.select_related("group"), filters
        ).order_by("-created_at", "-pk"),
        LOG_PER_PAGE,
    )
    page_obj = paginator.get_page(request.GET.get("page"))
    has_filters = any(
        value for value in filters.values() if value not in (None, "")
    )

    return render(request, "action_log.html", {
        "rows": page_obj.object_list,
        "page_obj": page_obj,
        "page_numbers": _page_numbers(paginator, page_obj),
        "filters": filters,
        "filter_query": _filter_query(filters),
        "has_filters": has_filters,
        "found_count": paginator.count,
        "area_choices": LOG_AREA_CHOICES,
        "action_choices": LOG_ACTION_CHOICES,
        "actors": actors,
        "groups": groups,
        "keep_days": KEEP_DAYS,
    })
