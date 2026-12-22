"""Кузня: справочники, время пар, импорт и экспорт, обзор."""

from datetime import datetime
from urllib.parse import urlencode

from django.contrib import messages
from django.db import DatabaseError, transaction
from django.db.models import ProtectedError
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from ..csv_io import (
    KINDS,
    build_csv,
    build_zip,
    import_csv,
    kind_choices,
    max_bytes,
)
from ..dates import (
    WEEKDAY_NAMES,
)
from ..forms import (
    AcademicYearForm,
    DutyForm,
    GroupForm,
    GroupTagForm,
    PairForm,
    PeriodForm,
    SemesterForm,
    TeacherTagForm,
)
from ..limits import (
    BREAK_COUNT,
    FIRST_PAIR,
    LAST_PAIR,
)
from ..models import (
    BreakHours,
    Course,
    Day,
    Group,
    Shift,
    StudyHours,
)
from ..palette import PERIOD_PRESETS
from ..versions import current_starts
from ..weeks import (
    WEEK_SHORT,
)
from ..workshop_edit import (
    EDIT_KEYS,
    delete_blocker,
    delete_warning,
    edit_items,
    find_item,
    item_label,
    pair_teacher_conflict,
)
from .calendar_pages import (
    _weekday_names,
)
from .common import (
    _int_param,
    staff_required,
)

WORKSHOP_FORMS = {
    "group_tag": GroupTagForm,
    "teacher_tag": TeacherTagForm,
    "group": GroupForm,
    "pair": PairForm,
    "semester": SemesterForm,
    "academic_year": AcademicYearForm,
    "period": PeriodForm,
    "duty": DutyForm,
}


FORM_PREFIXES = {
    "group_tag": "group_tag",
    "teacher_tag": "teacher_tag",
    "group": "group",
    "pair": "pair",
    "semester": "semester",
    "academic_year": "academic_year",
    "period": "period",
    "duty": "duty",
}


def _build_workshop_forms(data=None, active_key=None):
    return {
        key: form_class(
            data=data if key == active_key else None,
            prefix=FORM_PREFIXES[key],
        )
        for key, form_class in WORKSHOP_FORMS.items()
    }


# Разделы Кузни: ключ, заголовок, действие «Добавить», что выбирать
WORKSHOP_CARDS = (
    ("group_tag", "Факультеты", "add_group_tag", "факультет"),
    ("teacher_tag", "Теги преподавателей", "add_teacher_tag", "тег"),
    ("group", "Группы", "add_group", "группу"),
    ("pair", "Пары", "add_pair", "пару"),
    ("semester", "Семестры", "add_semester", "семестр"),
    ("academic_year", "Учебные годы", "add_academic_year", "учебный год"),
    ("period", "Периоды", "add_period", "период"),
    ("duty", "Дежурные", "add_duty", "дежурство"),
)


EDIT_ACTIONS = ("update_item", "delete_item", "delete_confirmed")


def _workshop_url(shift_id, mode, **extra):
    """Адрес Кузни: смена и режим звонков сохраняются, лишнее отбрасывается."""
    query = {"time_shift": shift_id, "time_mode": mode}
    query.update({k: v for k, v in extra.items() if v not in (None, "")})

    return f"{reverse('workshop')}?{urlencode(query)}"


def _make_edit_form(key, item, data=None):
    """Форма раздела, заполненная данными выбранной записи."""
    form = WORKSHOP_FORMS[key](
        data=data,
        instance=item,
        prefix=FORM_PREFIXES[key],
    )

    return form


def _edit_state(request, key, raw_item, action):
    """Режим редактирования одного раздела.

    Возвращает (состояние, ошибка, успех). Состояние описывает выбранную
    запись, форму с её настройками и стадию подтверждения удаления.
    """
    error = ""
    success = ""

    item = find_item(key, raw_item) if raw_item else None
    form = None
    confirm = False
    confirm_text = ""

    if raw_item and item is None:
        error = "Запись не найдена: возможно, её уже удалили."

    elif item is not None and request.method == "POST":
        label = item_label(key, item)

        if action == "update_item":
            old_teacher_id = getattr(item, "teacher_id", None)
            form = _make_edit_form(key, item, request.POST)

            if not form.is_valid():
                error = "Проверьте заполненные поля."

            else:
                new_teacher = form.cleaned_data.get("teacher")

                warning = ""

                if (
                    key == "pair"
                    and new_teacher is not None
                    and new_teacher.pk != old_teacher_id
                ):
                    warning = pair_teacher_conflict(item, new_teacher)

                if not error:
                    try:
                        with transaction.atomic():
                            form.save()

                    except (DatabaseError, ValueError) as exc:
                        error = f"Не удалось сохранить изменения: {exc}"

                    else:
                        item = find_item(key, item.pk)
                        label = item_label(key, item)
                        success = f"Изменения сохранены: {label}."
                        form = None

                        if warning:
                            messages.warning(
                                request, f"Совпадение у преподавателя. {warning}"
                            )

        elif action == "delete_item":
            error = delete_blocker(key, item)

            if not error:
                confirm = True
                confirm_text = f"Удалить «{label}»? {delete_warning(key, item)}"

        elif action == "delete_confirmed":
            error = delete_blocker(key, item)

            if not error:
                try:
                    with transaction.atomic():
                        item.delete()

                except ProtectedError:
                    error = (
                        "Нельзя удалить: запись используется "
                        "в других данных."
                    )

                except DatabaseError as exc:
                    error = f"Не удалось удалить запись: {exc}"

                else:
                    success = f"Удалено: {label}."
                    item = None

    # Форма со свойствами выбранной записи (если нет формы с ошибками)
    if item is not None and form is None and not confirm:
        form = _make_edit_form(key, item)

    state = {
        "key": key,
        "item": item,
        "form": form,
        "confirm": confirm,
        "confirm_text": confirm_text,
    }

    return state, error, success


def _build_cards(forms, edit, shift_id, mode):
    """Данные карточек Кузни для шаблона: добавление или редактирование."""
    cards = {}

    for key, title, add_action, noun in WORKSHOP_CARDS:
        card = {
            "key": key,
            "title": title,
            "noun": noun,
            "add_action": add_action,
            "editing": False,
            "form": forms[key],
            "edit_url": _workshop_url(shift_id, mode, edit=key),
            "cancel_url": _workshop_url(shift_id, mode),
        }

        if edit is not None and edit["key"] == key:
            item = edit["item"]

            card.update({
                "editing": True,
                "form": edit["form"],
                "item": item,
                "confirm": edit["confirm"],
                "confirm_text": edit["confirm_text"],
                "back_url": (
                    _workshop_url(shift_id, mode, edit=key, item=item.pk)
                    if item is not None else ""
                ),
                "items": [
                    {
                        "label": item_label(key, obj),
                        "url": _workshop_url(
                            shift_id, mode, edit=key, item=obj.pk
                        ),
                        "selected": item is not None and obj.pk == item.pk,
                    }
                    for obj in edit_items(key)
                ],
            })

        cards[key] = card

    return cards


def _form_has_input(form):
    if not form.is_bound:
        return False

    for field_name in form.fields:
        value = form.data.get(form.add_prefix(field_name), "")

        if value is not None and str(value).strip():
            return True

    return False


def _format_time(value):
    return value.strftime("%H:%M") if value else ""


def _selected_time_settings(request, shifts):
    valid_shift_ids = {shift.shift_id for shift in shifts}
    default_shift_id = shifts[0].shift_id if shifts else 1

    # Из формы (POST) или из ссылки режима редактирования (GET)
    source = request.POST if request.method == "POST" else request.GET

    try:
        shift_id = int(
            source.get("time_shift", default_shift_id)
        )
    except (TypeError, ValueError):
        shift_id = default_shift_id

    if shift_id not in valid_shift_ids:
        shift_id = default_shift_id

    mode = source.get("time_mode", "study")

    if mode not in {"study", "break"}:
        mode = "study"

    return shift_id, mode


def _time_table_context(
    shift_id,
    mode,
    post_data=None,
    preserve_post=False,
):
    if mode == "break":
        records = {
            item.break_number: item
            for item in BreakHours.objects.filter(
                shift_id=shift_id
            )
        }
        row_count = BREAK_COUNT
        number_label = "Номер перемены"
    else:
        records = {
            item.pair_number: item
            for item in StudyHours.objects.filter(
                shift_id=shift_id
            )
        }
        row_count = LAST_PAIR
        number_label = "Номер пары"

    rows = []

    for number in range(1, row_count + 1):
        record = records.get(number)

        if mode == "break":
            start = (
                _format_time(record.break_start_time)
                if record else ""
            )
            end = (
                _format_time(record.break_end_time)
                if record else ""
            )
        else:
            start = (
                _format_time(record.pair_start_time)
                if record else ""
            )
            end = (
                _format_time(record.pair_end_time)
                if record else ""
            )

        start_key = f"time_{number}_start"
        end_key = f"time_{number}_end"

        if preserve_post and post_data is not None:
            start = post_data.get(start_key, start)
            end = post_data.get(end_key, end)

        rows.append({
            "number": number,
            "start_key": start_key,
            "end_key": end_key,
            "start": start,
            "end": end,
        })

    return {
        "rows": rows,
        "number_label": number_label,
        "mode": mode,
    }


def _parse_time_updates(request, shift_id, mode):
    updates = []
    errors = []
    row_count = BREAK_COUNT if mode == "break" else LAST_PAIR

    for number in range(1, row_count + 1):
        start_raw = request.POST.get(
            f"time_{number}_start", ""
        ).strip()

        end_raw = request.POST.get(
            f"time_{number}_end", ""
        ).strip()

        if not start_raw and not end_raw:
            continue

        if not start_raw or not end_raw:
            errors.append(
                f"Строка {number}: укажите начало и окончание."
            )
            continue

        try:
            start = datetime.strptime(
                start_raw, "%H:%M"
            ).time()

            end = datetime.strptime(
                end_raw, "%H:%M"
            ).time()

        except ValueError:
            errors.append(
                f"Строка {number}: некорректное время."
            )
            continue

        if start >= end:
            errors.append(
                f"Строка {number}: начало должно быть раньше окончания."
            )
            continue

        updates.append({
            "shift_id": shift_id,
            "number": number,
            "start": start,
            "end": end,
            "mode": mode,
        })

    return updates, errors


def _save_time_updates(updates):
    for item in updates:
        if item["mode"] == "break":
            BreakHours.objects.update_or_create(
                shift_id=item["shift_id"],
                break_number=item["number"],
                defaults={
                    "break_start_time": item["start"],
                    "break_end_time": item["end"],
                },
            )
        else:
            StudyHours.objects.update_or_create(
                shift_id=item["shift_id"],
                pair_number=item["number"],
                defaults={
                    "pair_start_time": item["start"],
                    "pair_end_time": item["end"],
                },
            )


def _run_import(request):
    """Загрузка CSV из формы Кузни. Возвращает отчёт для карточки."""
    kind = request.POST.get("kind", "")
    dry_run = request.POST.get("dry_run") == "1"
    replace = request.POST.get("mode") == "replace"
    confirmed = request.POST.get("confirm_replace") == "1"
    upload = request.FILES.get("file")

    if upload is None:
        report = import_csv(kind, b"", dry_run)

        if kind in KINDS:
            report["fatal"] = "выберите файл CSV"

        return report

    # На один байт больше предела: так видно, что файл слишком большой
    return import_csv(
        kind, upload.read(max_bytes(kind) + 1), dry_run,
        replace=replace, confirmed=confirmed,
    )


@staff_required
def workshop_export(request):
    """Скачивание данных Кузни в CSV (то же читает импорт)."""
    kind = request.GET.get("kind", "")

    if kind not in KINDS:
        raise Http404

    template = request.GET.get("template") == "1"

    response = HttpResponse(
        build_csv(kind, template=template),
        content_type="text/csv; charset=utf-8",
    )
    name = f"raspisite_{kind}{'_template' if template else ''}.csv"
    response["Content-Disposition"] = f'attachment; filename="{name}"'

    return response


@staff_required
def workshop_export_all(request):
    """Все наборы Кузни одним ZIP: те же CSV, что и при выгрузке по одному."""
    response = HttpResponse(build_zip(), content_type="application/zip")
    name = f"raspisite_{timezone.localdate().isoformat()}.zip"
    response["Content-Disposition"] = f'attachment; filename="{name}"'

    return response


@staff_required
def schedule_overview(request):
    """Общее расписание: строки — группы, столбцы — дни недели (Пн–Сб).

    Показывает постоянное недельное расписание (таблица Day), разовые правки
    сюда не входят. Клетки раскрашены в шахматном порядке, чтобы шесть дней
    одной группы не сливались. Клетка ведёт в редактор недели этой группы.
    """
    names = _weekday_names()
    columns = [
        {"number": number, "name": names.get(number, WEEKDAY_NAMES[number])}
        for number in range(1, 7)
    ]

    shifts = list(Shift.objects.order_by("shift_id"))
    selected_shift_id = _int_param(request.GET.get("shift"))

    if selected_shift_id not in {shift.shift_id for shift in shifts}:
        selected_shift_id = None

    groups = Group.objects.select_related(
        "shift",
        "group_course",
        "group_tag",
    ).order_by("shift_id", "group_name", "group_id")

    if selected_shift_id:
        groups = groups.filter(shift_id=selected_shift_id)

    groups = list(groups)

    lessons = {}

    days = (
        Day.objects
        .filter(
            group_id__in=[group.group_id for group in groups],
            weekday_id__in=range(1, 7),
            pair_number__range=(FIRST_PAIR, LAST_PAIR),
        )
        .select_related("pair", "pair__teacher")
        .order_by("pair_number")
    )

    starts = current_starts(
        [group.group_id for group in groups], timezone.localdate()
    )

    for day in days:
        if starts.get(day.group_id) != day.valid_from:
            continue

        lessons.setdefault((day.group_id, day.weekday_id), []).append({
            "number": day.pair_number,
            "name": day.pair.pair_name + (
                f" ({WEEK_SHORT[day.week]})" if day.week else ""
            ),
            "teacher": day.pair.teacher.teacher_name,
        })

    rows = []

    for row_index, group in enumerate(groups):
        edit_url = reverse("group_edit", args=[group.group_id])

        cells = [
            {
                # Шахматный порядок: тон зависит от суммы номера строки и столбца
                "tone": (row_index + column_index) % 2,
                "lessons": lessons.get((group.group_id, column["number"]), []),
                "url": edit_url,
                "label": (
                    f"{group.group_name}, {column['name']}: "
                    "открыть редактор расписания группы"
                ),
            }
            for column_index, column in enumerate(columns)
        ]

        rows.append({"group": group, "cells": cells})

    return render(request, "overview.html", {
        "columns": columns,
        "rows": rows,
        "shifts": shifts,
        "selected_shift_id": selected_shift_id,
    })


@staff_required
def workshop(request):
    for course_id in range(1, 5):
        Course.objects.get_or_create(course_id=course_id)

    for shift_id in range(1, 3):
        Shift.objects.get_or_create(shift_id=shift_id)

    shifts = list(Shift.objects.order_by("shift_id"))

    action = (
        request.POST.get("action", "")
        if request.method == "POST"
        else ""
    )

    form_actions = {
        "add_group_tag": "group_tag",
        "add_teacher_tag": "teacher_tag",
        "add_group": "group",
        "add_pair": "pair",
        "add_semester": "semester",
        "add_academic_year": "academic_year",
        "add_period": "period",
        "add_duty": "duty",
    }

    active_key = form_actions.get(action)

    forms = _build_workshop_forms(
        data=request.POST if active_key else None,
        active_key=active_key,
    )

    selected_shift_id, selected_time_mode = (
        _selected_time_settings(request, shifts)
    )

    # Режим редактирования: из адреса (открытие) или скрытых полей (кнопки)
    source = request.POST if request.method == "POST" else request.GET
    edit_key = source.get("edit", "")

    if edit_key not in EDIT_KEYS or (
        request.method == "POST" and action not in EDIT_ACTIONS
    ):
        edit_key = ""

    edit = None
    error = ""
    success = ""
    preserve_post = False
    import_report = None

    if edit_key:
        edit, error, success = _edit_state(
            request, edit_key, source.get("item", ""), action
        )

    if request.method == "POST" and not edit_key:

        # Добавление записи из выбранной формы
        if active_key:
            form = forms[active_key]

            if not _form_has_input(form):
                error = "Заполните форму перед добавлением."

            elif form.is_valid():
                try:
                    with transaction.atomic():
                        form.save()

                    success = "Запись добавлена."

                    forms[active_key] = WORKSHOP_FORMS[active_key](
                        prefix=FORM_PREFIXES[active_key]
                    )

                except (DatabaseError, ValueError) as exc:
                    error = f"Не удалось добавить запись: {exc}"

            else:
                error = "Проверьте заполненные поля."

        # Сохранение расписания звонков
        elif action == "save_times":
            updates, time_errors = _parse_time_updates(
                request,
                selected_shift_id,
                selected_time_mode,
            )

            if time_errors:
                error = " ".join(time_errors)

            elif not updates:
                error = "Укажите хотя бы одно время."

            else:
                try:
                    with transaction.atomic():
                        _save_time_updates(updates)

                    success = "Расписание звонков сохранено."

                except (DatabaseError, ValueError) as exc:
                    error = f"Не удалось сохранить расписание: {exc}"

            preserve_post = bool(error)

        # Загрузка CSV: отчёт показывается в карточке «Импорт и экспорт»
        elif action == "import_csv":
            import_report = _run_import(request)

        # show_time переключает смену или режим,
        # не сохраняя введённые значения.

    # После успешного действия — переход на обычную страницу (GET), а не
    # показ ответа на POST: обновление страницы (F5) не отправляет форму
    # повторно, а поля добавления не остаются заполненными.
    if request.method == "POST" and success and not error:
        messages.success(request, success)
        extra = {}

        if edit_key:
            extra["edit"] = edit_key

            if edit is not None and edit["item"] is not None:
                extra["item"] = edit["item"].pk

        return redirect(
            _workshop_url(selected_shift_id, selected_time_mode, **extra)
        )

    context = _build_workshop_context(
        forms=forms,
        edit=edit,
        import_report=import_report,
        import_kind=request.POST.get("kind", "") if import_report else "",
        shifts=shifts,
        selected_shift_id=selected_shift_id,
        selected_time_mode=selected_time_mode,
        error=error,
        success=success,
        post_data=request.POST if action == "save_times" else None,
        preserve_post=preserve_post,
    )

    return render(request, "workshop.html", context)


def _build_workshop_context(
    forms,
    edit,
    import_report,
    import_kind,
    shifts,
    selected_shift_id,
    selected_time_mode,
    error="",
    success="",
    post_data=None,
    preserve_post=False,
):
    return {
        "group_tag_form": forms["group_tag"],
        "teacher_tag_form": forms["teacher_tag"],
        "group_form": forms["group"],
        "pair_form": forms["pair"],
        "semester_form": forms["semester"],
        "period_presets": PERIOD_PRESETS,
        "cards": _build_cards(
            forms, edit, selected_shift_id, selected_time_mode
        ),
        "data_kinds": kind_choices(),
        "import_report": import_report,
        "import_kind": import_kind,
        "shifts": shifts,
        "selected_shift_id": selected_shift_id,
        "selected_time_mode": selected_time_mode,
        "time_table": _time_table_context(
            selected_shift_id,
            selected_time_mode,
            post_data=post_data,
            preserve_post=preserve_post,
        ),
        "error": error,
        "success": success,
    }
