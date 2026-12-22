"""Страницы умной загрузки данных (раунды 78–79). Только администратор."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from .. import (
    actionlog,
    ai_assist,
    import_journal,
    import_map,
    scan_read,
    smart_import,
    table_read,
)
from ..models import (
    IMPORT_PREVIEW,
    LOG_AREA_SYSTEM,
    LOG_OTHER,
    ImportBatch,
)
from .common import staff_required

SHOWN_COLUMNS_ROWS = 25


def _read_upload(request):
    """Файлы формы: [(имя, байты)] и текст ошибки (или пусто)."""
    files = request.FILES.getlist("files")

    if not files:
        return [], "Выберите хотя бы один файл."

    limit = smart_import.MAX_UPLOAD_BYTES
    total = 0
    result = []

    for upload in files:
        data = upload.read(limit + 1)
        total += len(data)

        if total > limit:
            return [], f"Файлы больше {limit // (1024 * 1024)} МБ в сумме."

        result.append((upload.name, data))

    return result, ""


@staff_required
def import_home(request):
    """Загрузка файлов и журнал загрузок."""
    if request.method == "POST":
        files, error = _read_upload(request)

        if error:
            messages.error(request, error)
            return redirect("import_home")

        batch, problems = smart_import.start_batch(request.user, files)

        for text in problems:
            messages.warning(request, text)

        if batch is None:
            messages.error(request, "Не удалось прочитать ни одной таблицы.")
            return redirect("import_home")

        return redirect("import_preview", batch_id=batch.pk)

    return render(request, "import_home.html", {
        "rows": smart_import.journal_rows(),
        "max_mb": smart_import.MAX_UPLOAD_BYTES // (1024 * 1024),
        "ai_status": ai_assist.status_text(ai_assist.get_config()) or "не подключён",
        "ai_ready": ai_assist.get_config() is not None,
        "reading": scan_read.capabilities(scan_read.scanner_from_settings()),
        "kinds": [
            (key, import_map.SPECS[key]["title"])
            for key in import_map.KIND_ORDER
        ],
    })


def _column_options(table, header_row):
    row = table.rows[header_row] if header_row is not None else []

    return [
        (
            index,
            f"{table_read.column_label(index)}: {text or '(без названия)'}",
        )
        for index, text in enumerate(row)
    ]


def _header_options(table):
    options = []

    for index, row in enumerate(table.rows[:SHOWN_COLUMNS_ROWS]):
        cells = " | ".join(cell for cell in row[:4] if cell)
        options.append((index, f"строка {table.lines[index]}: {cells[:60]}"))

    return options


def _table_context(index, table, plan, report):
    kind = plan.get("kind")
    header_row = plan.get("header_row")
    spec = import_map.SPECS.get(kind)
    mapping = plan.get("map", {})
    columns = _column_options(table, header_row)
    targets = []

    if spec:
        for number, name in enumerate(import_map.targets_of(kind)):
            targets.append({
                "number": number,
                "name": name,
                "required": name in spec["required"],
                "column": mapping.get(name),
            })

    used = set(mapping.values())
    unused = [label for column, label in columns if column not in used]
    errors = (report or {}).get("errors", [])

    return {
        "index": index,
        "name": table.name,
        "source": table.source,
        "row_count": max(len(table.rows) - (header_row or 0) - 1, 0),
        "kind": kind,
        "skip": bool(plan.get("skip")),
        "header_row": header_row,
        "header_options": _header_options(table),
        "columns": columns,
        "targets": targets,
        "unused": unused,
        "personal": import_map.personal_columns(table, plan)
        if header_row is not None else [],
        "by_ai": plan.get("by") == "ai",
        "comment": plan.get("comment") or "",
        "report": report,
        "errors": errors[:smart_import.SHOWN_ERRORS],
        "more_errors": max(len(errors) - smart_import.SHOWN_ERRORS, 0),
        "headers": spec["headers"] if spec else [],
        "missing": import_map.missing_required(kind, mapping) if spec else [],
    }


def _preview_page(request, batch, tables, plans, outcome, ai_error=""):
    items = [
        _table_context(index, table, plans[index], outcome["results"][index])
        for index, table in enumerate(tables)
    ]
    undecided = [
        item["name"] for item in items if not item["kind"] and not item["skip"]
    ]
    active = [item for item in items if item["kind"] and not item["skip"]]

    questions = outcome.get("questions", [])
    can_apply = (
        bool(active) and not undecided and not outcome["failed"]
        and not questions
    )

    return render(request, "import_preview.html", {
        "batch": batch,
        "items": items,
        "outcome": outcome,
        "questions": questions,
        "ai_ready": ai_assist.get_config() is not None,
        "ai_error": ai_error,
        "undecided": undecided,
        "can_apply": can_apply,
        "kinds": [
            (key, import_map.SPECS[key]["title"])
            for key in import_map.KIND_ORDER
        ],
    })


def _log_import(batch, outcome):
    actionlog.record(
        LOG_AREA_SYSTEM, LOG_OTHER,
        f"Загрузка данных №{batch.pk}: "
        f"{smart_import.summary_text(batch.summary)} "
        f"(файлы: {batch.filenames[:150]})",
        force=True,
    )


@staff_required
def import_preview(request, batch_id):
    """Предпросмотр загрузки: тип и столбцы можно поправить и пересчитать."""
    batch = ImportBatch.objects.filter(
        pk=batch_id, status=IMPORT_PREVIEW
    ).first()

    if batch is None:
        raise Http404

    tables, plans = smart_import.load_batch(batch)

    ai_error = ""

    if request.method == "POST":
        action = request.POST.get("action", "")
        answer = request.POST.get("answer", "")
        ask_ai = request.POST.get("ask_ai", "")

        if answer:
            action = "answer"
        elif ask_ai:
            action = "ask_ai"

        if action == "cancel" or (
            action == "answer" and answer.partition("|")[2] == "cancel"
        ):
            batch.delete()
            messages.success(request, "Загрузка отменена, ничего не изменилось.")
            return redirect("import_home")

        stored = plans
        plans = smart_import.update_plans(tables, plans, request.POST)

        if action == "answer":
            token, _sep, choice = answer.partition("|")
            current = smart_import.run(
                tables, plans, dry_run=True, decisions=batch.decisions
            )
            batch.decisions = smart_import.record_answer(
                batch.decisions, current["questions"], token, choice
            )
            batch.plan = plans
            batch.save(update_fields=["plan", "decisions"])

            return redirect("import_preview", batch_id=batch.pk)

        if action == "ask_ai":
            number = int(ask_ai) if ask_ai.isdigit() else -1

            if 0 <= number < len(tables):
                found, ai_error = smart_import.ask_ai_for(tables[number])

                if found:
                    found["skip"] = False
                    plans[number] = found
                    messages.success(
                        request,
                        f"ИИ подобрал столбцы для «{tables[number].name}». "
                        f"Проверьте их ниже.",
                    )

            action = "recheck"
            stored = plans

        # Применять можно только то, что человек уже видел в предпросмотре
        if action == "apply" and smart_import.signature(
            plans
        ) != smart_import.signature(stored):
            messages.warning(
                request,
                "Вы поменяли настройки. Проверьте предпросмотр ниже и "
                "нажмите «Применить» ещё раз.",
            )
            action = "recheck"

        if action == "apply" and smart_import.undecided(tables, plans):
            messages.error(
                request, "Выберите тип данных или «Не загружать» для всех таблиц."
            )
            action = "recheck"

        if action == "apply":
            try:
                outcome = smart_import.apply_batch(batch, tables, plans)
            except smart_import.BatchGone:
                messages.error(request, "Эта загрузка уже применена или отменена.")
                return redirect("import_home")

            if not outcome["failed"] and not outcome["pending"]:
                batch.refresh_from_db()
                _log_import(batch, outcome)
                messages.success(
                    request,
                    f"Загрузка №{batch.pk} выполнена: "
                    f"{smart_import.summary_text(batch.summary)}.",
                )
                return redirect("import_home")

            if outcome["pending"] and not outcome["failed"]:
                messages.error(
                    request, "Ничего не сохранено: ответьте на вопросы ниже."
                )
            else:
                messages.error(
                    request, "Ничего не сохранено: в файлах есть ошибки (ниже)."
                )

            return _preview_page(request, batch, tables, plans, outcome)

        # Пересчитать
        batch.plan = plans
        batch.save(update_fields=["plan"])

    outcome = smart_import.run(
        tables, plans, dry_run=True, decisions=batch.decisions
    )

    return _preview_page(request, batch, tables, plans, outcome, ai_error)


@staff_required
def import_rollback(request, batch_id):
    """Откат последней загрузки: сначала показывается, что будет удалено."""
    batch = ImportBatch.objects.filter(pk=batch_id).first()

    if batch is None:
        raise Http404

    error = ""
    result = None

    try:
        result = smart_import.rollback_batch(batch, request.user, dry_run=True)
    except import_journal.RollbackError as exc:
        error = str(exc)

    if request.method == "POST" and not error:
        if request.POST.get("confirm") != "1":
            messages.error(request, "Поставьте галочку подтверждения.")
        else:
            try:
                result = smart_import.rollback_batch(batch, request.user)
            except import_journal.RollbackError as exc:
                messages.error(request, str(exc))
                return redirect("import_rollback", batch_id=batch.pk)

            actionlog.record(
                LOG_AREA_SYSTEM, LOG_OTHER,
                f"Откат загрузки данных №{batch.pk}: удалено "
                f"{import_journal.deleted_text(result['deleted']) or 'ничего'}",
                force=True,
            )
            messages.success(request, f"Загрузка №{batch.pk} откачена.")
            return redirect("import_home")

    return render(request, "import_rollback.html", {
        "batch": batch,
        "error": error,
        "result": result,
        "deleted": import_journal.deleted_text(result["deleted"]) if result else "",
        "back": reverse("import_home"),
    })
