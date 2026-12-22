"""Уведомления на сайте (раунд 50): колокольчик в шапке и вкладка.

Как это устроено
- notify(...) — единственный способ создать уведомление. Новые разделы
  (записки, экзамены, замены) просто вызывают его.
- Уведомления о действиях людей создаются сами, по сигналам: разовая
  правка расписания (отмена, перенос, замена) и новая оценка. Как и в
  журнале действий, нужен действующий пользователь (запрос или
  `acting_as`), поэтому консоль, импорт демо-данных и тесты ORM их не
  порождают.
- Автор действия сам себе уведомление не получает.
- Уведомления хранятся бессрочно; человек сам отмечает их прочитанными и
  удаляет (страница «Уведомления»).
"""

from django.contrib.auth import get_user_model
from django.db.models.signals import post_save, pre_save
from django.urls import reverse

from .actionlog import current_actor, safe_handler
from .changes import CANCEL, MOVE, REPLACE
from .models import (
    NOTE_MARK,
    NOTE_SCHEDULE,
    ROLE_STUDENT,
    Notification,
    ScheduleChange,
)

User = get_user_model()

TITLE_MAX = 120
TEXT_MAX = 400


def students_of(group):
    """Активные студенты группы."""
    return User.objects.filter(
        is_active=True, profile__role=ROLE_STUDENT, profile__group=group
    )


def users_of_teachers(*teachers):
    """Учётные записи преподавателей (у некоторых записи может не быть)."""
    ids = {teacher.pk for teacher in teachers if teacher is not None}

    if not ids:
        return User.objects.none()

    return User.objects.filter(is_active=True, profile__teacher_id__in=ids)


def notify(users, kind, title, text="", *, url="", on_date=None,
           exclude=None):
    """Создать уведомление каждому из users (без повторов и без exclude).

    Возвращает число созданных уведомлений.
    """
    skip = getattr(exclude, "pk", None)
    seen = set()
    rows = []

    for user in users:
        if user.pk in seen or user.pk == skip or not user.is_active:
            continue

        seen.add(user.pk)
        rows.append(Notification(
            user=user, kind=kind, title=title[:TITLE_MAX],
            text=text[:TEXT_MAX], url=url[:300], on_date=on_date,
        ))

    if rows:
        Notification.objects.bulk_create(rows)

    return len(rows)


def unread_count(user):
    if not getattr(user, "is_authenticated", False):
        return 0

    return Notification.objects.filter(user=user, read_at__isnull=True).count()


# ---------------------------------------------------------------------
# Разовые правки расписания
# ---------------------------------------------------------------------

def _date(value):
    return f"{value:%d.%m.%Y}" if value else "?"


def _who(teacher):
    return teacher.teacher_name if teacher else "?"


def _change_messages(change):
    """[(получатели, название, текст, адрес)] по одной правке."""
    group = change.group
    pair = change.pair
    day = change.calendar.date
    old_teacher = pair.teacher
    new_teacher = change.new_teacher
    subject = f"«{pair.pair_name}», группа {group.group_name}"
    slot = f"{_date(day)}, пара {change.old_pair_number or '?'}"
    student_url = (
        reverse("group_schedule", args=[group.pk])
        + f"?date={day.isoformat()}"
    )

    def teacher_url(teacher):
        return (
            reverse("teachers")
            + f"?teacher={teacher.pk}&date={day.isoformat()}"
        )

    students = students_of(group)
    kind = change.change_type

    if kind == CANCEL:
        text = f"{subject}, {slot}: пара отменена."

        if change.reason:
            text += f" Причина: {change.reason}."

        return [
            (students, "Отмена пары", text, student_url),
            (users_of_teachers(old_teacher), "Отмена пары", text,
             teacher_url(old_teacher)),
        ]

    if kind == MOVE:
        new_day = change.new_calendar.date if change.new_calendar_id else None
        text = (
            f"{subject}: {slot} → {_date(new_day)}, "
            f"пара {change.new_pair_number or '?'}."
        )

        return [
            (students, "Перенос пары", text, student_url),
            (users_of_teachers(old_teacher), "Перенос пары", text,
             teacher_url(old_teacher)),
        ]

    if kind != REPLACE:
        return []

    details = []

    if new_teacher is not None:
        details.append(
            f"ведёт {_who(new_teacher)} вместо {_who(old_teacher)}"
        )

    if change.new_pair_name:
        details.append(f"название: «{change.new_pair_name}»")

    tail = "; ".join(details) or "пара заменена"
    result = [
        (students, "Замена", f"{subject}, {slot}: {tail}.", student_url),
    ]

    if new_teacher is not None:
        result.append((
            users_of_teachers(old_teacher), "Замена",
            f"{subject}, {slot}: вас заменяет {_who(new_teacher)}.",
            teacher_url(old_teacher),
        ))
        result.append((
            users_of_teachers(new_teacher), "Замена",
            f"{subject}, {slot}: вы заменяете {_who(old_teacher)}.",
            teacher_url(new_teacher),
        ))
    else:
        result.append((
            users_of_teachers(old_teacher), "Замена",
            f"{subject}, {slot}: {tail}.", teacher_url(old_teacher),
        ))

    return result


@safe_handler
def _on_change_saved(sender, instance, created=False, raw=False, **kwargs):
    actor = current_actor()

    if raw or not created or actor is None:
        return

    for users, title, text, url in _change_messages(instance):
        notify(
            users, NOTE_SCHEDULE, title, text, url=url,
            on_date=instance.calendar.date, exclude=actor,
        )


# ---------------------------------------------------------------------
# Оценки
# ---------------------------------------------------------------------

@safe_handler
def _on_mark_pre_save(sender, instance, raw=False, **kwargs):
    instance._notify_old_score = None

    if raw or instance.pk is None or current_actor() is None:
        return

    old = sender._default_manager.filter(pk=instance.pk).first()
    instance._notify_old_score = (
        (old.kind, old.score) if old is not None else None
    )


@safe_handler
def _on_mark_saved(sender, instance, created=False, raw=False, **kwargs):
    actor = current_actor()
    old = getattr(instance, "_notify_old_score", None)
    instance._notify_old_score = None

    if raw or actor is None or instance.score is None:
        return

    if instance.kind != "score":
        return

    if created:
        title = "Новая оценка"
        text = f"{instance.pair.pair_name}: {instance.score}"
    elif old is not None and old != (instance.kind, instance.score):
        title = "Оценка изменена"
        was = old[1] if old[0] == "score" and old[1] is not None else "—"
        text = f"{instance.pair.pair_name}: {was} → {instance.score}"
    else:
        return

    notify(
        [instance.student], NOTE_MARK, title,
        f"{text} ({_date(instance.lesson_date)})",
        url=reverse("diary_home"), on_date=instance.lesson_date,
        exclude=actor,
    )


_connected = False


def connect():
    """Подписаться на сигналы (вызывается из ScheduleConfig.ready)."""
    global _connected

    if _connected:
        return

    from diary.models import Mark

    post_save.connect(
        _on_change_saved, sender=ScheduleChange,
        dispatch_uid="notify-change",
    )
    pre_save.connect(
        _on_mark_pre_save, sender=Mark, dispatch_uid="notify-mark-pre"
    )
    post_save.connect(
        _on_mark_saved, sender=Mark, dispatch_uid="notify-mark"
    )
    _connected = True
