"""Оформление сайта: авто (как в системе), светлое или тёмное (раунд 83).

Выбор хранится в cookie raspi_theme (не в профиле): так он работает и до
входа, и на телефоне, и без скриптов. Страница получает его в атрибуте
<html data-theme="…">, а цвета берутся из static/theme.css.
"""

from django.conf import settings
from django.http import HttpResponseNotAllowed, HttpResponseRedirect
from django.utils.http import url_has_allowed_host_and_scheme

COOKIE = "raspi_theme"
THEME_AUTO = "auto"
THEME_LIGHT = "light"
THEME_DARK = "dark"
THEMES = (THEME_AUTO, THEME_LIGHT, THEME_DARK)
MAX_AGE = 365 * 24 * 3600


def read_theme(request):
    """Выбранная тема; для пустого и неизвестного значения — «авто»."""
    value = request.COOKIES.get(COOKIE, "")

    return value if value in THEMES else THEME_AUTO


def set_theme(request):
    """POST: выбрать тему (theme=auto|light|dark) и вернуться на страницу (next)."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    theme = request.POST.get("theme", "")
    target = request.POST.get("next", "")

    if not url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        target = "/"

    response = HttpResponseRedirect(target)

    if theme in THEMES:
        # Скрипт тоже пишет эту cookie, поэтому без httponly
        response.set_cookie(
            COOKIE, theme, max_age=MAX_AGE, samesite="Lax",
            secure=settings.SESSION_COOKIE_SECURE,
        )

    return response
