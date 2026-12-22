"""Страницы расписания: группа, день, преподаватели."""

from datetime import timedelta
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone

from ..access import (
    own_group_id,
    own_teacher_id,
)
from ..changes import (
    MOVE,
    REPLACE,
    current_slots,
    day_cancelled,
    load_changes,
    resolve_group_day,
    slot_halves,
    slot_is_free,
    split_slots,
    teacher_lessons,
)
from ..dates import (
    full_label,
    parse_date,
    short_label,
    week_days,
)
from ..duty import duty_for_weekday
from ..exams import events_by_day, exam_days
from ..exams import plates as exam_plates_of
from ..limits import (
    PAIR_NUMBERS,
)
from ..memos import can_write, monday_of, visible_memos
from ..models import (
    Day,
    Group,
    PairGroup,
    Shift,
    StudyHours,
    Teacher,
)
from ..modes import MODE_SCHEDULE, remember_mode, switch_on_schedule
from ..moves import click_window_error, window_days
from ..periods import periods_by_day, periods_for_groups, plates_of, veil_of
from ..replacements import candidates_for
from ..saturday import free_saturday, is_saturday, working_saturday
from ..versions import current_start, in_force
from ..weeks import (
    load_semesters,
    week_kind,
)
from .calendar_pages import (
    _holidays,
    _off_reason,
    _weekday_names,
)
from .common import (
    _int_param,
    _page_numbers,
)

# Сколько групп показывать на одной странице /groups/
GROUPS_PER_PAGE = 6


MAX_GROUP_SEARCH = 100


def _cells(pairs):
    """Что стоит в ячейках пар дня группы на этой неделе.

    Половинка другой недели (верх/низ) сюда не входит: если на этой неделе
    пар нет, суббота остаётся выходной, даже когда на соседней неделе
    она рабочая.
    """
    return [pair["lesson"] for pair in pairs]


def _open_change_form(params, schedule_days):
    """Форма переноса или замены, раскрытая под парой (режим правок).

    Открывается ссылкой кнопки пары: ?act=move|replace&slot=ДАТА&number=N.
    Возвращает описание формы или None, если ссылка не указывает на пару,
    которую можно изменить. В один момент открыта только одна форма.
    """
    act = params.get("act")

    if act not in ("move", "replace", "cancel", "pick"):
        return None

    slot_day = parse_date(params.get("slot"), None)
    number = _int_param(params.get("number"))

    if slot_day is None or number not in PAIR_NUMBERS:
        return None

    item = next(
        (day for day in schedule_days if day["date"] == slot_day), None
    )

    if item is None or not item["pairs"]:
        return None

    lesson = item["pairs"][number - 1]["lesson"]

    if not lesson or not lesson["editable"]:
        return None

    change = lesson["change"]
    replace = change is not None and change.change_type == REPLACE
    move = change is not None and change.change_type == MOVE

    # Значения: из адреса (после ошибки) или из действующей правки
    values = {
        "new_teacher": params.get("new_teacher") or (
            change.new_teacher_id if replace and change.new_teacher_id
            else ""
        ),
        "reason": params.get("reason") or (
            change.reason if change is not None and change.reason else ""
        ),
        "new_pair_name": params.get("new_pair_name") or (
            change.new_pair_name if replace and change.new_pair_name else ""
        ),
        "new_date": params.get("new_date") or (
            change.new_calendar.date.isoformat()
            if move and change.new_calendar_id else slot_day.isoformat()
        ),
        "new_number": params.get("new_number") or (
            change.new_pair_number
            if move and change.new_pair_number else number
        ),
    }

    teachers, tag, original_id = [], None, None

    if act == "replace":
        original_id = (
            change.pair.teacher_id if change is not None
            else lesson["teacher_id"]
        )
        # Заменить можно только преподавателем с тем же тегом (раунд 55)
        teachers = candidates_for(original_id).select_related(
            "teacher_tag"
        ).order_by("teacher_name", "teacher_id")
        tag = (
            Teacher.objects.select_related("teacher_tag")
            .filter(pk=original_id).first()
        )
        tag = tag.teacher_tag if tag else None

    return {
        "act": act,
        "tag": tag,
        "slot": slot_day.isoformat(),
        "slot_label": f"{item['name']} {item['label']}",
        "number": number,
        "subject": lesson["subject"],
        "teacher": lesson["teacher"],
        "values": values,
        "teachers": teachers,
        "original_teacher_id": original_id,
        "pair_numbers": PAIR_NUMBERS,
    }


def _edit_suffix(edit_mode, edit_form):
    """Хвост адреса для ссылок недели: режим правок и выбранная пара.

    В режиме «перенос кликом» выбранная пара остаётся при листании недель,
    иначе нельзя дотянуться до пустой ячейки в соседней неделе.
    """
    if not edit_mode:
        return ""

    suffix = "&edit=1"

    if edit_form is not None and edit_form["act"] == "pick":
        suffix += (
            f"&act=pick&slot={edit_form['slot']}&number={edit_form['number']}"
        )

    return suffix


def _mark_move_targets(schedule_days, edit_form, today):
    """Для режима «перенос кликом» помечает каждую ячейку недели.

    pair["target"]: "source" — выбранная пара, "free" — можно кликнуть,
    "busy" — занято (можно обменять, если пара из основного расписания),
    "locked" — вне окна или выходной; причина в pair["target_reason"].
    Занятость кабинета и преподавателя проверяется при клике: так страница
    не делает десятки запросов на каждую ячейку.
    """
    for day in schedule_days:
        window = click_window_error(day["date"], today)

        for pair in day["pairs"]:
            lesson = pair["lesson"]
            pair["target"] = "locked"
            pair["target_reason"] = ""
            pair["can_swap"] = False

            if (
                day["iso"] == edit_form["slot"]
                and pair["number"] == edit_form["number"]
            ):
                pair["target"] = "source"
            elif window:
                pair["target_reason"] = window
            elif slot_is_free(lesson):
                pair["target"] = "free"
            else:
                pair["target"] = "busy"
                pair["can_swap"] = bool(
                    lesson["editable"] and not lesson["status"]
                    and not pair["halves"]
                )


def _group_schedule_stats(group):
    """Небольшая сводка для администратора под расписанием группы."""
    slots = list(Day.objects.filter(
        group=group,
        valid_from=current_start(group.pk, timezone.localdate()),
    ).select_related("pair"))
    attached_ids = set(
        PairGroup.objects.filter(group=group).values_list("pair_id", flat=True)
    )
    used_ids = {day.pair_id for day in slots}

    return {
        "attached": len(attached_ids),
        "lessons": len(slots),
        "teachers": len({day.pair.teacher_id for day in slots}),
        "unused": len(attached_ids - used_ids),
    }


@login_required
def group_schedule(request, group_id):
    group = get_object_or_404(
        Group.objects.select_related(
            "shift",
            "group_course",
            "group_tag",
        ),
        pk=group_id
    )

    today = timezone.localdate()
    selected_date = parse_date(request.GET.get("date"), today)

    week = week_days(selected_date, _weekday_names())
    holidays = _holidays(week[0]["date"], week[-1]["date"])

    hours_by_pair = {
        hour.pair_number: hour
        for hour in StudyHours.objects.filter(shift=group.shift)
    }

    day_records = list(
        Day.objects.filter(group=group).select_related(
            "group",
            "pair",
            "pair__teacher",
        )
    )
    semesters = load_semesters()

    changes = load_changes(week[0]["date"], week[-1]["date"])

    period_days = periods_by_day(
        periods_for_groups([group], week[0]["date"], week[-1]["date"])[
            group.pk
        ],
        week[0]["date"],
        week[-1]["date"],
    )

    exams = events_by_day([group.pk], week[0]["date"], week[-1]["date"])
    schedule_days = []

    for item in week:
        off_reason = _off_reason(item["date"], holidays)
        day_periods = period_days.get(item["date"], [])
        day_exams = exam_plates_of(exams.get((group.pk, item["date"]), []))
        pairs = []

        if not off_reason and not day_exams:
            kind = week_kind(item["date"], semesters)
            records_today = [
                record for record in day_records
                if in_force(record, item["date"])
            ]
            slots = resolve_group_day(
                group.pk,
                item["date"],
                current_slots(records_today, item["id"], kind),
                changes,
            )
            halves = split_slots(records_today, item["id"])

            for pair_number in PAIR_NUMBERS:
                pairs.append({
                    "number": pair_number,
                    "time": hours_by_pair.get(pair_number),
                    "lesson": slots[pair_number],
                    "halves": (
                        slot_halves(
                            halves[pair_number], kind, slots[pair_number]
                        )
                        if pair_number in halves else None
                    ),
                })

        schedule_days.append({
            **item,
            "is_today": item["date"] == today,
            "off_reason": off_reason,
            "pairs": pairs,
            "free_saturday": free_saturday(
                item["date"], _cells(pairs)
            ) and not off_reason and not day_exams,
            "working_saturday": working_saturday(
                item["date"], _cells(pairs)
            ) and not off_reason and not day_exams,
            "cancelled": day_cancelled(pair["lesson"] for pair in pairs),
            "plates": plates_of(day_periods),
            "exam_plates": day_exams,
            "veil": None if off_reason else veil_of(day_periods),
        })

    # Записки недели лежат в субботней карточке
    memo_map = visible_memos(request.user, [group], week[0]["date"])

    for item in schedule_days:
        item["is_saturday"] = is_saturday(item["date"])

        if item["is_saturday"]:
            item["memos"] = memo_map[group.pk]
            item["new_memo_url"] = (
                reverse("memo_new") + "?" + urlencode({
                    "week": week[0]["date"].isoformat(), "group": group.pk,
                })
            )

    # Режим правок (отмена, замена, перенос) — только для администратора
    edit_mode = request.GET.get("edit") == "1" and request.user.is_staff
    edit_form = (
        _open_change_form(request.GET, schedule_days) if edit_mode else None
    )
    picking = edit_form is not None and edit_form["act"] == "pick"

    if picking:
        _mark_move_targets(schedule_days, edit_form, today)

    context = {
        "group": group,
        "group_stats": (
            _group_schedule_stats(group) if request.user.is_staff else None
        ),
        "schedule_days": schedule_days,
        "can_write_memo": can_write(request.user),
        "edit_mode": edit_mode,
        "edit_form": edit_form,
        "picking": picking,
        "pick_window_days": window_days(),
        "selected_date_iso": selected_date.isoformat(),
        "edit_suffix": _edit_suffix(edit_mode, edit_form),
        "edit_first": (
            "?" + _edit_suffix(edit_mode, edit_form)[1:] if edit_mode else ""
        ),
        "week_label": f"{week[0]['label']} – {week[-1]['label']}",
        "prev_week_iso": (
            selected_date - timedelta(days=7)
        ).isoformat(),
        "next_week_iso": (
            selected_date + timedelta(days=7)
        ).isoformat(),
        "mode_switch": switch_on_schedule(
            request.user, group, selected_date.isoformat()
        ),
    }

    response = render(
        request,
        "days.html",
        context
    )

    # Студент, открывший расписание своей группы, в следующий раз попадёт
    # по «Моё расписание» сюда же
    if own_group_id(request.user) == group.pk:
        remember_mode(request, response, MODE_SCHEDULE)

    return response


@login_required
def daily_schedule(request):
    today = timezone.localdate()
    selected_date = parse_date(request.GET.get("date"), today)

    week = week_days(selected_date, _weekday_names())
    holidays = _holidays(week[0]["date"], week[-1]["date"])
    day_off = _off_reason(selected_date, holidays)

    for item in week:
        item["is_selected"] = item["date"] == selected_date
        item["is_today"] = item["date"] == today
        item["is_off"] = bool(_off_reason(item["date"], holidays))

    # Поиск ?q=: по названию группы или по ФИО куратора (на сервере, потому
    # что группы разбиты на страницы и на странице видна лишь часть из них)
    query = " ".join(request.GET.get("q", "").split())[:MAX_GROUP_SEARCH]
    found = Group.objects.select_related(
        "shift",
        "group_course",
        "group_curator",
        "group_tag",
    )

    if query:
        found = found.filter(
            Q(group_name__icontains=query)
            | Q(group_curator__teacher_name__icontains=query)
        )

    # Пагинация: на странице GROUPS_PER_PAGE групп
    paginator = Paginator(
        found.order_by("group_name", "group_id"),
        GROUPS_PER_PAGE,
    )
    page_obj = paginator.get_page(request.GET.get("page"))

    page_numbers = _page_numbers(paginator, page_obj)

    schedule_groups = []

    if not day_off:
        groups = list(page_obj.object_list)

        hours_by_slot = {
            (hour.shift_id, hour.pair_number): hour
            for hour in StudyHours.objects.filter(
                shift_id__in={group.shift_id for group in groups}
            )
        }

        day_records = list(
            Day.objects.filter(
                weekday_id=selected_date.isoweekday(),
                group__in=groups,
            ).select_related(
                "group",
                "pair",
                "pair__teacher",
            )
        )
        kind = week_kind(selected_date)

        changes = load_changes(selected_date, selected_date)
        period_map = periods_for_groups(groups, selected_date, selected_date)
        exam_map = events_by_day(
            [group.pk for group in groups], selected_date, selected_date
        )

        for group in groups:
            pairs = []
            day_periods = period_map[group.pk]
            day_exams = exam_plates_of(exam_map.get((group.pk, selected_date), []))
            group_records = [
                record for record in day_records
                if record.group_id == group.pk
                and in_force(record, selected_date)
            ]
            weekday_id = selected_date.isoweekday()

            slots = resolve_group_day(
                group.pk,
                selected_date,
                current_slots(group_records, weekday_id, kind),
                changes,
            )
            halves = split_slots(group_records, weekday_id)

            for pair_number in ([] if day_exams else PAIR_NUMBERS):
                pairs.append({
                    "number": pair_number,
                    "time": hours_by_slot.get(
                        (group.shift_id, pair_number)
                    ),
                    "lesson": slots[pair_number],
                    "halves": (
                        slot_halves(
                            halves[pair_number], kind, slots[pair_number]
                        )
                        if pair_number in halves else None
                    ),
                })

            schedule_groups.append({
                "group": group,
                "pairs": pairs,
                "free_saturday": (
                    free_saturday(selected_date, _cells(pairs))
                    and not day_exams
                ),
                "working_saturday": (
                    working_saturday(selected_date, _cells(pairs))
                    and not day_exams
                ),
                "cancelled": day_cancelled(
                    pair["lesson"] for pair in pairs
                ),
                "plates": plates_of(day_periods),
                "exam_plates": day_exams,
                "veil": veil_of(day_periods),
            })

    if is_saturday(selected_date) and schedule_groups:
        memo_map = visible_memos(
            request.user, [item["group"] for item in schedule_groups],
            monday_of(selected_date),
        )

        for item in schedule_groups:
            item["is_saturday"] = True
            item["memos"] = memo_map[item["group"].pk]

    context = {
        "week_tabs": week,
        "selected_date_iso": selected_date.isoformat(),
        "selected_label": full_label(selected_date),
        "is_today_selected": selected_date == today,
        "prev_week_iso": (
            selected_date - timedelta(days=7)
        ).isoformat(),
        "next_week_iso": (
            selected_date + timedelta(days=7)
        ).isoformat(),
        "day_off": day_off,
        "duty": [] if day_off else duty_for_weekday(selected_date.isoweekday()),
        "schedule_groups": schedule_groups,
        "page_obj": page_obj,
        "page_numbers": page_numbers,
        "q": query,
        "found_count": paginator.count,
    }

    return render(
        request,
        "groups.html",
        context,
    )


def _teachers_url(**params):
    query = {
        key: value
        for key, value in params.items()
        if value not in (None, "")
    }
    base = reverse("teachers")

    return f"{base}?{urlencode(query)}" if query else base


@login_required
def teachers_schedule(request):
    today = timezone.localdate()

    # Выбранная дата (по умолчанию — сегодня); показывается её неделя
    requested_date = parse_date(request.GET.get("date"), None)
    selected_date = requested_date or today

    # Преподаватели и смены для фильтров
    teachers = list(
        Teacher.objects.select_related(
            "teacher_tag",
        ).order_by("teacher_name", "teacher_id")
    )
    shifts = list(
        Shift.objects.order_by("shift_id")
    )

    # Выбранный преподаватель
    selected_teacher_id = _int_param(request.GET.get("teacher"))

    teacher_ids = {teacher.pk for teacher in teachers}

    if selected_teacher_id not in teacher_ids:
        own_id = own_teacher_id(request.user)

        if own_id in teacher_ids:
            selected_teacher_id = own_id
        else:
            selected_teacher_id = (
                teachers[0].pk if teachers else None
            )

    selected_teacher = next(
        (
            teacher
            for teacher in teachers
            if teacher.pk == selected_teacher_id
        ),
        None,
    )

    # Выбранная смена
    selected_shift_id = _int_param(request.GET.get("shift"))

    shift_ids = {shift.pk for shift in shifts}

    if selected_shift_id not in shift_ids:
        selected_shift_id = None

    selected_shift = next(
        (
            shift
            for shift in shifts
            if shift.pk == selected_shift_id
        ),
        None,
    )

    # Дни, которые нужно показать
    week = week_days(selected_date, _weekday_names())
    holidays = _holidays(week[0]["date"], week[-1]["date"])

    schedule_days = [
        {
            **item,
            "is_today": item["date"] == today,
            "off_reason": _off_reason(item["date"], holidays),
            "shift_label": "",
            "pairs": [
                {
                    "number": pair_number,
                    "lessons": [],
                }
                for pair_number in PAIR_NUMBERS
            ],
        }
        for item in week
    ]

    # Время занятий: номер пары + смена
    hours_by_slot = {
        (hour.shift_id, hour.pair_number): hour
        for hour in StudyHours.objects.all()
    }

    working_ids = {
        day["id"] for day in schedule_days
        if not day["off_reason"]
    }

    # Получаем занятия выбранного преподавателя с учётом разовых правок
    if selected_teacher is not None and working_ids:
        days_query = (
            Day.objects
            .filter(
                weekday_id__in=working_ids,
                pair__teacher_id=selected_teacher.pk,
            )
            .select_related(
                "group",
                "group__shift",
                "pair",
                "pair__teacher",
            )
        )

        # При необходимости ограничиваем одной сменой
        if selected_shift_id is not None:
            days_query = days_query.filter(
                group__shift_id=selected_shift_id
            )

        working_dates = [
            day["date"] for day in schedule_days
            if not day["off_reason"]
        ]

        lessons_by_date = teacher_lessons(
            selected_teacher.pk,
            working_dates,
            list(days_query),
            load_changes(week[0]["date"], week[-1]["date"]),
        )

        # В день экзаменационного события у группы обычных пар нет
        off_exam = exam_days(
            {lesson["group"].pk for items in lessons_by_date.values()
             for lesson in items},
            week[0]["date"], week[-1]["date"],
        )

        for date_key, items in lessons_by_date.items():
            lessons_by_date[date_key] = [
                lesson for lesson in items
                if (lesson["group"].pk, date_key) not in off_exam
            ]

        for day_data in schedule_days:
            lessons = lessons_by_date.get(day_data["date"], [])

            lessons.sort(key=lambda lesson: (
                lesson["number"],
                lesson["group"].shift_id,
                lesson["group"].group_name,
            ))

            for lesson in lessons:
                number = lesson["number"]
                group = lesson["group"]

                # Показываем только номера пар, которые есть в расписании
                if number not in PAIR_NUMBERS:
                    continue

                if (
                    selected_shift_id is not None
                    and group.shift_id != selected_shift_id
                ):
                    continue

                day_data["pairs"][number - 1]["lessons"].append({
                    **lesson,
                    "time": hours_by_slot.get(
                        (group.shift_id, number)
                    ),
                    "shift": group.shift,
                })

    for day in schedule_days:
        cells = [pair["lessons"] for pair in day["pairs"]]
        day["free_saturday"] = (
            not day["off_reason"] and free_saturday(day["date"], cells)
        )
        day["working_saturday"] = (
            not day["off_reason"] and working_saturday(day["date"], cells)
        )

    # Пары групп, у которых в этот день период скрывает занятия, бледнеют
    shown = {
        lesson["group"].pk: lesson["group"]
        for day in schedule_days
        for pair in day["pairs"]
        for lesson in pair["lessons"]
    }

    if shown:
        period_map = periods_for_groups(
            shown.values(), week[0]["date"], week[-1]["date"]
        )

        for day in schedule_days:
            for pair in day["pairs"]:
                for lesson in pair["lessons"]:
                    veil = veil_of([
                        period
                        for period in period_map[lesson["group"].pk]
                        if period.start_date <= day["date"] <= period.end_date
                    ])
                    lesson["pale"] = veil["label"] if veil else ""

    # Подпись смены в заголовке каждого дня
    for day in schedule_days:
        used = sorted({
            lesson["shift"].shift_id
            for pair in day["pairs"]
            for lesson in pair["lessons"]
        })

        if selected_shift is not None:
            day["shift_label"] = f"{selected_shift.shift_id} смена"
        elif used:
            day["shift_label"] = (
                ", ".join(str(number) for number in used) + " смена"
            )

    # Ссылки навигации сохраняют выбранных преподавателя и смену
    common = {
        "teacher": selected_teacher_id,
        "shift": selected_shift_id,
    }

    # Кнопки смен: «Все смены» и по одной на каждую смену. Меняется только
    # показанная неделя, список преподавателей остаётся тем же.
    date_value = requested_date.isoformat() if requested_date else ""

    shift_links = [
        {
            "label": "Все смены",
            "url": _teachers_url(
                teacher=selected_teacher_id,
                date=date_value,
            ),
            "selected": selected_shift_id is None,
        }
    ] + [
        {
            "label": f"{shift.shift_id} смена",
            "url": _teachers_url(
                teacher=selected_teacher_id,
                date=date_value,
                shift=shift.shift_id,
            ),
            "selected": shift.shift_id == selected_shift_id,
        }
        for shift in shifts
    ]

    context = {
        "teachers": teachers,
        "shifts": shifts,
        "selected_teacher": selected_teacher,
        "selected_teacher_id": selected_teacher_id,
        "selected_shift": selected_shift,
        "selected_shift_id": selected_shift_id,
        "shift_links": shift_links,
        "schedule_days": schedule_days,
        "date_param": (
            requested_date.isoformat() if requested_date else ""
        ),
        "week_label": f"{week[0]['label']} – {week[-1]['label']}",
        "prev_url": _teachers_url(
            **common,
            date=(selected_date - timedelta(days=7)).isoformat(),
        ),
        "next_url": _teachers_url(
            **common,
            date=(selected_date + timedelta(days=7)).isoformat(),
        ),
        "today_url": _teachers_url(**common),
        "can_see_load": can_see_load(request.user),
        "load_url": _load_url(
            date=requested_date.isoformat() if requested_date else "",
            shift=selected_shift_id,
        ),
    }

    return render(
        request,
        "teachers.html",
        context,
    )


def can_see_load(user):
    """Нагрузку видят администратор (всю) и преподаватель (свою)."""
    return bool(user.is_authenticated and (
        user.is_staff or own_teacher_id(user)
    ))


def _load_url(**params):
    query = {
        key: value for key, value in params.items() if value not in (None, "")
    }
    base = reverse("teachers_load")

    return f"{base}?{urlencode(query)}" if query else base


@login_required
def teachers_load(request):
    """Нагрузка преподавателей в часах: неделя и семестр (раунд 71).

    Считается по настоящим занятиям: отмены не в счёт, часы замены идут
    заменившему, дни практики и подобных периодов не считаются. Правила
    нагрузки (Конструктор → Правила) дают предупреждения. Администратор
    видит всех, преподаватель — только свою строку.
    """
    from diary import workload
    from diary.models import LoadRule
    from diary.student_journal import current_semester

    if not can_see_load(request.user):
        raise PermissionDenied

    today = timezone.localdate()
    requested = parse_date(request.GET.get("date"), None)
    selected = requested or today
    date_value = requested.isoformat() if requested else ""

    teachers = list(
        Teacher.objects.select_related("teacher_tag").order_by(
            "teacher_name", "teacher_id"
        )
    )

    if not request.user.is_staff:
        own_id = own_teacher_id(request.user)
        teachers = [item for item in teachers if item.pk == own_id]

    shifts = list(Shift.objects.order_by("shift_id"))
    shift_id = _int_param(request.GET.get("shift"))

    if shift_id not in {shift.pk for shift in shifts}:
        shift_id = None

    rule = LoadRule.current()
    semester = current_semester(selected)

    week = workload.week_stats(selected, shift_id)
    semester_data = (
        workload.semester_stats(semester, shift_id) if semester else {}
    )

    # Предупреждения всегда считаются по всей нагрузке, смена на них не влияет
    full_week = (
        week if shift_id is None else workload.week_stats(selected)
    )
    warnings = {
        teacher_id: workload.rule_warnings(stat, rule)
        for teacher_id, stat in full_week.items()
    }

    rows = workload.table_rows(teachers, week, semester_data, warnings)
    first, last = workload.week_bounds(selected)

    shift_links = [
        {
            "label": "Все смены",
            "url": _load_url(date=date_value),
            "selected": shift_id is None,
        }
    ] + [
        {
            "label": f"{shift.shift_id} смена",
            "url": _load_url(date=date_value, shift=shift.shift_id),
            "selected": shift.shift_id == shift_id,
        }
        for shift in shifts
    ]

    return render(request, "teachers_load.html", {
        "rows": rows,
        "totals": workload.totals(rows),
        "rule": rule,
        "semester": semester,
        "week_label": f"{short_label(first)} – {short_label(last)}",
        "shift_links": shift_links,
        "selected_shift_id": shift_id,
        "is_admin": request.user.is_staff,
        "can_see_load": True,
        "prev_url": _load_url(
            date=(selected - timedelta(days=7)).isoformat(), shift=shift_id
        ),
        "next_url": _load_url(
            date=(selected + timedelta(days=7)).isoformat(), shift=shift_id
        ),
        "today_url": _load_url(shift=shift_id),
        "load_mode": True,
        "schedule_url": _teachers_url(date=date_value, shift=shift_id),
        "hours_per_pair": workload.HOURS_PER_PAIR,
    })
