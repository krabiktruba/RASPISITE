"""Конструктор: раздел «Оценки» (типы оценок, их цвет и вес).

Страница только для администратора. Раздел «Расписание» (раунд 70) — часы по
предметам группы и калькулятор; раздел «Правила» (раунд 71) — пределы
нагрузки преподавателей; общая шапка с вкладками лежит в
constructor_tabs.html.
"""

from collections import defaultdict
from urllib.parse import urlencode

from django.contrib import messages
from django.db import transaction
from django.db.models import Max
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from schedule.dates import WEEKDAY_SHORT, parse_date
from schedule.limits import FIRST_PAIR, LAST_PAIR
from schedule.models import SCHEDULE_FROM, Day, Group, Semester
from schedule.versions import current_start
from schedule.views.common import staff_required
from schedule.weeks import WEEK_SHORT

from .grade_types import (
    clean_type_form,
    delete_blocker,
    ensure_initial_types,
    formula_preview,
    hide_blocker,
    tone_style,
)
from .hours_calc import (
    HOURS_PER_PAIR,
    KINDS,
    MINUTES_PER_HOUR,
    STATUS_TEXT,
    calculator,
    clean_hours_form,
    field_name,
    group_subjects,
    parse_amount,
    save_hours,
)
from .models import (
    MAX_SCORE,
    TYPE_COMPUTED,
    TYPE_CREDIT,
    TYPE_SCORE,
    AdmissionRule,
    GradeType,
    LoadRule,
)
from .student_journal import current_semester


@staff_required
def constructor_home(request):
    return redirect("constructor_grades")


def _row(grade_type, form=None):
    """Строка списка: тип, его стиль, что можно делать и (если правили) ввод."""
    count = grade_type.marks.count() if grade_type.pk else 0

    return {
        "type": grade_type,
        "style": tone_style(grade_type),
        "marks": count,
        "weighted": grade_type.behavior == TYPE_SCORE,
        "can_delete": not delete_blocker(grade_type),
        "can_hide": not hide_blocker(grade_type),
        "behavior_note": {
            TYPE_CREDIT: "Зачёт / не зачёт",
            TYPE_COMPUTED: "Считается по формуле",
        }.get(grade_type.behavior, ""),
        "form": form,
    }


def _save_values(grade_type, values):
    """Переносит проверенные значения формы в тип (вес — только у баллов)."""
    grade_type.name = values["name"]
    grade_type.description = values["description"]
    grade_type.color = values["color"]

    if grade_type.behavior == TYPE_SCORE:
        grade_type.weight = values["weight"]


def _find(request):
    raw = request.POST.get("type_id", "")

    if not (raw.isascii() and raw.isdigit()):
        raise Http404("Нет такого типа.")

    try:
        return GradeType.objects.get(pk=int(raw))
    except GradeType.DoesNotExist:
        raise Http404("Нет такого типа.") from None


def _add(request):
    values, errors = clean_type_form(request.POST)

    if errors:
        return {"values": request.POST, "errors": errors}

    with transaction.atomic():
        last = GradeType.objects.aggregate(last=Max("position"))["last"] or 0
        GradeType.objects.create(
            name=values["name"], description=values["description"],
            color=values["color"], weight=values["weight"],
            behavior=TYPE_SCORE, position=last + 1,
        )

    messages.success(request, f"Тип «{values['name']}» добавлен.")

    return None


def _edit(request, grade_type):
    values, errors = clean_type_form(request.POST, grade_type)

    if errors:
        return {"values": request.POST, "errors": errors}

    _save_values(grade_type, values)
    grade_type.save()
    messages.success(request, f"Тип «{grade_type.name}» сохранён.")

    return None


def _toggle(request, grade_type):
    if not grade_type.is_hidden:
        problem = hide_blocker(grade_type)

        if problem:
            messages.error(request, problem)

            return

    grade_type.is_hidden = not grade_type.is_hidden
    grade_type.save(update_fields=["is_hidden"])
    messages.success(
        request,
        f"Тип «{grade_type.name}» скрыт." if grade_type.is_hidden
        else f"Тип «{grade_type.name}» снова доступен.",
    )


def _delete(request, grade_type):
    problem = delete_blocker(grade_type)

    if problem:
        messages.error(request, problem)

        return

    name = grade_type.name
    grade_type.delete()
    messages.success(request, f"Тип «{name}» удалён.")


@staff_required
def constructor_grades(request):
    """Список типов оценок: добавить, изменить, скрыть, предпросмотр формулы."""
    ensure_initial_types()

    add_form = None
    edit_forms = {}

    if request.method == "POST":
        action = request.POST.get("action", "")

        if action == "add":
            add_form = _add(request)
        else:
            grade_type = _find(request)

            if action == "save":
                result = _edit(request, grade_type)

                if result is not None:
                    edit_forms[grade_type.pk] = result
            elif action == "toggle":
                _toggle(request, grade_type)
            elif action == "delete":
                _delete(request, grade_type)
            else:
                raise Http404("Нет такого действия.")

        if add_form is None and not edit_forms:
            return redirect(reverse("constructor_grades"))

    types = list(GradeType.objects.all())
    rows = [_row(item, edit_forms.get(item.pk)) for item in types]

    return render(request, "diary/constructor_grades.html", {
        "rows": rows,
        "add_form": add_form,
        "formula": formula_preview(types),
        "tab": "grades",
    })


# ---------------------------------------------------------------------------
# Раздел «Расписание»: часы по предметам и калькулятор (раунд 70)
# ---------------------------------------------------------------------------

def _number_param(raw):
    raw = (raw or "").strip()

    return int(raw) if raw.isascii() and raw.isdigit() else None


def _schedule_query(group, semester, until=None):
    query = {"group": group.pk, "semester": semester.pk}

    if until:
        query["until"] = until.isoformat()

    return urlencode(query)


def _pattern_grid(group, today):
    """Шаблон расписания группы (действующая версия) для просмотра:
    [{номер пары, ячейки по дням}]; правок на даты здесь нет."""
    start = current_start(group.pk, today)
    cells = defaultdict(list)

    records = Day.objects.filter(group=group, valid_from=start).select_related(
        "pair"
    ).order_by("weekday_id", "pair_number", "week")

    for record in records:
        cells[(record.pair_number, record.weekday_id)].append({
            "name": record.pair.pair_name,
            "week": WEEK_SHORT.get(record.week, ""),
        })

    weekdays = [(number, WEEKDAY_SHORT[number]) for number in range(1, 7)]
    rows = [
        {
            "number": number,
            "cells": [cells.get((number, weekday), []) for weekday, _ in weekdays],
        }
        for number in range(FIRST_PAIR, LAST_PAIR + 1)
    ]

    return {
        "weekdays": [label for _number, label in weekdays],
        "rows": rows,
        "empty": not cells,
        "start": start,
        "versioned": start != SCHEDULE_FROM,
    }


def _weekly_inputs(params, pairs):
    """Пар в неделю, введённые в калькулятор: ({пара: число}, {пара: текст ошибки})."""
    values = {}
    problems = {}

    for pair in pairs:
        raw = params.get(f"w{pair.pk}", "")

        try:
            amount = parse_amount(raw)
        except ValueError as error:
            problems[pair.pk] = str(error)

            continue

        if amount is not None:
            values[pair.pk] = amount

    return values, problems


def _hour_fields(row, posted=None):
    """Поля формы часов одного предмета: [{имя, подпись, значение}]."""
    pair_id = row["pair"].pk
    names = (("total", "Всего"), *KINDS)
    fields = []

    for kind, label in names:
        name = field_name(pair_id, kind)

        if posted is not None:
            value = posted.get(name, "")
        elif kind == "total":
            value = row["total"] or ""
        else:
            kinds = {key: number for key, _label, number in row["kinds"]}
            value = kinds[kind] or ""

        fields.append({"name": name, "label": label, "value": value})

    return fields


@staff_required
def constructor_schedule(request):
    """Раздел «Расписание»: группа, часы по её предметам, калькулятор и шаблон."""
    today = timezone.localdate()
    source = request.POST if request.method == "POST" else request.GET

    groups = list(Group.objects.select_related("group_tag").order_by("group_name"))
    semesters = list(Semester.objects.order_by("semester_number"))

    group_id = _number_param(source.get("group"))
    group = next((item for item in groups if item.pk == group_id), None)

    semester_id = _number_param(source.get("semester"))
    semester = next((item for item in semesters if item.pk == semester_id), None)

    if semester is None:
        semester = current_semester(today, semesters)

    context = {
        "tab": "schedule",
        "groups": groups,
        "semesters": semesters,
        "group": group,
        "semester": semester,
        "hours_per_pair": HOURS_PER_PAIR,
        "minutes_per_hour": MINUTES_PER_HOUR,
        "statuses": STATUS_TEXT,
    }

    if group is None or semester is None:
        return render(request, "diary/constructor_schedule.html", context)

    pairs = group_subjects(group)
    posted = None
    errors = {}

    if request.method == "POST":
        values, errors = clean_hours_form(request.POST, pairs)

        if not errors:
            with transaction.atomic():
                changed = save_hours(group, semester, values)

            messages.success(
                request,
                "Часы сохранены." if changed else "Ничего не изменилось.",
            )

            return redirect(
                reverse("constructor_schedule")
                + "?" + _schedule_query(group, semester)
            )

        posted = request.POST
        messages.error(request, "Часы не сохранены: исправь отмеченные строки.")

    until = parse_date(request.GET.get("until"), None)
    weekly, weekly_errors = _weekly_inputs(request.GET, pairs)
    result = calculator(group, semester, today, until, weekly)

    for row in result["rows"]:
        pair_id = row["pair"].pk
        row["fields"] = _hour_fields(row, posted)
        row["errors"] = errors.get(pair_id, [])
        row["weekly_error"] = weekly_errors.get(pair_id, "")

        if not row["weekly_value"] and request.GET.get(f"w{pair_id}"):
            row["weekly_value"] = request.GET.get(f"w{pair_id}")

    context.update({
        "calc": result,
        "until_value": until.isoformat() if until else "",
        "pattern": _pattern_grid(group, today),
        "editor_url": reverse("group_edit", kwargs={"group_id": group.pk}),
    })

    return render(request, "diary/constructor_schedule.html", context)


# ---------------------------------------------------------------------------
# Раздел «Правила»: пределы нагрузки преподавателей (раунд 71)
# ---------------------------------------------------------------------------

MAX_WEEK_HOURS_LIMIT = 100
MAX_DAY_PAIRS_LIMIT = 12


def _limit(post, name, label, top):
    """Предел из поля формы: (число или None, текст ошибки или "")."""
    raw = (post.get(name) or "").strip()

    if not raw:
        return None, ""

    if not (raw.isascii() and raw.isdigit()):
        return None, f"{label}: нужно целое число или пусто."

    value = int(raw)

    if not 1 <= value <= top:
        return None, f"{label}: от 1 до {top}, либо пусто."

    return value, ""


MAX_ABSENCES_LIMIT = 999


def _shown(posted, name, stored):
    """Что показать в поле: введённое при ошибке, иначе сохранённое."""
    if posted is not None:
        return posted.get(name, "")

    return "" if stored is None else stored


def _whole(post, name, label, low, high, required):
    """Целое число из поля: (число или None, ошибка или "")."""
    raw = (post.get(name) or "").strip()

    if not raw:
        return (None, f"{label}: укажи число.") if required else (None, "")

    if not (raw.isascii() and raw.isdigit()) or not low <= int(raw) <= high:
        return None, f"{label}: целое число от {low} до {high}."

    return int(raw), ""


def _admission_values(post):
    """Правила допуска из формы: (значения, ошибки по полям)."""
    errors = {}
    values = {}
    fields = (
        ("pass_score", "Низкая оценка — ниже", 1, MAX_SCORE, True),
        ("min_average", "Средний балл", 1, MAX_SCORE, False),
        ("max_absences", "Пропусков", 0, MAX_ABSENCES_LIMIT, False),
    )

    for name, label, low, high, required in fields:
        values[name], error = _whole(post, name, label, low, high, required)

        if error:
            errors[name] = error

    return values, errors


@staff_required
def constructor_rules(request):
    """Правила нагрузки: сколько часов в неделю и пар в день допустимо.

    Пустое поле — правила нет. Правила только предупреждают.
    """
    rule = LoadRule.current()
    errors = {}
    posted = None
    admission_rule = AdmissionRule.current()
    admission_errors = {}
    admission_posted = None

    if request.method == "POST" and request.POST.get("form") == "admission":
        admission_posted = request.POST
        values, admission_errors = _admission_values(admission_posted)

        if not admission_errors:
            admission_rule.pass_score = values["pass_score"]
            admission_rule.min_average = values["min_average"]
            admission_rule.max_absences = values["max_absences"]
            admission_rule.save()
            messages.success(request, "Правила допуска сохранены.")

            return redirect(reverse("constructor_rules"))
    elif request.method == "POST":
        posted = request.POST
        week, week_error = _limit(
            posted, "max_week_hours", "Часов в неделю", MAX_WEEK_HOURS_LIMIT
        )
        day, day_error = _limit(
            posted, "max_day_pairs", "Пар в день", MAX_DAY_PAIRS_LIMIT
        )

        if week_error:
            errors["max_week_hours"] = week_error

        if day_error:
            errors["max_day_pairs"] = day_error

        if not errors:
            rule.max_week_hours = week
            rule.max_day_pairs = day
            rule.save()
            messages.success(request, "Правила нагрузки сохранены.")

            return redirect(reverse("constructor_rules"))

    return render(request, "diary/constructor_rules.html", {
        "tab": "rules",
        "rule": rule,
        "errors": errors,
        "week_value": (
            posted.get("max_week_hours", "") if posted is not None
            else rule.max_week_hours or ""
        ),
        "day_value": (
            posted.get("max_day_pairs", "") if posted is not None
            else rule.max_day_pairs or ""
        ),
        "week_top": MAX_WEEK_HOURS_LIMIT,
        "day_top": MAX_DAY_PAIRS_LIMIT,
        "admission_errors": admission_errors,
        "pass_value": _shown(
            admission_posted, "pass_score", admission_rule.pass_score
        ),
        "average_value": _shown(
            admission_posted, "min_average", admission_rule.min_average
        ),
        "absences_value": _shown(
            admission_posted, "max_absences", admission_rule.max_absences
        ),
        "score_top": MAX_SCORE,
    })
