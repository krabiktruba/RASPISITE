"""Журнал действий: кто, когда и что изменил (раунд 49).

Как это устроено
- ActionLogMiddleware запоминает текущий запрос. Пока запрос идёт, любое
  добавление, изменение или удаление записей из списка ниже (SPECS)
  попадает в журнал от имени вошедшего пользователя.
- Изменения вне запроса (консоль, тесты, команды) не пишутся: некому
  приписать. Чтобы всё же записать от чьего-то имени, оберните код в
  `with acting_as(user):`.
- Чтобы новая модель появилась в журнале, достаточно добавить для неё
  Spec в SPECS: раздел, название, поля для сравнения, группа и дата.
- Каскадное удаление (удалили группу — вместе с ней её пары) пишется одной
  строкой про группу, а не сотней строк про каждую пару.
- Одно действие пишет не больше MAX_PER_REQUEST строк (импорт CSV): остальное
  сворачивается в одну строку «ещё N записей».
- Ошибка записи в журнал не ломает действие человека: она уходит в лог
  сервера, а сама правка выполняется.
- Пароли в журнал не попадают: пишется только «изменён».
"""

import logging
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, time, timedelta
from functools import wraps

from django.contrib.auth import get_user_model
from django.db import DatabaseError, transaction
from django.db.models.query import QuerySet
from django.db.models.signals import (
    m2m_changed,
    post_delete,
    post_save,
    pre_save,
)
from django.utils import timezone

from .changes import CANCEL, MOVE, REPLACE
from .models import (
    EXAM_KIND_CHOICES,
    LOG_ACTION_CHOICES,
    LOG_AREA_ACCOUNTS,
    LOG_AREA_CALENDAR,
    LOG_AREA_CHANGES,
    LOG_AREA_DIARY,
    LOG_AREA_PEOPLE,
    LOG_AREA_REFERENCE,
    LOG_AREA_SCHEDULE,
    LOG_AREA_SYSTEM,
    LOG_CREATE,
    LOG_DELETE,
    LOG_OTHER,
    LOG_UPDATE,
    MEMO_SCOPE_CHOICES,
    PERIOD_EFFECT_CHOICES,
    AcademicYear,
    ActionLog,
    BreakHours,
    Calendar,
    Day,
    Duty,
    ExamEvent,
    Group,
    GroupTag,
    Memo,
    Pair,
    PairGroup,
    Period,
    Practice,
    PracticeAssignment,
    PracticeCompany,
    PracticeReport,
    Profile,
    ScheduleChange,
    Semester,
    StudyHours,
    Teacher,
    TeacherTag,
)
from .weeks import WEEK_LABELS

logger = logging.getLogger(__name__)

User = get_user_model()

# Сколько лет хранится журнал (решение владельца сайта)
KEEP_DAYS = 730

# Не больше строк журнала от одного действия (например, от импорта CSV)
MAX_PER_REQUEST = 300

CHANGE_LABELS = {CANCEL: "отмена", MOVE: "перенос", REPLACE: "замена"}

ACTION_LABELS = dict(LOG_ACTION_CHOICES)

# Значения этих полей в журнал не попадают, только факт «задан/изменён»
SECRET_FIELDS = {"password"}

_request = ContextVar("actionlog_request", default=None)
_actor = ContextVar("actionlog_actor", default=None)
_budget = ContextVar("actionlog_budget", default=None)


# ---------------------------------------------------------------------
# Кто действует
# ---------------------------------------------------------------------

def current_actor():
    """Вошедший пользователь, от имени которого идёт действие, или None."""
    actor = _actor.get()

    if actor is not None:
        return actor

    request = _request.get()
    user = getattr(request, "user", None) if request is not None else None

    if user is not None and user.is_authenticated:
        return user

    return None


@contextmanager
def acting_as(user):
    """Записывать изменения внутри блока от имени user (команды, тесты)."""
    actor_token = _actor.set(user)
    budget_token = _budget.set({"count": 0, "skipped": 0})

    try:
        yield
    finally:
        _finish(user)
        _budget.reset(budget_token)
        _actor.reset(actor_token)


class ActionLogMiddleware:
    """Запоминает запрос, чтобы журнал знал, кто делает изменение."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_token = _request.set(request)
        budget_token = _budget.set({"count": 0, "skipped": 0})

        try:
            response = self.get_response(request)
            _finish(current_actor())

            return response
        finally:
            _budget.reset(budget_token)
            _request.reset(request_token)


def _finish(actor):
    """Если строк оказалось слишком много, пишет итоговую строку."""
    budget = _budget.get()

    if not budget or not budget["skipped"] or actor is None:
        return

    skipped, budget["skipped"] = budget["skipped"], 0
    _insert(
        actor, LOG_AREA_SYSTEM, LOG_OTHER, "", None,
        f"Ещё {skipped} изменений этого действия в журнал не вынесены "
        f"(показано первых {MAX_PER_REQUEST})",
        [], None, None,
    )


# ---------------------------------------------------------------------
# Запись строки
# ---------------------------------------------------------------------

def _insert(actor, area, action, object_type, object_id, summary, changes,
            group, on_date, group_name=None):
    try:
        with transaction.atomic():
            return ActionLog.objects.create(
                actor=actor if getattr(actor, "pk", None) else None,
                actor_name=(actor.get_username() if actor else "")[:150],
                area=area,
                action=action,
                object_type=object_type[:40],
                object_id=object_id,
                summary=summary[:300],
                changes=changes,
                group=group if getattr(group, "pk", None) else None,
                group_name=(
                    group_name if group_name is not None
                    else (group.group_name if group else "")
                )[:100],
                on_date=on_date,
            )
    except DatabaseError:
        logger.exception("Не удалось записать строку журнала действий")

        return None


def record(area, action, summary, *, obj=None, changes=None, group=None,
           on_date=None, group_name=None, force=False):
    """Записать событие вручную (для действий, которые не сводятся к
    изменению одной записи, например импорт). Без пользователя — пропуск.
    force — записать, не считаясь с пределом строк на один запрос."""
    actor = current_actor()

    if actor is None:
        return None

    budget = _budget.get()

    # force — итоговая строка крупного действия (загрузка данных): она нужна
    # в журнале, даже если строки самих изменений уже не помещаются
    if budget is not None and not force:
        if budget["count"] >= MAX_PER_REQUEST:
            budget["skipped"] += 1

            return None

        budget["count"] += 1

    return _insert(
        actor, area, action,
        type(obj).__name__ if obj is not None else "",
        getattr(obj, "pk", None),
        summary, changes or [], group, on_date, group_name,
    )


# ---------------------------------------------------------------------
# Как показывать значения
# ---------------------------------------------------------------------

def show(value):
    """Значение поля человеческим текстом."""
    if value is None or value == "":
        return ""

    if isinstance(value, bool):
        return "да" if value else "нет"

    if isinstance(value, date):
        return f"{value:%d.%m.%Y}"

    if isinstance(value, time):
        return f"{value:%H:%M}"

    return str(value)


def _value(obj, name, fmt):
    if obj is None:
        return ""

    if fmt is not None:
        return fmt(obj)

    try:
        return show(getattr(obj, name))
    except (AttributeError, LookupError):
        return ""


class Spec:
    """Описание того, как писать в журнал одну модель.

    fields — что сравнивать: (поле, подпись) или (поле, подпись, функция).
    group и on_date — функции объекта; label — подпись объекта.
    skip(obj, action, changes) — True, если запись писать не нужно.
    """

    def __init__(self, area, noun, label, fields=(), group=None, on_date=None,
                 skip=None, kinds=(LOG_CREATE, LOG_UPDATE, LOG_DELETE)):
        self.area = area
        self.noun = noun
        self.label = label
        self.fields = tuple(
            (item + (None,))[:3] for item in fields
        )
        self.group = group
        self.on_date = on_date
        self.skip = skip
        self.kinds = kinds

    @property
    def names(self):
        return {name for name, _label, _fmt in self.fields}

    def changed(self, old, new, action):
        """[{"f": поле, "o": было, "n": стало}] только по отличиям."""
        result = []

        for name, label, fmt in self.fields:
            if name in SECRET_FIELDS:
                if (
                    action == LOG_DELETE
                    or not _raw(new, name)
                    or (action == LOG_UPDATE
                        and _raw(old, name) == _raw(new, name))
                ):
                    continue

                result.append({
                    "f": label, "o": "",
                    "n": "задан" if action == LOG_CREATE else "изменён",
                })
                continue

            before = _value(old, name, fmt) if old is not None else ""
            after = _value(new, name, fmt) if new is not None else ""

            if action == LOG_UPDATE and _raw(old, name) == _raw(new, name):
                continue

            if before == after:
                continue

            # «нет» у только что созданной (или удаляемой) записи — это
            # значение по умолчанию, оно только засоряет журнал
            if (action == LOG_CREATE and after == "нет") or (
                action == LOG_DELETE and before == "нет"
            ):
                continue

            result.append({"f": label, "o": before, "n": after})

        return result


def _raw(obj, name):
    if obj is None:
        return None

    field = obj._meta.get_field(name)

    return getattr(obj, field.attname, None)


def _week_label(day):
    return WEEK_LABELS.get(day.week, str(day.week))


def _teacher_name(obj):
    return obj.teacher_name


def _day_label(day):
    weekday = day.weekday.weekday_name if day.weekday_id else "?"

    return f"{day.group.group_name}, {weekday}, пара {day.pair_number}"


def _exam_label(event):
    return (
        f"{event.kind_label}: {event.pair.pair_name}, "
        f"{event.group.group_name}, {show(event.date)}"
    )


def _practice_label(practice):
    return (
        f"{practice.name}, {practice.group.group_name}, "
        f"{show(practice.start_date)} — {show(practice.end_date)}"
    )


def _assignment_label(item):
    name = item.student.get_full_name() or item.student.get_username()

    return f"{item.practice.name}: {name}"


def _report_label(report):
    item = report.assignment
    name = item.student.get_full_name() or item.student.get_username()

    return f"{item.practice.name}: {name}"


def _change_label(change):
    kind = CHANGE_LABELS.get(change.change_type, change.change_type)
    pair = change.pair.pair_name if change.pair_id else "?"

    return f"{kind}: {pair}, пара {change.old_pair_number or '?'}"


def _skip_system_calendar(day, action, changes):
    """Строки календаря создаёт сам сайт; интересны праздники и правки."""
    if action == LOG_UPDATE:
        return not changes

    return not day.is_holiday


def _mark_label(mark):
    student = mark.student
    name = student.get_full_name() or student.get_username()

    return f"{name} — {mark.pair.pair_name}, пара {mark.pair_number}"


def _mark_group(mark):
    profile = getattr(mark.student, "profile", None)

    return profile.group if profile else None


def _closure_label(closure):
    return (
        f"{closure.pair.pair_name} — {closure.group.group_name}, "
        f"{closure.semester.semester_number} семестр"
    )


def _hours_plan_label(hours):
    return (
        f"{hours.pair.pair_name} — {hours.group.group_name}, "
        f"{hours.semester.semester_number} семестр"
    )


def _profile_label(profile):
    return profile.user.get_full_name() or profile.user.get_username()


def _user_label(user):
    return user.get_full_name() or user.get_username()


def _semester_label(semester):
    return f"{semester.semester_number} семестр"


def _hours_label(hours):
    number = getattr(hours, "pair_number", None) or hours.break_number

    return f"смена {hours.shift_id}, номер {number}"


def _pair_group_label(link):
    return f"{link.pair.pair_name} → {link.group.group_name}"


def _duty_label(duty):
    return (
        f"{duty.teacher.teacher_name}, день {duty.weekday}, "
        f"смена {duty.shift_id}"
    )


SPECS = {
    GroupTag: Spec(
        LOG_AREA_REFERENCE, "Факультет", lambda o: f"{o.code} {o.tag_name}",
        [("code", "Код"), ("tag_name", "Название"), ("tag_color", "Цвет")],
    ),
    TeacherTag: Spec(
        LOG_AREA_REFERENCE, "Тег преподавателей", lambda o: o.tag_name,
        [("tag_name", "Название"), ("tag_color", "Цвет")],
    ),
    Teacher: Spec(
        LOG_AREA_PEOPLE, "Преподаватель", _teacher_name,
        [("teacher_name", "ФИО"), ("teacher_tag", "Тег")],
    ),
    Group: Spec(
        LOG_AREA_PEOPLE, "Группа", lambda o: o.group_name,
        [
            ("group_name", "Название"), ("group_tag", "Факультет"),
            ("group_curator", "Куратор"), ("group_course", "Курс"),
            ("shift", "Смена"), ("room", "Кабинет группы"),
        ],
        group=lambda o: o,
    ),
    Pair: Spec(
        LOG_AREA_REFERENCE, "Предмет", lambda o: o.pair_name,
        [
            ("pair_name", "Название"), ("teacher", "Преподаватель"),
            ("faculty", "Факультет"), ("course", "Курс"),
            ("description", "Описание"),
        ],
    ),
    PairGroup: Spec(
        LOG_AREA_REFERENCE, "Привязка предмета к группе", _pair_group_label,
        group=lambda o: o.group,
        kinds=(LOG_CREATE, LOG_DELETE),
    ),
    Semester: Spec(
        LOG_AREA_CALENDAR, "Семестр", _semester_label,
        [
            ("start_date", "Начало"), ("end_date", "Конец"),
            ("swap_weeks", "Верх/низ наоборот"),
        ],
    ),
    AcademicYear: Spec(
        LOG_AREA_CALENDAR, "Учебный год", lambda o: o.name,
        [("start_date", "Начало"), ("end_date", "Конец")],
    ),
    Memo: Spec(
        LOG_AREA_CHANGES, "Записка",
        lambda o: f"{o.text[:40]} (неделя с {show(o.week_start)})",
        [
            ("text", "Текст"),
            ("week_start", "Неделя с"),
            ("scope", "Кому", lambda o: dict(MEMO_SCOPE_CHOICES).get(
                o.scope, o.scope)),
            ("important", "Важно"), ("bold", "Жирный"),
            ("italic", "Курсив"), ("color", "Цвет"),
        ],
        on_date=lambda o: o.week_start,
    ),
    ExamEvent: Spec(
        LOG_AREA_CHANGES, "Экзаменационное событие", _exam_label,
        [
            ("kind", "Вид", lambda o: dict(EXAM_KIND_CHOICES).get(
                o.kind, o.kind)),
            ("pair", "Предмет"), ("date", "Дата"),
            ("time_text", "Время"), ("room", "Аудитория"),
            ("examiner", "Экзаменатор"), ("commission", "Комиссия"),
            ("note", "Примечание"),
        ],
        group=lambda o: o.group,
        on_date=lambda o: o.date,
    ),
    Practice: Spec(
        LOG_AREA_CALENDAR, "Практика", _practice_label,
        [
            ("name", "Название"), ("start_date", "Начало"),
            ("end_date", "Конец"), ("supervisor", "Руководитель"),
            ("note", "Примечание"),
        ],
        group=lambda o: o.group,
        on_date=lambda o: o.start_date,
    ),
    PracticeAssignment: Spec(
        LOG_AREA_CALENDAR, "Практика студента", _assignment_label,
        [
            ("company", "Предприятие"), ("address", "Адрес"),
            ("boss", "Руководитель от предприятия"),
            ("boss_post", "Должность"), ("supervisor", "Руководитель"),
            ("start_date", "Начало"), ("end_date", "Конец"),
            ("note", "Примечание"),
        ],
        group=lambda o: o.practice.group,
        on_date=lambda o: o.practice.start_date,
    ),
    PracticeCompany: Spec(
        LOG_AREA_CALENDAR, "Предприятие практики", lambda o: o.name,
        [
            ("name", "Название"), ("address", "Адрес"),
            ("boss", "Руководитель"), ("boss_post", "Должность"),
        ],
    ),
    PracticeReport: Spec(
        LOG_AREA_DIARY, "Отчёт о практике", _report_label,
        [
            ("score", "Оценка"), ("grade_comment", "Комментарий"),
            ("submitted_at", "Сдан"),
        ],
        group=lambda o: o.assignment.practice.group,
        on_date=lambda o: o.assignment.practice.start_date,
        kinds=(LOG_UPDATE,),
    ),
    Period: Spec(
        LOG_AREA_CALENDAR, "Период", lambda o: o.name,
        [
            ("name", "Название"), ("color", "Цвет"),
            ("effect", "Влияние", lambda o: dict(PERIOD_EFFECT_CHOICES).get(
                o.effect, o.effect)),
            ("start_date", "Начало"), ("end_date", "Конец"),
            ("description", "Описание"),
            ("for_all_groups", "Весь колледж"),
        ],
    ),
    Calendar: Spec(
        LOG_AREA_CALENDAR, "День календаря", lambda o: show(o.date),
        [("is_holiday", "Праздник"), ("holiday_name", "Название")],
        on_date=lambda o: o.date,
        skip=_skip_system_calendar,
    ),
    Day: Spec(
        LOG_AREA_SCHEDULE, "Пара в расписании", _day_label,
        [
            ("pair", "Предмет"), ("room", "Кабинет"),
            ("week", "Неделя", _week_label),
        ],
        group=lambda o: o.group,
    ),
    Duty: Spec(
        LOG_AREA_SCHEDULE, "Дежурство", _duty_label,
        [("teacher", "Преподаватель")],
    ),
    StudyHours: Spec(
        LOG_AREA_REFERENCE, "Время пары", _hours_label,
        [("pair_start_time", "Начало"), ("pair_end_time", "Конец")],
    ),
    BreakHours: Spec(
        LOG_AREA_REFERENCE, "Перемена", _hours_label,
        [("break_start_time", "Начало"), ("break_end_time", "Конец")],
    ),
    ScheduleChange: Spec(
        LOG_AREA_CHANGES, "Разовая правка", _change_label,
        [
            ("change_type", "Тип", lambda o: CHANGE_LABELS.get(
                o.change_type, o.change_type)),
            ("new_teacher", "Новый преподаватель"),
            ("new_pair_name", "Новый предмет"),
            ("new_pair_number", "Новый номер пары"),
            ("new_calendar", "Новая дата"),
            ("reason", "Причина"),
        ],
        group=lambda o: o.group,
        on_date=lambda o: o.calendar.date if o.calendar_id else None,
    ),
    Profile: Spec(
        LOG_AREA_ACCOUNTS, "Роль пользователя", _profile_label,
        [
            ("role", "Роль", lambda o: o.get_role_display()),
            ("group", "Группа"), ("teacher", "Преподаватель"),
            ("patronymic", "Отчество"),
        ],
        group=lambda o: o.group,
    ),
    User: Spec(
        LOG_AREA_ACCOUNTS, "Пользователь", _user_label,
        [
            ("username", "Логин"), ("last_name", "Фамилия"),
            ("first_name", "Имя"), ("is_active", "Активен"),
            ("is_staff", "Администратор"),
            ("password", "Пароль"),
        ],
    ),
}


def _entry_label(entry):
    event = entry.event

    return (
        f"{event.kind_label}: {event.pair.pair_name} — "
        f"{entry.student.get_username()}"
    )


def _register_mark():
    """Модель Mark живёт в приложении diary; подключаем её отдельно."""
    from diary.models import (
        AdmissionRule,
        ExamEntry,
        GradeType,
        LoadRule,
        Mark,
        SubjectClosure,
        SubjectHours,
    )

    SPECS[Mark] = Spec(
        LOG_AREA_DIARY, "Оценка", _mark_label,
        [
            ("kind", "Отметка", lambda o: o.get_kind_display()),
            ("score", "Балл"),
            ("grade_type", "Тип"),
        ],
        group=_mark_group,
        on_date=lambda o: o.lesson_date,
    )
    SPECS[SubjectClosure] = Spec(
        LOG_AREA_DIARY, "Закрытие предмета", _closure_label,
        group=lambda o: o.group,
        kinds=(LOG_CREATE, LOG_DELETE),
    )
    SPECS[SubjectHours] = Spec(
        LOG_AREA_DIARY, "Часы предмета", _hours_plan_label,
        [
            ("total", "Всего, ч"), ("theory", "Теория"),
            ("practice", "Практика"), ("lab", "Лабораторные"),
            ("consult", "Консультации"), ("course", "Курсовой"),
        ],
        group=lambda o: o.group,
    )
    SPECS[LoadRule] = Spec(
        LOG_AREA_DIARY, "Правила нагрузки", lambda o: "преподавателей",
        [
            ("max_week_hours", "Часов в неделю"),
            ("max_day_pairs", "Пар в день"),
        ],
    )
    SPECS[AdmissionRule] = Spec(
        LOG_AREA_DIARY, "Правила допуска", lambda o: "к экзаменам",
        [
            ("pass_score", "Низкая оценка — ниже"),
            ("min_average", "Средний балл не ниже"),
            ("max_absences", "Пропусков не больше"),
        ],
    )
    SPECS[ExamEntry] = Spec(
        LOG_AREA_DIARY, "Допуск / пересдача", _entry_label,
        [
            (
                "admitted", "Допуск",
                lambda o: {
                    None: "по правилу", True: "допущен", False: "не допущен",
                }[o.admitted],
            ),
            ("note", "Заметка"),
        ],
        group=lambda o: o.event.group,
        on_date=lambda o: o.event.date,
    )
    SPECS[GradeType] = Spec(
        LOG_AREA_DIARY, "Тип оценки", lambda o: o.name,
        [
            ("name", "Название"), ("color", "Цвет"),
            ("weight", "Вес, %"), ("description", "Описание"),
            ("is_hidden", "Скрыт"),
        ],
    )


# ---------------------------------------------------------------------
# Сигналы
# ---------------------------------------------------------------------

def _safe(handler):
    """Ошибка журнала не должна ломать действие человека."""

    @wraps(handler)
    def wrapper(*args, **kwargs):
        try:
            return handler(*args, **kwargs)
        except Exception:
            logger.exception("Журнал действий: сбой в %s", handler.__name__)

            return None

    return wrapper


# Тот же защитный декоратор нужен модулю уведомлений
safe_handler = _safe


def _tracked_update_fields(spec, update_fields):
    """False, если сохраняли только поля, которых нет в журнале
    (например, время последнего входа)."""
    if update_fields is None:
        return True

    return bool(spec.names & set(update_fields))


@_safe
def _on_pre_save(sender, instance, raw=False, update_fields=None, **kwargs):
    spec = SPECS.get(sender)

    if spec is None or raw or instance.pk is None:
        return

    instance._actionlog_old = None

    if current_actor() is None or not _tracked_update_fields(
        spec, update_fields
    ):
        return

    instance._actionlog_old = sender._default_manager.filter(
        pk=instance.pk
    ).first()


def _write(spec, sender, instance, action, old, new):
    changes = spec.changed(old, new, action)

    if action == LOG_UPDATE and not changes:
        return

    if spec.skip is not None and spec.skip(instance, action, changes):
        return

    try:
        label = spec.label(instance)
        group = spec.group(instance) if spec.group else None
        on_date = spec.on_date(instance) if spec.on_date else None
    except (AttributeError, LookupError, DatabaseError):
        label, group, on_date = str(instance), None, None

    verb = ACTION_LABELS[action]
    group_name = None

    # Удалённую группу в журнале запоминаем по названию: ссылка на строку,
    # которой уже нет, база не примет
    if action == LOG_DELETE and group is instance:
        group, group_name = None, instance.group_name

    record(
        spec.area, action, f"{verb}: {spec.noun.lower()} «{label}»",
        obj=instance, changes=changes, group=group, on_date=on_date,
        group_name=group_name,
    )


@_safe
def _on_post_save(sender, instance, created=False, raw=False,
                  update_fields=None, **kwargs):
    spec = SPECS.get(sender)

    if spec is None or raw or current_actor() is None:
        return

    if created:
        if LOG_CREATE in spec.kinds:
            _write(spec, sender, instance, LOG_CREATE, None, instance)

        return

    if LOG_UPDATE not in spec.kinds:
        return

    if not _tracked_update_fields(spec, update_fields):
        return

    old = getattr(instance, "_actionlog_old", None)
    instance._actionlog_old = None

    if old is not None:
        _write(spec, sender, instance, LOG_UPDATE, old, instance)


@_safe
def _on_post_delete(sender, instance, origin=None, **kwargs):
    spec = SPECS.get(sender)

    if spec is None or LOG_DELETE not in spec.kinds:
        return

    if current_actor() is None:
        return

    # Каскад: удаляли не эту запись, а ту, от которой она зависит
    if origin is not None and origin is not instance:
        model = origin.model if isinstance(origin, QuerySet) else type(origin)

        if model is not sender:
            return

    _write(spec, sender, instance, LOG_DELETE, instance, None)


@_safe
def _on_pair_groups(sender, instance, action, reverse, model, pk_set,
                    **kwargs):
    """pair.groups.add / set вставляют связи пачкой, без post_save."""
    if action != "post_add" or not pk_set or current_actor() is None:
        return

    if reverse:
        pairs = list(Pair.objects.filter(pk__in=pk_set))
        groups = [instance] * len(pairs)
    else:
        groups = list(Group.objects.filter(pk__in=pk_set))
        pairs = [instance] * len(groups)

    spec = SPECS[PairGroup]

    for pair, group in zip(pairs, groups, strict=True):
        link = PairGroup(pair=pair, group=group)
        _write(spec, PairGroup, link, LOG_CREATE, None, link)


_connected = False


def connect():
    """Подписаться на сигналы (вызывается из ScheduleConfig.ready)."""
    global _connected

    if _connected:
        return

    _register_mark()

    for model in SPECS:
        pre_save.connect(
            _on_pre_save, sender=model, dispatch_uid=f"log-pre-{model}"
        )
        post_save.connect(
            _on_post_save, sender=model, dispatch_uid=f"log-save-{model}"
        )
        post_delete.connect(
            _on_post_delete, sender=model, dispatch_uid=f"log-del-{model}"
        )

    m2m_changed.connect(
        _on_pair_groups, sender=Pair.groups.through,
        dispatch_uid="log-pair-groups",
    )
    _connected = True


# ---------------------------------------------------------------------
# Хранение
# ---------------------------------------------------------------------

def prune(days=KEEP_DAYS, now=None):
    """Удалить строки старше days дней; возвращает, сколько удалено."""
    border = (now or timezone.now()) - timedelta(days=days)
    deleted, _detail = ActionLog.objects.filter(
        created_at__lt=border
    ).delete()

    return deleted
