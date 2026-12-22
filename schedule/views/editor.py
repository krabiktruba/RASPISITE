"""Редактор недельного расписания группы."""

from datetime import date, timedelta

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from ..dates import (
    WEEKDAY_NAMES,
    parse_date,
)
from ..limits import (
    FIRST_PAIR,
    LAST_PAIR,
    PAIR_NUMBERS,
    ROOM_MAX,
)
from ..models import (
    SCHEDULE_FROM,
    Day,
    Group,
    Pair,
    PairGroup,
    StudyHours,
    Weekday,
)
from ..rooms import clean_room, conflict_text, group_room_conflict, room_key
from ..versions import (
    create_version,
    current_start,
    delete_version,
    end_after_weeks,
    list_versions,
    overlap_q,
    range_text,
    set_range,
)
from ..weeks import (
    MAX_SPLIT_CELLS_PER_DAY,
    WEEK_EVERY,
    WEEK_LABELS,
    WEEK_LOWER,
    WEEK_UPPER,
    split_limit_text,
)
from ..weeks import (
    compatible as weeks_compatible,
)
from .calendar_pages import (
    _weekday_names,
)
from .common import (
    _int_param,
    staff_required,
)


def _state_of(weeks):
    """Состояние ячейки редактора по записям слота."""
    if WEEK_EVERY in weeks:
        day = weeks[WEEK_EVERY]
        return {
            "split": False, "p1": day.pair_id, "r1": day.room,
            "p2": None, "r2": "",
        }

    upper = weeks.get(WEEK_UPPER)
    lower = weeks.get(WEEK_LOWER)

    return {
        "split": bool(upper or lower),
        "p1": upper.pair_id if upper else None,
        "r1": upper.room if upper else "",
        "p2": lower.pair_id if lower else None,
        "r2": lower.room if lower else "",
    }


class _GroupEditor:
    """Данные и разбор формы редактора расписания одной группы.

    Один объект живёт на один запрос: __init__ читает базу, read_form()
    разбирает POST, save() записывает, context() готовит страницу.
    """

    def __init__(self, group, start=SCHEDULE_FROM, end=None):
        self.group = group
        # Версия расписания, которую правим (см. schedule/versions.py)
        self.start = start
        self.end = end

        # Таблица Weekday должна содержать шесть учебных дней
        for number in range(1, 7):
            Weekday.objects.get_or_create(
                weekday_id=number,
                defaults={"weekday_name": WEEKDAY_NAMES[number]},
            )

        self.names = _weekday_names()
        self.existing = self._load_existing()
        self._load_pairs()
        self.hours = {
            hour.pair_number: hour
            for hour in StudyHours.objects.filter(shift=group.shift)
        }
        self.states = {
            (weekday_id, number): _state_of(
                self.existing.get((weekday_id, number), {})
            )
            for weekday_id in range(1, 7)
            for number in PAIR_NUMBERS
        }
        self.group_room = group.room
        self.errors = []
        self.warnings = []
        self.load_warnings = []
        self.wanted = {}

    def _load_existing(self):
        """(день, номер) → {неделя: Day}: у слота либо одна пара «каждую
        неделю», либо верхняя и/или нижняя."""
        existing = {}

        for day in Day.objects.filter(
            group=self.group,
            valid_from=self.start,
            weekday_id__in=range(1, 7),
            pair_number__range=(FIRST_PAIR, LAST_PAIR),
        ):
            existing.setdefault(
                (day.weekday_id, day.pair_number), {}
            )[day.week] = day

        return existing

    def _load_pairs(self):
        existing_ids = {
            day.pair_id
            for weeks in self.existing.values()
            for day in weeks.values()
        }

        # В расписание ставятся только пары, привязанные к группе. Уже
        # стоящая в расписании пара остаётся в списке, даже если её отвязали,
        # чтобы сохранение не стирало её молча
        self.pairs = list(
            Pair.objects.filter(
                Q(groups=self.group) | Q(pk__in=existing_ids)
            ).select_related("teacher").order_by(
                "pair_name", "pair_id"
            ).distinct()
        )
        self.pair_by_id = {pair.pk: pair for pair in self.pairs}
        self.attached_ids = set(
            PairGroup.objects.filter(group=self.group).values_list(
                "pair_id", flat=True
            )
        )

        for pair in self.pairs:
            pair.attached = pair.pk in self.attached_ids

    def weekday_name(self, weekday_id):
        return self.names.get(weekday_id, WEEKDAY_NAMES[weekday_id])

    def slot_name(self, weekday_id, number):
        return f"{self.weekday_name(weekday_id)}, пара {number}"

    # ---- разбор формы -------------------------------------------------

    def _read_pair(self, slot, raw):
        """Номер пары из поля формы; None — пусто или недопустимо."""
        raw = (raw or "").strip()

        if not raw:
            return None

        pair_id = _int_param(raw)

        if pair_id not in self.pair_by_id:
            self.errors.append(
                f"{self.slot_name(*slot)}: выбрана недопустимая пара."
            )
            return None

        return pair_id

    def _read_room(self, slot, raw):
        text = " ".join((raw or "").split())

        try:
            return text, clean_room(raw or "")
        except ValidationError as error:
            self.errors.append(
                f"{self.slot_name(*slot)}: " + error.messages[0]
            )
            return text, ""

    def _read_group_room(self, post):
        """Кабинет группы: общий для всех её пар, исключения ниже.
        Нет поля в запросе (старая форма) — кабинет не трогаем."""
        group = self.group
        raw_room = post.get("group_room", group.room)
        self.group_room = " ".join(raw_room.split())

        try:
            self.group_room = clean_room(raw_room)
        except ValidationError as error:
            self.errors.append(error.messages[0])
        else:
            other = group_room_conflict(
                self.group_room, group.shift_id, group.pk
            )

            if other is not None:
                self.errors.append(conflict_text(self.group_room, other))

    def _read_cell(self, post, slot):
        """Одна ячейка формы → ячейка состояния и «желаемое» по неделям."""
        weekday_id, number = slot
        old = self.states[slot]
        key = f"{weekday_id}_{number}"

        # Полей второй пары нет (старая форма) — прежнее состояние
        split_raw = post.get(f"split_{key}")
        split = old["split"] if split_raw is None else split_raw == "1"

        p1 = self._read_pair(slot, post.get(f"cell_{key}", ""))
        shown1, room1 = self._read_room(
            slot, post.get(f"room_{key}", old["r1"])
        )
        p2, shown2, room2 = old["p2"], old["r2"], old["r2"]

        if split_raw is not None or f"cell2_{key}" in post:
            p2 = self._read_pair(slot, post.get(f"cell2_{key}", ""))
            shown2, room2 = self._read_room(
                slot, post.get(f"room2_{key}", "")
            )

        if not split:
            # Обычная ячейка: вторая пара и её кабинет не сохраняются
            p2, shown2, room2 = None, "", ""
        elif p1 is not None and p1 == p2:
            self.errors.append(
                f"{self.slot_name(*slot)}: две пары в одной ячейке должны "
                f"отличаться — для одинаковой оставьте обычную ячейку."
            )

        self.states[slot] = {
            "split": split, "p1": p1, "r1": shown1,
            "p2": p2, "r2": shown2,
        }

        if split:
            return {WEEK_UPPER: (p1, room1), WEEK_LOWER: (p2, room2)}

        return {WEEK_EVERY: (p1, room1)}

    def _check_split_limits(self):
        """Не больше одной ячейки «верх/низ» в день. Уже сохранённые лишние
        ячейки (до появления правила) не мешают сохранять остальное: ошибка
        только если разделённых ячеек стало больше, чем было."""
        for weekday_id in range(1, 7):
            split_now = sorted(
                number for (day_id, number), weeks in self.wanted.items()
                if day_id == weekday_id and WEEK_UPPER in weeks
                and any(pair_id is not None for pair_id, _r in weeks.values())
            )
            split_before = sum(
                1 for (day_id, _number), weeks in self.existing.items()
                if day_id == weekday_id and (WEEK_UPPER in weeks
                                             or WEEK_LOWER in weeks)
            )

            if len(split_now) > max(MAX_SPLIT_CELLS_PER_DAY, split_before):
                self.errors.append(split_limit_text(
                    self.weekday_name(weekday_id), split_now,
                ))

    def _teacher_warnings(self):
        """Преподаватель у двух групп в одно время — предупреждение: пара
        может быть общей (лекция для нескольких групп), поэтому сохранять
        можно."""
        teacher_ids = {
            self.pair_by_id[pair_id].teacher_id
            for weeks in self.wanted.values()
            for pair_id, _room in weeks.values()
            if pair_id is not None
        }

        busy = {}

        if teacher_ids:
            others = Day.objects.exclude(group=self.group).filter(
                overlap_q(self.start, self.end or date.max),
                pair__teacher_id__in=teacher_ids,
                weekday_id__in=range(1, 7),
            ).select_related("group", "pair")

            for other in others:
                key = (
                    other.weekday_id,
                    other.pair_number,
                    other.pair.teacher_id,
                )
                busy.setdefault(key, []).append(other)

        for (weekday_id, number), weeks in self.wanted.items():
            for week, (pair_id, _room) in weeks.items():
                if pair_id is None:
                    continue

                pair = self.pair_by_id[pair_id]
                names_busy = sorted({
                    other.group.group_name
                    for other in busy.get(
                        (weekday_id, number, pair.teacher_id), []
                    )
                    if weeks_compatible(week, other.week)
                })

                if names_busy:
                    suffix = (
                        f" ({WEEK_LABELS[week]} неделя)" if week else ""
                    )
                    self.warnings.append(
                        f"{self.slot_name(weekday_id, number)}{suffix}: "
                        f"{pair.teacher.teacher_name} в это же время ведёт "
                        f"занятие у группы {', '.join(names_busy)}."
                    )

    def _load_warnings(self):
        """Предел нагрузки (Конструктор → Правила): предупреждение, если у
        преподавателей из этой сетки по шаблону получается больше. Только
        предупреждение: сохранять можно."""
        from diary.models import LoadRule
        from diary.workload import template_warnings

        rule = LoadRule.current()

        if rule.is_empty:
            return

        names = {}
        entries = []

        for (weekday_id, number), weeks in self.wanted.items():
            for week, (pair_id, _room) in weeks.items():
                if pair_id is None:
                    continue

                pair = self.pair_by_id[pair_id]
                names[pair.teacher_id] = pair.teacher.teacher_name
                entries.append((pair.teacher_id, weekday_id, number, week))

        if not names:
            return

        others = Day.objects.exclude(group=self.group).filter(
            overlap_q(self.start, self.end or date.max),
            pair__teacher_id__in=names,
            weekday_id__in=range(1, 7),
        ).values_list("pair__teacher_id", "weekday_id", "pair_number", "week")

        entries.extend(others)
        self.load_warnings = template_warnings(rule, names, entries)

    def read_form(self, post):
        """Разобрать POST: заполняет errors, warnings, states и wanted."""
        self._read_group_room(post)

        # Что хочет администратор: {слот: {неделя: (пара, кабинет)}}
        self.wanted = {}

        for weekday_id in range(1, 7):
            for number in PAIR_NUMBERS:
                slot = (weekday_id, number)
                self.wanted[slot] = self._read_cell(post, slot)

        self._check_split_limits()
        self._teacher_warnings()
        self._load_warnings()

    # ---- запись -------------------------------------------------------

    def _save_slot(self, slot, weeks):
        current = self.existing.get(slot, {})

        # Сначала удаляем лишнее, потом пишем: так не столкнёмся
        # с уникальностью слота
        for week, day in current.items():
            if weeks.get(week, (None, ""))[0] is None:
                day.delete()

        for week, (pair_id, room) in weeks.items():
            if pair_id is None:
                continue

            # Такой же кабинет, как у группы, исключением не считается
            if room_key(room) == room_key(self.group_room):
                room = ""

            day = current.get(week)

            if day is None:
                Day.objects.create(
                    group=self.group,
                    weekday_id=slot[0],
                    pair_number=slot[1],
                    pair_id=pair_id,
                    room=room,
                    week=week,
                    valid_from=self.start,
                    valid_to=self.end,
                )
            elif day.pair_id != pair_id or day.room != room:
                day.pair_id = pair_id
                day.room = room
                day.save(update_fields=["pair", "room"])

    def save(self):
        """Записать разобранное в одной транзакции. True — получилось."""
        try:
            with transaction.atomic():
                if self.group_room != self.group.room:
                    self.group.room = self.group_room
                    self.group.save(update_fields=["room"])

                for slot, weeks in self.wanted.items():
                    self._save_slot(slot, weeks)

        except DatabaseError as exc:
            self.errors.append(f"Не удалось сохранить расписание: {exc}")
            return False

        return True

    # ---- страница -----------------------------------------------------

    def _edit_days(self):
        return [
            {
                "id": weekday_id,
                "name": self.weekday_name(weekday_id),
                "rows": [
                    self._edit_row(weekday_id, number)
                    for number in PAIR_NUMBERS
                ],
            }
            for weekday_id in range(1, 7)
        ]

    def _edit_row(self, weekday_id, number):
        state = self.states[(weekday_id, number)]

        return {
            "number": number,
            "field": f"cell_{weekday_id}_{number}",
            "field2": f"cell2_{weekday_id}_{number}",
            "split_field": f"split_{weekday_id}_{number}",
            "time": self.hours.get(number),
            "selected": state["p1"],
            "selected2": state["p2"],
            "split": state["split"],
            "room_field": f"room_{weekday_id}_{number}",
            "room_field2": f"room2_{weekday_id}_{number}",
            "room": state["r1"],
            "room2": state["r2"],
        }

    def context(self):
        return {
            "group": self.group,
            "edit_days": self._edit_days(),
            "group_room": self.group_room,
            "room_max": ROOM_MAX,
            "pair_options": self.pairs,
            "attached_count": len(self.attached_ids),
            "errors": self.errors,
            **_versions_context(self.group, self.start, self.end),
        }


MAX_VERSION_WEEKS = 120


def _edit_url(group_id, start):
    """Адрес редактора с выбранной версией (начало версии в ?from=)."""
    return f"{reverse('group_edit', args=[group_id])}?from={start.isoformat()}"


def _versions_context(group, start, end):
    """Данные панели «Версии расписания» над редактором."""
    today = timezone.localdate()
    versions = list_versions(group.pk)
    chips = [
        {
            "url": _edit_url(group.pk, item["start"]),
            "label": range_text(item["start"], item["end"]),
            "count": item["count"],
            "selected": item["start"] == start,
            "now": item["start"] <= today
            and (item["end"] is None or item["end"] >= today),
        }
        for item in versions
    ]
    following = end + timedelta(days=1) if end else None

    return {
        "version_chips": chips,
        "version_start": start,
        "version_start_iso": start.isoformat(),
        "version_start_value": (
            "" if start == SCHEDULE_FROM else start.isoformat()
        ),
        "version_end_value": end.isoformat() if end else "",
        "version_label": range_text(start, end),
        "version_legacy": start == SCHEDULE_FROM and end is None,
        "version_count": len(versions),
        "version_next_start": (following or today).isoformat(),
    }


def _selected_version(group, raw):
    """Версия для редактора: из ?from=, иначе действующая сегодня.
    Возвращает (начало, конец)."""
    versions = list_versions(group.pk)
    start = parse_date(raw, None)

    if start is None or not any(item["start"] == start for item in versions):
        start = current_start(group.pk, timezone.localdate())

    end = next(
        (item["end"] for item in versions if item["start"] == start), None
    )

    return start, end


@staff_required
def group_edit(request, group_id):
    group = get_object_or_404(
        Group.objects.select_related("shift", "group_course"),
        pk=group_id,
    )
    start, end = _selected_version(group, request.GET.get("from"))
    editor = _GroupEditor(group, start, end)

    if request.method == "POST":
        editor.read_form(request.POST)

        if not editor.errors and editor.save():
            messages.success(request, "Расписание группы сохранено.")

            for warning in editor.warnings:
                messages.warning(
                    request, f"Совпадение у преподавателя. {warning}"
                )

            for warning in editor.load_warnings:
                messages.warning(request, f"Нагрузка. {warning}")

            return redirect(_edit_url(group.pk, start))

    return render(request, "group_edit.html", editor.context())


def _date_field(post, name):
    """Дата из поля формы; None — пусто или не дата."""
    return parse_date((post.get(name) or "").strip(), None)


@staff_required
def group_versions(request, group_id):
    """Действия над версиями расписания: создать, сменить срок, удалить."""
    group = get_object_or_404(Group, pk=group_id)
    start, _end = _selected_version(group, request.POST.get("from"))

    if request.method != "POST":
        return redirect(_edit_url(group.pk, start))

    action = request.POST.get("action")
    target = start
    done, text = False, "Неизвестное действие."

    if action == "create":
        new_start = _date_field(request.POST, "start")
        weeks = _int_param(request.POST.get("weeks", ""))
        new_end = _date_field(request.POST, "end")

        if new_start is None:
            text = "Укажи дату начала новой версии."
        elif weeks is not None and not 1 <= weeks <= MAX_VERSION_WEEKS:
            text = f"Число недель — от 1 до {MAX_VERSION_WEEKS}."
        else:
            if weeks:
                new_end = end_after_weeks(new_start, weeks)

            done, text = create_version(group.pk, start, new_start, new_end)
            target = new_start if done else start

    elif action == "range":
        new_start = _date_field(request.POST, "start")

        if new_start is None and not (request.POST.get("start") or "").strip():
            new_start = SCHEDULE_FROM

        if new_start is None:
            text = "Дата начала — не дата."
        else:
            new_end = _date_field(request.POST, "end")
            done, text = set_range(group.pk, start, new_start, new_end)
            target = new_start if done else start

    elif action == "delete":
        done, text = delete_version(group.pk, start)
        target = current_start(group.pk, timezone.localdate())

    (messages.success if done else messages.error)(request, text)

    return redirect(_edit_url(group.pk, target))
