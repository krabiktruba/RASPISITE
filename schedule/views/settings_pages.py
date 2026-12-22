"""Кузня: «Настройки и сверка» и «Архив выпускников» (раунд 85). Только админ."""

from django.contrib import messages
from django.shortcuts import redirect, render
from django.utils import timezone

from .. import actionlog, archive, reconcile, site_settings
from ..access import full_name
from ..models import LOG_AREA_SYSTEM, LOG_UPDATE
from .common import staff_required


def _who(user):
    """Кто меняет: ФИО, а если оно не заполнено — логин."""
    return full_name(user) or user.get_username()


def _changes_text(changes):
    return "; ".join(
        f"{definition.label}: {before} → {after}"
        for definition, before, after in changes
    )


@staff_required
def site_settings_page(request):
    """Настройки с моими значениями по умолчанию и сверка заполненности."""
    errors = {}
    entered = {}

    if request.method == "POST":
        if request.POST.get("action") == "reset":
            entered = {}
            changes, errors = site_settings.save({}, _who(request.user))
        else:
            entered = {
                definition.key: request.POST.get(definition.key, "")
                for definition in site_settings.DEFINITIONS
            }
            changes, errors = site_settings.save(
                entered, _who(request.user)
            )

        if not errors:
            if changes:
                actionlog.record(
                    LOG_AREA_SYSTEM, LOG_UPDATE,
                    ("Настройки сайта: " + _changes_text(changes))[:300],
                    force=True,
                )
                messages.success(request, "Настройки сохранены.")
            else:
                messages.info(request, "Ничего не изменилось.")

            return redirect("site_settings")

        messages.error(request, "Настройки не сохранены: исправьте поля.")

    rows = site_settings.rows()

    for row in rows:
        key = row["definition"].key
        row["error"] = errors.get(key, "")
        row["shown"] = (
            entered[key] if key in entered
            else ("" if row["is_default"] else row["value"])
        )

    items = reconcile.run(timezone.localdate())

    return render(request, "site_settings.html", {
        "rows": rows,
        "items": items,
        "summary": reconcile.counts(items),
    })


@staff_required
def graduate_archive(request):
    """Выпущенные группы и срок их хранения (только просмотр)."""
    today = timezone.localdate()
    groups = archive.rows(today)

    return render(request, "graduate_archive.html", {
        "groups": groups,
        "years": site_settings.get(site_settings.ARCHIVE_YEARS),
        "expired": sum(1 for row in groups if row["expired"]),
    })
