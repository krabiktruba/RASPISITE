"""Допуск, пересдача и экзаменационная оценка (раунд 73).

Как это устроено.

Оценка за событие — обычная запись дневника (Mark) на дату события, поэтому
она сама попадает в средние, итоговую и закрытие предмета:
  * экзамен и квалификационный — баллы типа «Экзамен» (или «З»/«НЗ» у
    зачётного предмета);
  * зачёт — «З» или «НЗ»;
  * защита курсового — баллы типа «Курсовой» (в среднюю не входят);
  * пересдача — баллы скрытого типа «Пересдача экзамена»: в итоге берётся
    лучшее из экзамена и пересдачи (твой ответ C6.5);
  * консультация — без оценок.
«Н» (не явился) — запись «Н» с тем же типом, чтобы отличать её от обычных
пропусков занятий.

Допуск (твой ответ C6.4, вариант «б») считает сайт по правилу AdmissionRule;
администратор переопределяет его студенту вручную (ExamEntry.admitted).
Допуск нужен к экзамену, зачёту, защите и квалификационному.

Пересдача (одна попытка, для отдельных студентов): в список могут попасть
студенты группы, которые на прошлом событии по этому предмету не были
допущены, не явились, получили низкую оценку (ниже AdmissionRule.pass_score)
или «НЗ». Одному студенту — одна пересдача по предмету за семестр.
"""

from collections import defaultdict

from django.contrib.auth import get_user_model
from django.db import transaction
from django.urls import reverse

from schedule.access import own_teacher_id
from schedule.models import (
    EXAM_CONSULT,
    EXAM_CREDIT,
    EXAM_DEFENSE,
    EXAM_EXAM,
    EXAM_QUALIFYING,
    EXAM_RETAKE,
    GRADING_CREDIT,
    NOTE_EXAM,
    ExamEvent,
    Semester,
)
from schedule.notifications import notify

from .averages import format_average
from .closing import _students_by_group, closed_ranges, is_locked
from .grade_types import EXAM, RETAKE, type_by_code
from .grading import Scale
from .models import (
    FIRST_PAIR_NUMBER,
    LAST_PAIR_NUMBER,
    MARK_ABSENT,
    MARK_FAIL,
    MARK_PASS,
    MARK_SCORE,
    MAX_SCORE,
    MIN_SCORE,
    AdmissionRule,
    ExamEntry,
    Mark,
)

User = get_user_model()

MODE_NONE = "none"
MODE_SCORE = "score"
MODE_CREDIT = "credit"

# К этим видам событий нужен допуск
ADMISSION_KINDS = (EXAM_EXAM, EXAM_CREDIT, EXAM_DEFENSE, EXAM_QUALIFYING)

NOTE_MAX = 200

ABSENT_WORDS = ("н", "n")
PASS_WORDS = ("з", "зачтено", "+")
FAIL_WORDS = ("нз", "незачтено", "-")


def result_mode(event):
    """Как ставится оценка за событие: none, score (баллы) или credit (З/НЗ)."""
    if event.kind == EXAM_CONSULT:
        return MODE_NONE

    if event.kind == EXAM_CREDIT or event.pair.grading == GRADING_CREDIT:
        return MODE_CREDIT

    return MODE_SCORE


def needs_admission(event):
    return event.kind in ADMISSION_KINDS


def is_retake(event):
    return event.kind == EXAM_RETAKE


def result_type(event):
    """Тип оценки, с которым записывается результат события."""
    if result_mode(event) == MODE_CREDIT:
        return type_by_code("credit")

    code = {EXAM_DEFENSE: "coursework", EXAM_RETAKE: RETAKE}.get(
        event.kind, EXAM
    )

    return type_by_code(code)


def semester_of(day):
    return Semester.objects.filter(
        start_date__lte=day, end_date__gte=day
    ).first()


def clean_note(value):
    return " ".join((value or "").split())[:NOTE_MAX]


# ---------------------------------------------------------------------------
# Допуск
# ---------------------------------------------------------------------------


def history(event, student_ids):
    """Что было до дня события: {студент: (средний балл или None, пропусков)}.

    Берутся записи этого предмета с начала семестра до дня события; баллы
    экзамена и пересдачи в средний не входят, «Н» — только обычные пропуски
    занятий (у экзаменационных «Н» есть тип).
    """
    semester = semester_of(event.date)
    queryset = Mark.objects.filter(
        pair=event.pair, student_id__in=list(student_ids),
        lesson_date__lt=event.date,
    )

    if semester is not None:
        queryset = queryset.filter(lesson_date__gte=semester.start_date)

    scale = Scale()
    skip = {scale.exam_id, scale.retake_id} - {None}
    buckets = defaultdict(dict)
    absences = defaultdict(int)

    for student_id, kind, score, type_id in queryset.values_list(
        "student_id", "kind", "score", "grade_type_id"
    ):
        if kind == MARK_SCORE and score is not None:
            if scale.key(type_id) not in skip:
                scale.add(buckets[student_id], type_id, score)
        elif kind == MARK_ABSENT and type_id is None:
            absences[student_id] += 1

    return {
        student_id: (scale.average(buckets[student_id]), absences[student_id])
        for student_id in student_ids
    }


def auto_admission(rule, average, absences):
    """(допущен, причина отказа) по правилу."""
    reasons = []

    if (
        rule.min_average is not None
        and average is not None
        and average < rule.min_average
    ):
        reasons.append(
            f"средний балл {format_average(average)} ниже {rule.min_average}"
        )

    if rule.max_absences is not None and absences > rule.max_absences:
        reasons.append(
            f"пропусков {absences}, допустимо {rule.max_absences}"
        )

    return not reasons, "; ".join(reasons)


def rule_text(rule):
    """Правило допуска словами для страницы события."""
    parts = []

    if rule.min_average is not None:
        parts.append(f"средний балл по предмету не ниже {rule.min_average}")

    if rule.max_absences is not None:
        parts.append(f"пропусков не больше {rule.max_absences}")

    if not parts:
        return "Правило допуска не задано: допущены все."

    return "Допуск по правилу: " + ", ".join(parts) + "."


# ---------------------------------------------------------------------------
# Строки страницы события
# ---------------------------------------------------------------------------


def results_of(event, student_ids):
    """Записи дневника с результатом события: {студент: Mark}."""
    if result_mode(event) == MODE_NONE:
        return {}

    marks = Mark.objects.filter(
        pair=event.pair, lesson_date=event.date,
        student_id__in=list(student_ids), grade_type=result_type(event),
    )

    return {mark.student_id: mark for mark in marks}


def event_rows(event, rule=None):
    """Студенты события с допуском и результатом.

    Обычное событие — вся группа; пересдача — только студенты из её списка.
    Строка: id, name, entry, average, absences, auto_ok, reason, admitted,
    overridden, note, mark, text, can_grade.
    """
    rule = rule or AdmissionRule.current()
    members = _students_by_group([event.group_id]).get(event.group_id, [])
    entries = {entry.student_id: entry for entry in event.entries.all()}
    retake = is_retake(event)

    if retake:
        members = [item for item in members if item[0] in entries]

    ids = [student_id for student_id, _name in members]
    marks = results_of(event, ids)
    admission = needs_admission(event)
    stats = history(event, ids) if admission else {}
    rows = []

    for student_id, name in members:
        entry = entries.get(student_id)
        mark = marks.get(student_id)
        average, absences = stats.get(student_id, (None, 0))
        auto_ok, reason = (
            auto_admission(rule, average, absences) if admission
            else (True, "")
        )
        override = entry.admitted if entry is not None else None
        admitted = auto_ok if override is None else override
        rows.append({
            "id": student_id,
            "name": name,
            "entry": entry,
            "average": format_average(average) if admission else "",
            "absences": absences if admission else "",
            "auto_ok": auto_ok,
            "reason": reason,
            "admitted": admitted,
            "overridden": override is not None,
            "override": (
                "auto" if override is None else ("yes" if override else "no")
            ),
            "note": entry.note if entry is not None else "",
            "mark": mark,
            "text": mark.label if mark is not None else "",
            "can_grade": (admitted or mark is not None) if admission else True,
        })

    return rows


# ---------------------------------------------------------------------------
# Ввод оценок
# ---------------------------------------------------------------------------


def parse_result(text, mode):
    """Разбор ячейки: (вид, баллы) | None для пустой | ошибка строкой.

    Возвращает кортеж (kind, score, error); пустая ячейка — (None, None, "").
    """
    raw = "".join((text or "").split()).lower()

    if not raw:
        return None, None, ""

    if raw in ABSENT_WORDS:
        return MARK_ABSENT, None, ""

    if mode == MODE_CREDIT:
        if raw in PASS_WORDS:
            return MARK_PASS, None, ""

        if raw in FAIL_WORDS:
            return MARK_FAIL, None, ""

        return None, None, "нужно «З», «НЗ» или «Н»"

    if raw.isascii() and raw.isdigit() and MIN_SCORE <= int(raw) <= MAX_SCORE:
        return MARK_SCORE, int(raw), ""

    return None, None, f"нужно число от {MIN_SCORE} до {MAX_SCORE} или «Н»"


def _free_number(student_id, event):
    used = set(
        Mark.objects.filter(
            student_id=student_id, pair=event.pair, lesson_date=event.date
        ).values_list("pair_number", flat=True)
    )

    for number in range(LAST_PAIR_NUMBER, FIRST_PAIR_NUMBER - 1, -1):
        if number not in used:
            return number

    return None


def save_results(event, user, post, today):
    """Сохраняет оценки события из формы (поля res_<id>).

    Возвращает (число изменений, ошибки). При ошибке не сохраняется ничего.
    """
    mode = result_mode(event)

    if mode == MODE_NONE:
        return 0, ["За консультацию оценки не ставятся."]

    if event.date > today:
        return 0, ["Оценки можно ставить с дня события."]

    if is_locked(closed_ranges(event.group_id), event.pair_id, event.date):
        return 0, ["Предмет закрыт: оценки за этот семестр не правятся."]

    grade_type = result_type(event)
    errors = []
    plan = []

    for row in event_rows(event):
        field = f"res_{row['id']}"

        if field not in post:
            continue

        kind, score, error = parse_result(post.get(field), mode)

        if error:
            errors.append(f"{row['name']}: {error}.")
            continue

        if not row["can_grade"]:
            if kind is not None:
                errors.append(f"{row['name']}: не допущен(а), оценку не ставим.")

            continue

        mark = row["mark"]

        if mark is None and kind is None:
            continue

        if mark is not None and kind == mark.kind and score == mark.score:
            continue

        plan.append((row["id"], mark, kind, score))

    if errors:
        return 0, errors

    teacher_id = own_teacher_id(user)
    changed = 0

    with transaction.atomic():
        for student_id, mark, kind, score in plan:
            if kind is None:
                mark.delete()
            elif mark is None:
                number = _free_number(student_id, event)

                if number is None:
                    errors.append("Нет свободного номера записи в этот день.")
                    continue

                Mark.objects.create(
                    student_id=student_id, pair=event.pair,
                    lesson_date=event.date, pair_number=number, kind=kind,
                    score=score, grade_type=grade_type, teacher_id=teacher_id,
                )
            else:
                mark.kind = kind
                mark.score = score
                mark.teacher_id = teacher_id or mark.teacher_id
                mark.save()

            changed += 1

    return changed, errors


# ---------------------------------------------------------------------------
# Допуск вручную
# ---------------------------------------------------------------------------


def _notify(event, student_ids, title, text=""):
    users = list(User.objects.filter(pk__in=list(student_ids)))

    if not users:
        return 0

    url = reverse("group_schedule", kwargs={"group_id": event.group_id})

    return notify(
        users, NOTE_EXAM, title,
        text or f"{event.pair.pair_name}, {event.date:%d.%m.%Y}",
        url=f"{url}?date={event.date.isoformat()}", on_date=event.date,
    )


def save_admission(event, post):
    """Переопределение допуска из формы (adm_<id>: auto / yes / no, note_<id>).

    Возвращает (число изменённых студентов, ошибки). Студентам, у которых
    итоговый допуск изменился, уходит уведомление.
    """
    if not needs_admission(event):
        return 0, ["К этому событию допуск не нужен."]

    values = {"auto": None, "yes": True, "no": False}
    changed = 0
    now_denied = []
    now_allowed = []

    with transaction.atomic():
        for row in event_rows(event):
            field = f"adm_{row['id']}"

            if field not in post:
                continue

            choice = post.get(field)

            if choice not in values:
                continue

            admitted = values[choice]
            note = clean_note(post.get(f"note_{row['id']}"))
            entry = row["entry"]
            effective = row["auto_ok"] if admitted is None else admitted

            if entry is None:
                if admitted is None and not note:
                    continue

                ExamEntry.objects.create(
                    event=event, student_id=row["id"], admitted=admitted,
                    note=note,
                )
            elif admitted is None and not note:
                entry.delete()
            elif entry.admitted == admitted and entry.note == note:
                continue
            else:
                entry.admitted = admitted
                entry.note = note
                entry.save()

            changed += 1

            if effective != row["admitted"]:
                (now_allowed if effective else now_denied).append(row["id"])

    title = f"{event.kind_label}: {event.pair.pair_name}"
    _notify(event, now_denied, f"Не допущен(а): {title}")
    _notify(event, now_allowed, f"Допущен(а): {title}")

    return changed, []


# ---------------------------------------------------------------------------
# Пересдача
# ---------------------------------------------------------------------------


def _verdict(row, mode, rule, kind_label, day):
    """Причина для пересдачи по строке прошлого события или ""."""
    if not row["admitted"]:
        return f"не допущен(а): {kind_label} {day:%d.%m}"

    mark = row["mark"]

    if mark is None:
        return ""

    if mark.kind == MARK_ABSENT:
        return f"не явился(ась): {kind_label} {day:%d.%m}"

    if mark.kind == MARK_FAIL:
        return f"не зачтено: {kind_label} {day:%d.%m}"

    if (
        mode == MODE_SCORE
        and mark.kind == MARK_SCORE
        and mark.score is not None
        and mark.score < rule.pass_score
    ):
        return f"{mark.score} баллов: {kind_label} {day:%d.%m}"

    return ""


def retake_candidates(event, rule=None):
    """Кто может попасть в пересдачу: [{id, name, reason}] по алфавиту.

    Смотрим события этой группы по этому предмету до пересдачи (в том же
    семестре). Решает последнее событие студента: если там всё хорошо,
    пересдача не нужна. Уже пересдававшие (в другом событии пересдачи по
    этому предмету) и уже стоящие в списке этого события не предлагаются.
    """
    rule = rule or AdmissionRule.current()
    semester = semester_of(event.date)
    earlier = ExamEvent.objects.filter(
        group_id=event.group_id, pair_id=event.pair_id,
        kind__in=ADMISSION_KINDS, date__lt=event.date,
    ).select_related("pair").order_by("date", "pk")

    if semester is not None:
        earlier = earlier.filter(date__gte=semester.start_date)

    verdicts = {}
    names = {}

    for prior in earlier:
        mode = result_mode(prior)

        for row in event_rows(prior, rule):
            names[row["id"]] = row["name"]
            verdicts[row["id"]] = _verdict(
                row, mode, rule, prior.kind_label, prior.date
            )

    taken = ExamEntry.objects.filter(
        event__group_id=event.group_id, event__pair_id=event.pair_id,
        event__kind=EXAM_RETAKE,
    )

    if semester is not None:
        taken = taken.filter(event__date__range=(
            semester.start_date, semester.end_date
        ))

    blocked = set(taken.values_list("student_id", flat=True))

    return [
        {"id": student_id, "name": names[student_id], "reason": reason}
        for student_id, reason in sorted(
            verdicts.items(), key=lambda item: names[item[0]].casefold()
        )
        if reason and student_id not in blocked
    ]


def add_to_retake(event, student_ids):
    """Ставит студентов в список пересдачи. Возвращает (число, ошибки)."""
    if not is_retake(event):
        return 0, ["Список есть только у пересдачи."]

    wanted = {int(item) for item in student_ids if str(item).isdigit()}

    if not wanted:
        return 0, ["Никто не выбран."]

    allowed = {item["id"]: item for item in retake_candidates(event)}
    errors = []
    added = []

    with transaction.atomic():
        for student_id in sorted(wanted):
            if student_id not in allowed:
                errors.append(
                    "Студент не подходит для пересдачи: оценка не низкая "
                    "или пересдача уже была."
                )
                continue

            ExamEntry.objects.get_or_create(
                event=event, student_id=student_id,
                defaults={"note": allowed[student_id]["reason"][:NOTE_MAX]},
            )
            added.append(student_id)

    _notify(
        event, added,
        f"Пересдача: {event.pair.pair_name}",
        f"{event.date:%d.%m.%Y}"
        + (f", {event.time_text}" if event.time_text else "")
        + (f", ауд. {event.room}" if event.room else ""),
    )

    return len(added), errors


def remove_from_retake(event, student_id):
    """Убирает студента из списка пересдачи, если оценки за неё ещё нет."""
    entry = event.entries.filter(student_id=student_id).first()

    if entry is None:
        return False, "Студента нет в списке."

    if results_of(event, [student_id]):
        return False, "У студента уже есть результат пересдачи."

    entry.delete()
    _notify(event, [student_id], f"Пересдача отменена: {event.pair.pair_name}")

    return True, ""
