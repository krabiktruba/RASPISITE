"""Страница «Журнал» (оценки и статистика за период), экспорт и переход со старого «Общего журнала»."""

from datetime import timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    JsonResponse,
)
from django.shortcuts import redirect, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from schedule import pdf_io
from schedule.dates import week_start
from schedule.xlsx_io import CONTENT_TYPE as XLSX_TYPE

from .journal import (
    CHUNK_FORBIDDEN,
    CHUNK_NOT_FOLDED,
    COURSES,
    SEMESTERS,
    Filters,
    allowed_groups,
    build_journal,
    decode_remembered,
    default_groups,
    encode_remembered,
    journal_chunk,
    journal_role,
)
from .journal_export import (
    build_journal_csv,
    build_journal_pdf,
    build_journal_xlsx,
)
from .views import MARK_COLUMN_WIDTH, STUDENT_COLUMN_WIDTH

# Cookie с прошлым выбором фильтров журнала (один раз в полгода — и хватит)
REMEMBER_COOKIE = "raspisite_journal"
REMEMBER_DAYS = 180

# Узкие столбцы журнала, px (те же числа в style.css)
GROUP_COLUMN_WIDTH = 72
STAT_COLUMN_WIDTH = 64


def _url(name, filters, **override):
    return reverse(name) + "?" + urlencode(filters.params(**override))


def _page(request):
    """Общая часть страницы: доступ, фильтры, данные, адреса."""
    role = journal_role(request.user)

    if role is None:
        raise PermissionDenied

    name = "diary_journal"
    today = timezone.localdate()
    remembered = decode_remembered(
        request.user, request.COOKIES.get(REMEMBER_COOKIE)
    )

    filters = Filters(request.GET, today, remembered)
    defaulted = False

    # Ничего не выбрано и выбора не помнят: преподавателю — его группы
    if not filters.submitted and not filters.restored and not filters.groups:
        filters.groups = default_groups(
            request.user, role, allowed_groups(request.user, role)
        )
        defaulted = bool(filters.groups)

    data = build_journal(request.user, role, filters, today, collapse=True)

    data.update({
        "filters": filters,
        "courses": COURSES,
        "semesters": SEMESTERS,
        "form_action": reverse(name),
        "week_date": filters.monday.isoformat(),
        "prev_url": _url(name, filters, week=True,
                         date=filters.monday - timedelta(days=7)),
        "next_url": _url(name, filters, week=True,
                         date=filters.monday + timedelta(days=7)),
        "today_url": _url(name, filters, week=True, date=week_start(today)),
        "is_current_week": filters.monday == week_start(today),
        "reset_url": reverse(name) + "?reset=1",
        "has_filters": filters.submitted or filters.restored,
        "export_url": (
            reverse("diary_journal_export") + "?" + urlencode(filters.params())
            if data["chosen"] else ""
        ),
        "defaulted": defaulted,
        "link_date": filters.monday.isoformat() if data.get("week_mode") else "",
    })
    subject_urls = {}

    for column in data["columns"]:
        name = column["subject"]

        if name not in subject_urls:
            subject_urls[name] = reverse(
                "diary_journal"
            ) + "?" + urlencode(filters.params(subjects=[name]))

        column["subject_url"] = subject_urls[name]

    data["export_xlsx_url"] = (
        data["export_url"] + "&format=xlsx" if data["export_url"] else ""
    )
    data["export_pdf_url"] = (
        data["export_url"] + "&format=pdf" if data["export_url"] else ""
    )

    if data["collapsed"]:
        # Адрес и настройки для подгрузки порций строк (journal_rows.js)
        data["rows_url"] = reverse("diary_journal_rows")
        data["rows_query"] = urlencode(filters.params())

    return data


@login_required
def diary_journal(request):
    """Журнал выбранных групп: студенты и оценки по занятиям.

    Администратор и преподаватель; студенту — только его дневник.
    ?reset=1 забывает прошлый выбор фильтров.
    """
    if "reset" in request.GET:
        response = redirect("diary_journal")
        response.delete_cookie(REMEMBER_COOKIE)

        return response

    data = _page(request)

    if data["averages_mode"]:
        columns = len(data["avg"]["subjects"])
        data["table_width"] = (
            STUDENT_COLUMN_WIDTH + GROUP_COLUMN_WIDTH + STAT_COLUMN_WIDTH
            + MARK_COLUMN_WIDTH * columns
        )
    else:
        data["table_width"] = (
            STUDENT_COLUMN_WIDTH + GROUP_COLUMN_WIDTH + 2 * STAT_COLUMN_WIDTH
            + MARK_COLUMN_WIDTH * len(data["columns"])
        )

    response = render(request, "diary/journal.html", data)

    # Выбор запоминается, когда его отправили формой
    if data["filters"].submitted:
        response.set_cookie(
            REMEMBER_COOKIE,
            encode_remembered(request.user, data["filters"]),
            max_age=REMEMBER_DAYS * 24 * 3600,
            samesite="Lax",
        )

    return response


@login_required
@never_cache
def diary_journal_rows(request):
    """Порция строк одной свёрнутой группы журнала (JSON для «Развернуть»).

    Параметры: те же, что у журнала, плюс open — номер группы и offset —
    сколько студентов уже показано. Права те же, что у страницы: чужую
    группу или чужие занятия не получить, подставив номер в адрес.
    """
    role = journal_role(request.user)

    if role is None:
        raise PermissionDenied

    try:
        group_id = int(request.GET.get("open", ""))
        offset = int(request.GET.get("offset", "0") or 0)
    except ValueError:
        return HttpResponseBadRequest("Неверные параметры.")

    today = timezone.localdate()
    filters = Filters(request.GET, today)
    result = journal_chunk(
        request.user, role, filters, today, group_id, offset
    )
    error = result.get("error")

    if error == CHUNK_FORBIDDEN:
        raise PermissionDenied

    if error == CHUNK_NOT_FOLDED:
        return HttpResponseBadRequest("Группы в этом режиме не сворачиваются.")

    if error:
        raise Http404

    html = render_to_string(
        "diary/journal_rows.html",
        {
            "rows": result["rows"], "link_date": result["link_date"],
            "link_groups": result["link_groups"],
        },
        request=request,
    )

    return JsonResponse({
        "html": html,
        "next": result["next"],
        "shown": result["shown"],
        "total": result["total"],
        "stats": result["stats"],
    })


@login_required
def diary_journal_export(request):
    """Журнал в CSV (или в XLSX / PDF при format=xlsx / pdf) по настройкам экрана.

    Права как у журнала; режим («только средние» или авто-переключение из-за
    размера) тоже тот же. Без выбранных групп выгружать нечего: назад в журнал.
    """
    role = journal_role(request.user)

    if role is None:
        raise PermissionDenied

    today = timezone.localdate()
    filters = Filters(request.GET, today)
    data = build_journal(request.user, role, filters, today)

    if not data["chosen"]:
        return redirect("diary_journal")

    name = f"raspisite_journal_{today.isoformat()}"

    if request.GET.get("format") == "pdf":
        if not pdf_io.available():
            messages.error(request, pdf_io.NEED_REPORTLAB)

            return redirect(request.META.get("HTTP_REFERER") or "diary_journal")

        response = HttpResponse(
            build_journal_pdf(data, f"Сформирован {today:%d.%m.%Y}"),
            content_type=pdf_io.CONTENT_TYPE,
        )
        response["Content-Disposition"] = f'attachment; filename="{name}.pdf"'

        return response

    if request.GET.get("format") == "xlsx":
        response = HttpResponse(
            build_journal_xlsx(data), content_type=XLSX_TYPE
        )
        response["Content-Disposition"] = f'attachment; filename="{name}.xlsx"'

        return response

    response = HttpResponse(
        build_journal_csv(data), content_type="text/csv; charset=utf-8"
    )
    response["Content-Disposition"] = f'attachment; filename="{name}.csv"'

    return response


@login_required
def diary_journal_general(request):
    """Старый «Общий журнал»: теперь это журнал по всем группам.

    Адрес остаётся рабочим (закладки, ссылки). Если в нём не было выбора,
    открывается журнал «все группы, неделя, только средние» — итоги по
    группам в разделителях; если форма была отправлена (f=1), параметры
    сохраняются, а при отсутствии групп берутся все доступные.
    """
    if journal_role(request.user) is None:
        raise PermissionDenied

    query = request.GET.copy()
    query.pop("reset", None)

    if "f" not in query:
        query["f"] = "1"
        query["week"] = "1"
        query["avg"] = "1"

    if not query.getlist("group"):
        query["group"] = "all"

    return redirect(reverse("diary_journal") + "?" + query.urlencode())
