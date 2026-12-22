"""Практика: правила, строки таблицы студентов, сохранение (раунд 75).

Практика у всей группы одна (Practice), предприятие и руководители у
каждого студента свои (PracticeAssignment). Всё вводит администратор
(твой ответ C4.6); преподаватель и студент видят свои данные.

Ошибки не дают сохранить: пустое название, дата конца раньше начала,
пересечение с другой практикой группы, чужой руководитель-преподаватель,
личные даты вне дат практики. Предупреждение только одно: в календаре у
группы нет периода «пары бледные» на даты практики (тогда пары в эти дни
не скрываются).
"""

from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse

from .access import ROLE_ADMIN, full_name, own_group_id, own_teacher_id, user_role
from .models import (
    NOTE_PRACTICE,
    PERIOD_HIDES,
    PRACTICE_ADDRESS_MAX,
    PRACTICE_BOSS_MAX,
    PRACTICE_COMPANY_MAX,
    PRACTICE_NAME_MAX,
    PRACTICE_NOTE_MAX,
    PRACTICE_POST_MAX,
    Calendar,
    Practice,
    PracticeAssignment,
    PracticeCompany,
    Teacher,
)
from .notifications import notify, students_of, users_of_teachers
from .periods import periods_for_groups

User = get_user_model()

MAX_PRACTICE_DAYS = 366

ASSIGNMENT_FIELDS = (
    ("company", "Предприятие", PRACTICE_COMPANY_MAX),
    ("address", "Адрес", PRACTICE_ADDRESS_MAX),
    ("boss", "Руководитель от предприятия", PRACTICE_BOSS_MAX),
    ("boss_post", "Должность руководителя", PRACTICE_POST_MAX),
    ("note", "Примечание", PRACTICE_NOTE_MAX),
)


def clean_text(value):
    """Лишние пробелы и переносы схлопываются в один пробел."""
    return " ".join((value or "").split())


def _day_text(day):
    return f"{day:%d.%m.%Y}"


# ---------------------------------------------------------------------------
# Практика группы
# ---------------------------------------------------------------------------


def uncovered_days(group, start, end):
    """Рабочие даты практики, на которые нет периода «пары бледные».

    Воскресенья и праздники не считаются: пар в них нет и так.
    """
    if end < start or (end - start).days > MAX_PRACTICE_DAYS:
        return []

    periods = [
        period for period in periods_for_groups([group], start, end)[group.pk]
        if period.effect == PERIOD_HIDES
    ]
    holidays = set(
        Calendar.objects.filter(
            date__range=(start, end), is_holiday=True
        ).values_list("date", flat=True)
    )
    result = []
    day = start

    while day <= end:
        if (
            day.isoweekday() != 7
            and day not in holidays
            and not any(p.start_date <= day <= p.end_date for p in periods)
        ):
            result.append(day)

        day += timedelta(days=1)

    return result


def check_practice(group, name, start, end, exclude=None):
    """(ошибки, предупреждения) для практики группы."""
    errors = []
    warnings = []

    if not name:
        errors.append("Название: укажи, например «Производственная практика».")
    elif len(name) > PRACTICE_NAME_MAX:
        errors.append(f"Название: не длиннее {PRACTICE_NAME_MAX} знаков.")

    if start is None or end is None:
        errors.append("Даты: укажи начало и конец практики.")

        return errors, warnings

    if end < start:
        errors.append("Конец практики раньше её начала.")

        return errors, warnings

    if (end - start).days > MAX_PRACTICE_DAYS:
        errors.append(f"Практика длиннее {MAX_PRACTICE_DAYS} дней.")

        return errors, warnings

    clash = Practice.objects.filter(
        group=group, start_date__lte=end, end_date__gte=start
    )

    if exclude is not None:
        clash = clash.exclude(pk=exclude)

    for other in clash:
        errors.append(
            f"Пересекается с практикой «{other.name}» "
            f"({_day_text(other.start_date)} — {_day_text(other.end_date)})."
        )

    missing = uncovered_days(group, start, end)

    if missing:
        warnings.append(
            f"В календаре у группы нет периода «Пары бледные» на "
            f"{len(missing)} дн. этой практики (первый — "
            f"{_day_text(missing[0])}). Добавь период практики в Кузне, иначе "
            f"пары в эти дни не будут скрыты."
        )

    return errors, warnings


# ---------------------------------------------------------------------------
# Студенты практики
# ---------------------------------------------------------------------------


def group_students(group):
    """Активные студенты группы по алфавиту: [(пользователь, ФИО)]."""
    users = students_of(group).select_related("profile").order_by(
        "last_name", "first_name", "username"
    )

    return [
        (user, full_name(user, user.profile) or user.get_username())
        for user in users
    ]


def _iso(value):
    return value.isoformat() if value else ""


def assignment_rows(practice):
    """Строки таблицы практики: все студенты группы и их данные.

    Студенты, которых уже нет в группе, но у которых данные остались,
    идут в конце с пометкой outside.
    """
    existing = {
        item.student_id: item
        for item in practice.assignments.select_related(
            "student", "student__profile", "supervisor", "report"
        )
    }
    rows = []
    seen = set()

    for user, name in group_students(practice.group):
        seen.add(user.pk)
        rows.append(_row(practice, user, name, existing.get(user.pk), False))

    for student_id, item in existing.items():
        if student_id in seen:
            continue

        user = item.student
        name = full_name(user, getattr(user, "profile", None)) or user.get_username()
        rows.append(_row(practice, user, name, item, True))

    return rows


def _row(practice, user, name, item, outside):
    supervisor = None

    if item is not None and item.supervisor_id:
        supervisor = item.supervisor
    elif practice.supervisor_id:
        supervisor = practice.supervisor

    report = getattr(item, "report", None) if item else None
    state = report_state(report)

    return {
        "id": user.pk,
        "name": name,
        "item": item,
        "report_state": state,
        "report_label": REPORT_LABELS[state],
        "score": report.score if report else None,
        "outside": outside,
        "company": item.company if item else "",
        "address": item.address if item else "",
        "boss": item.boss if item else "",
        "boss_post": item.boss_post if item else "",
        "note": item.note if item else "",
        "teacher_id": item.supervisor_id if item and item.supervisor_id else "",
        "start": _iso(item.start_date) if item else "",
        "end": _iso(item.end_date) if item else "",
        "supervisor": supervisor,
        "supervisor_id": supervisor.pk if supervisor else None,
        "supervisor_own": bool(item and item.supervisor_id),
        "filled": bool(item and item.company),
        "start_date": item.effective_start if item else practice.start_date,
        "end_date": item.effective_end if item else practice.end_date,
    }


def _parse_day(raw):
    raw = (raw or "").strip()

    if not raw:
        return None, ""

    try:
        return date.fromisoformat(raw), ""
    except ValueError:
        return None, "неверная дата"


STATE_NONE, STATE_DRAFT, STATE_SUBMITTED, STATE_GRADED = (
    "none", "draft", "submitted", "graded"
)
REPORT_LABELS = {
    STATE_NONE: "Не начат",
    STATE_DRAFT: "Черновик",
    STATE_SUBMITTED: "Сдан руководителю",
    STATE_GRADED: "Оценён",
}


def report_state(report):
    """Состояние отчёта. Текст уже очищен, поэтому пустой он только если пуст."""
    if report is None or not (report.body or "").strip():
        return STATE_NONE

    if report.score is not None:
        return STATE_GRADED

    if report.submitted_at:
        return STATE_SUBMITTED

    return STATE_DRAFT


def find_company(name):
    """Предприятие из справочника по названию (без учёта регистра)."""
    name = clean_text(name)

    return PracticeCompany.objects.filter(name__iexact=name).first() if name else None


def fill_from_directory(values):
    """Пустые адрес и руководитель берутся из справочника.

    Если предприятие там есть, название пишется так, как оно записано в
    справочнике (одно и то же предприятие — одно написание).
    """
    found = find_company(values.get("company"))

    if found is None:
        return None

    values["company"] = found.name

    for field in ("address", "boss", "boss_post"):
        if not values.get(field):
            values[field] = getattr(found, field)

    return found


def remember_company(values):
    """Новое предприятие попадает в справочник; пустые поля дополняются."""
    name = values.get("company")

    if not name:
        return None

    found = find_company(name)

    if found is None:
        try:
            with transaction.atomic():
                return PracticeCompany.objects.create(
                    name=name, address=values.get("address", ""),
                    boss=values.get("boss", ""),
                    boss_post=values.get("boss_post", ""),
                )
        except IntegrityError:
            return find_company(name)

    changed = False

    for field in ("address", "boss", "boss_post"):
        if not getattr(found, field) and values.get(field):
            setattr(found, field, values[field])
            changed = True

    if changed:
        found.save()

    return found


def save_assignments(practice, post):
    """Сохраняет таблицу студентов из формы.

    Поля строки: company_<id>, address_<id>, boss_<id>, boss_post_<id>,
    teacher_<id> (id преподавателя или пусто), start_<id>, end_<id>,
    note_<id>. Строка без company_<id> в форме не трогается; полностью
    пустая строка удаляет запись. Возвращает (число изменений, ошибки).
    Уведомления студентам и руководителям уходят после сохранения.
    """
    teachers = set(Teacher.objects.values_list("pk", flat=True))
    rows = {row["id"]: row for row in assignment_rows(practice)}
    errors = []
    plan = []

    for student_id, row in rows.items():
        if f"company_{student_id}" not in post:
            continue

        values = {}
        problems = []

        for field, label, limit in ASSIGNMENT_FIELDS:
            text = clean_text(post.get(f"{field}_{student_id}"))

            if len(text) > limit:
                problems.append(f"{label}: не длиннее {limit} знаков.")

            values[field] = text

        teacher_raw = (post.get(f"teacher_{student_id}") or "").strip()
        teacher_id = None

        if teacher_raw:
            if teacher_raw.isdigit() and int(teacher_raw) in teachers:
                teacher_id = int(teacher_raw)
            else:
                problems.append("Руководитель от колледжа: неизвестный преподаватель.")

        start, start_error = _parse_day(post.get(f"start_{student_id}"))
        end, end_error = _parse_day(post.get(f"end_{student_id}"))

        if start_error:
            problems.append(f"Начало: {start_error}.")

        if end_error:
            problems.append(f"Конец: {end_error}.")

        for label, day in (("Начало", start), ("Конец", end)):
            if day and not practice.start_date <= day <= practice.end_date:
                problems.append(
                    f"{label} вне дат практики "
                    f"({_day_text(practice.start_date)} — "
                    f"{_day_text(practice.end_date)})."
                )

        if start and end and end < start:
            problems.append("Конец раньше начала.")

        if problems:
            errors.extend(f"{row['name']}: {text}" for text in problems)
            continue

        values.update(supervisor_id=teacher_id, start_date=start, end_date=end)
        plan.append((student_id, row, values))

    if errors:
        return 0, errors, []

    changed = 0
    notices = []

    with transaction.atomic():
        for student_id, row, values in plan:
            item = row["item"]
            fill_from_directory(values)
            empty = not any(
                values[key] for key in (
                    "company", "address", "boss", "boss_post", "note",
                    "supervisor_id", "start_date", "end_date",
                )
            )

            remember_company(values)

            if item is None:
                if empty:
                    continue

                item = PracticeAssignment.objects.create(
                    practice=practice, student_id=student_id, **values
                )
                changed += 1
                notices.append((student_id, item, None))

                continue

            if empty:
                item.delete()
                changed += 1

                continue

            if all(getattr(item, key) == value for key, value in values.items()):
                continue

            before = (item.company, item.effective_supervisor)

            for key, value in values.items():
                setattr(item, key, value)

            item.save()
            changed += 1
            notices.append((student_id, item, before))

    return changed, [], notices


def notify_assignments(practice, notices):
    """Студенту — о предприятии, преподавателю — о новом подопечном.

    Уведомление уходит, только если предприятие появилось или изменилось, а
    преподавателю — если он стал руководителем студента.
    """
    sent = 0
    url = reverse("practice_detail", kwargs={"practice_id": practice.pk})

    for student_id, item, before in notices:
        old_company, old_supervisor = before if before else ("", None)
        student = User.objects.filter(pk=student_id, is_active=True).first()

        if item.company and item.company != old_company and student:
            sent += notify(
                [student], NOTE_PRACTICE, f"Практика: {practice.name}",
                f"Предприятие: {item.company}. "
                f"{_day_text(item.effective_start)} — "
                f"{_day_text(item.effective_end)}",
                url=url, on_date=item.effective_start,
            )

        supervisor = item.effective_supervisor

        if supervisor is not None and supervisor != old_supervisor:
            name = (
                full_name(student, getattr(student, "profile", None))
                if student else ""
            ) or str(student_id)
            sent += notify(
                users_of_teachers(supervisor), NOTE_PRACTICE,
                f"Практика: {practice.name}",
                f"Вы руководитель практики студента {name}"
                + (f", {item.company}" if item.company else ""),
                url=url, on_date=item.effective_start,
            )

    return sent


# ---------------------------------------------------------------------------
# Кто что видит
# ---------------------------------------------------------------------------


def visible_practices(user):
    """Практики, которые видит человек.

    Администратор — все; преподаватель — те, где он руководитель практики
    или руководитель хотя бы одного студента; студент — практики своей
    группы.
    """
    queryset = Practice.objects.select_related("group", "supervisor")

    if user_role(user) == ROLE_ADMIN:
        return queryset

    teacher_id = own_teacher_id(user)

    if teacher_id:
        return queryset.filter(
            Q(supervisor_id=teacher_id) | Q(assignments__supervisor_id=teacher_id)
        ).distinct()

    group_id = own_group_id(user)

    if group_id:
        return queryset.filter(group_id=group_id)

    return queryset.none()


def visible_rows(user, rows):
    """Строки таблицы практики, доступные человеку."""
    if user_role(user) == ROLE_ADMIN:
        return rows

    teacher_id = own_teacher_id(user)

    if teacher_id:
        return [row for row in rows if row["supervisor_id"] == teacher_id]

    return [row for row in rows if row["id"] == user.pk]


def state_of(practice, today):
    """Идёт / предстоит / завершена."""
    if practice.end_date < today:
        return "past"

    if practice.start_date > today:
        return "soon"

    return "now"


STATE_LABELS = {"now": "Идёт", "soon": "Предстоит", "past": "Завершена"}
