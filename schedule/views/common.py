"""Общее для страниц расписания: доступ, служебные страницы, разбор параметров."""

from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme

from ..models import (
    GroupTag,
    TeacherTag,
)
from ..tags import build_tag_css


def staff_required(view):
    """Страница только для вошедших пользователей с правами персонала."""

    @login_required
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_staff:
            raise PermissionDenied

        return view(request, *args, **kwargs)

    return wrapper


def tag_styles(request):
    """Правила цветов для меток тегов: по классу на каждый цвет в базе."""
    colors = list(
        GroupTag.objects.values_list("tag_color", flat=True).distinct()
    ) + list(
        TeacherTag.objects.values_list("tag_color", flat=True).distinct()
    )

    response = HttpResponse(
        build_tag_css(colors),
        content_type="text/css; charset=utf-8",
    )
    # Цвет можно сменить в Кузне, поэтому браузер каждый раз сверяется
    response["Cache-Control"] = "no-cache"

    return response


@login_required
def main_page(request):
    return render(request, "mainpage.html")


def csrf_failed(request, reason=""):
    """Страница вместо ошибки 403, если форма устарела.

    Токен формы перестаёт подходить после кнопки «Назад», после входа в
    другой вкладке или если страница долго стояла открытой. Данные при этом
    не меняются: человеку достаточно вернуться на страницу и повторить.
    """
    back_url = request.META.get("HTTP_REFERER", "")

    # Возвращаем только на страницы этого же сайта.
    if not back_url or not url_has_allowed_host_and_scheme(
        back_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        back_url = reverse("home")

    return render(
        request,
        "csrf_failed.html",
        {"back_url": back_url},
        status=403,
    )


def _int_param(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _page_numbers(paginator, page_obj):
    """Номера страниц для панели пагинации; None обозначает многоточие."""
    return [
        number if isinstance(number, int) else None
        for number in paginator.get_elided_page_range(
            page_obj.number,
            on_each_side=1,
            on_ends=1,
        )
    ]
