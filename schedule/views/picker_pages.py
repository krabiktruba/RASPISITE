"""Адрес плавающего поиска: JSON со списком совпадений (раунд 63)."""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from ..picker import SOURCES, search


@login_required
@require_GET
@never_cache
def pick(request):
    """?source=groups&q=ав — первые совпадения в списке этого поля.

    Права у каждого источника свои: списки людей (студенты, журнал действий)
    только персоналу, названия групп и преподавателей — любому вошедшему.
    """
    source = request.GET.get("source", "")

    if source not in SOURCES:
        raise Http404("Нет такого списка.")

    if SOURCES[source][1] and not request.user.is_staff:
        raise PermissionDenied

    return JsonResponse(
        search(source, request.user, request.GET.get("q", ""), request.GET)
    )
