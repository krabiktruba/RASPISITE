"""Выбор языка и перевод готовой страницы на казахский (раунд 82).

Язык хранится в cookie raspi_lang («ru» или «kk»); без неё сайт русский и эта
прослойка ничего не делает. Для казахского включается и перевод встроенных
сообщений Django (ошибки форм), а готовые HTML- и JSON-ответы проходят через
каталог schedule/i18n (см. i18n_kk).
"""

from django.conf import settings
from django.http import HttpResponseNotAllowed, HttpResponseRedirect
from django.utils import translation
from django.utils.cache import patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme

from . import i18n_kk

COOKIE = "raspi_lang"
LANGUAGES = ("ru", "kk")
MAX_AGE = 365 * 24 * 3600
MAX_BODY = 6 * 1024 * 1024


def language_of(request):
    return "kk" if request.COOKIES.get(COOKIE) == "kk" else "ru"


class LanguageMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.lang = language_of(request)

        if request.lang != "kk":
            response = self.get_response(request)
            self._vary(response)

            return response

        translation.activate("kk")

        try:
            response = self.get_response(request)
        finally:
            translation.deactivate()

        self._vary(response)

        return self._translate(response)

    @staticmethod
    def _vary(response):
        kind = response.get("Content-Type", "")

        if kind.startswith(("text/html", "application/json")):
            patch_vary_headers(response, ("Cookie",))

    @staticmethod
    def _translate(response):
        if getattr(response, "streaming", False) or response.has_header(
            "Content-Encoding"
        ):
            return response

        kind = response.get("Content-Type", "")
        is_html = kind.startswith("text/html")
        is_json = kind.startswith("application/json")

        if not (is_html or is_json) or len(response.content) > MAX_BODY:
            return response

        try:
            source = response.content.decode(response.charset or "utf-8")
        except UnicodeDecodeError:
            return response

        catalog = i18n_kk.get_catalog()

        if is_html:
            result = i18n_kk.translate_html(catalog, source)
            result = _with_script_phrases(catalog, result)
            response["Content-Language"] = "kk"
        else:
            result = i18n_kk.translate_json_text(catalog, source)

        if result != source:
            response.content = result.encode(response.charset or "utf-8")

            if response.has_header("Content-Length"):
                response["Content-Length"] = str(len(response.content))

        return response


def _with_script_phrases(catalog, page):
    """Словарь фраз для скриптов кладётся в <head> целой страницы."""
    script = i18n_kk.js_script(catalog)

    if not script or "</head>" not in page:
        return page

    return page.replace("</head>", script + "</head>", 1)


def set_language(request):
    """POST: выбрать язык (lang=ru|kk) и вернуться на страницу (next)."""
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])

    lang = request.POST.get("lang", "")
    target = request.POST.get("next", "")

    if not url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        target = "/"

    response = HttpResponseRedirect(target)

    if lang in LANGUAGES:
        response.set_cookie(
            COOKIE, lang, max_age=MAX_AGE, samesite="Lax",
            secure=settings.SESSION_COOKIE_SECURE, httponly=True,
        )

    return response
