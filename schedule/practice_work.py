"""Практика: дневник по дням, отчёт, картинки, оценка (раунд 76).

Дневник и отчёт пишет студент (администратор может править всё), читают их
студент, администратор и руководитель практики от колледжа; руководитель
ещё и оценивает отчёт. Оценка — баллы 0–100 с комментарием, отдельно от
предметов.
"""

import base64
import binascii
import re
from datetime import date, timedelta

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from . import rich_text
from .access import ROLE_ADMIN, full_name, own_teacher_id, user_role
from .docx_io import build_docx
from .image_info import sniff_image
from .models import (
    NOTE_PRACTICE,
    PRACTICE_ENTRY_BODY_MAX,
    PRACTICE_ENTRY_TITLE_MAX,
    PRACTICE_GRADE_NOTE_MAX,
    PRACTICE_IMAGE_MAX_BYTES,
    PRACTICE_IMAGES_MAX,
    PRACTICE_REPORT_MAX,
    PracticeAssignment,
    PracticeDiaryEntry,
    PracticeImage,
    PracticeReport,
)
from .notifications import notify, users_of_teachers
from .practice import (  # noqa: F401
    REPORT_LABELS,
    STATE_DRAFT,
    STATE_GRADED,
    STATE_NONE,
    STATE_SUBMITTED,
    clean_text,
    report_state,
)

WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
KEEP_UNUSED_IMAGES_DAYS = 1

_DATA_IMAGE = re.compile(
    r"^data:image/(?:png|jpeg|jpg|gif);base64,([A-Za-z0-9+/=\s]+)$"
)


def day_text(day):
    return f"{day:%d.%m.%Y}"


def weekday_text(day):
    return WEEKDAYS[day.weekday()]


# ---------------------------------------------------------------------------
# Права
# ---------------------------------------------------------------------------


def is_admin(user):
    return user_role(user) == ROLE_ADMIN


def is_owner(user, assignment):
    return user.is_authenticated and assignment.student_id == user.pk


def is_supervisor(user, assignment):
    teacher_id = own_teacher_id(user)
    supervisor = assignment.effective_supervisor

    return bool(teacher_id and supervisor and supervisor.pk == teacher_id)


def can_view(user, assignment):
    """Студент, администратор и руководитель практики этого студента."""
    return (
        is_admin(user) or is_owner(user, assignment)
        or is_supervisor(user, assignment)
    )


def can_write(user, assignment):
    """Дневник и отчёт пишет студент; администратор может править."""
    return is_admin(user) or is_owner(user, assignment)


def can_grade(user, assignment):
    return is_admin(user) or is_supervisor(user, assignment)


def work_url(assignment):
    return reverse(
        "practice_work", kwargs={"assignment_id": assignment.pk}
    )


def student_name(assignment):
    student = assignment.student

    return (
        full_name(student, getattr(student, "profile", None))
        or student.get_username()
    )


# ---------------------------------------------------------------------------
# Дневник
# ---------------------------------------------------------------------------


def clean_body(text):
    """Описание записи: переносы строк сохраняются, лишнее убирается."""
    lines = [
        line.rstrip() for line in (text or "").replace("\r\n", "\n")
        .replace("\r", "\n").split("\n")
    ]
    out = []

    for line in lines:
        if not line and out and not out[-1]:
            continue

        out.append(line)

    return "\n".join(out).strip()


def parse_day(raw):
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


def suggest_date(assignment):
    """Дата новой записи: следующий день после последней записи дневника.

    Если записей нет — первый день практики студента. Если последняя
    запись на конец практики, предлагается первый свободный день.
    """
    start, end = assignment.effective_start, assignment.effective_end
    taken = set(
        assignment.diary_entries.values_list("entry_date", flat=True)
    )

    if not taken:
        return start

    candidate = max(taken) + timedelta(days=1)

    if start <= candidate <= end:
        return candidate

    day = start

    while day <= end:
        if day not in taken:
            return day

        day += timedelta(days=1)

    return end


def check_entry(assignment, title, day, body, exclude=None):
    """Ошибки записи дневника (пустой список — всё хорошо)."""
    errors = []

    if not title:
        errors.append("Название: напиши, чем занимался.")
    elif len(title) > PRACTICE_ENTRY_TITLE_MAX:
        errors.append(
            f"Название: не длиннее {PRACTICE_ENTRY_TITLE_MAX} знаков "
            f"(сейчас {len(title)})."
        )

    if day is None:
        errors.append("Дата: выбери день в календаре.")
    else:
        start, end = assignment.effective_start, assignment.effective_end

        if not start <= day <= end:
            errors.append(
                f"Дата: практика идёт с {day_text(start)} по {day_text(end)}."
            )
        else:
            clash = assignment.diary_entries.filter(entry_date=day)

            if exclude is not None:
                clash = clash.exclude(pk=exclude)

            if clash.exists():
                errors.append(
                    f"На {day_text(day)} запись уже есть: открой её и "
                    f"поправь, одна запись на день."
                )

    if not body:
        errors.append("Описание: напиши, что было сделано за день.")
    elif len(body) > PRACTICE_ENTRY_BODY_MAX:
        errors.append(
            f"Описание: не длиннее {PRACTICE_ENTRY_BODY_MAX} знаков "
            f"(сейчас {len(body)})."
        )

    return errors


def entry_values(post):
    """Очищенные значения формы записи: (название, дата, описание)."""
    return (
        clean_text(post.get("title")),
        parse_day(post.get("date")),
        clean_body(post.get("body")),
    )


def save_entry(assignment, user, post, entry=None):
    """Создаёт или правит запись. Возвращает (запись, ошибки)."""
    title, day, body = entry_values(post)
    errors = check_entry(
        assignment, title, day, body, exclude=entry.pk if entry else None
    )

    if errors:
        return None, errors

    if entry is None:
        entry = PracticeDiaryEntry(assignment=assignment, author=user)

    entry.title = title
    entry.entry_date = day
    entry.body = body
    entry.save()

    return entry, []


def diary_rows(assignment):
    """Записи дневника по датам с днём недели."""
    return [
        {"entry": entry, "weekday": weekday_text(entry.entry_date)}
        for entry in assignment.diary_entries.all()
    ]


# ---------------------------------------------------------------------------
# Картинки
# ---------------------------------------------------------------------------


def store_image(assignment, data):
    """Сохраняет картинку. Возвращает (картинка, ошибка)."""
    data = bytes(data or b"")

    if not data:
        return None, "Файл пустой."

    if len(data) > PRACTICE_IMAGE_MAX_BYTES:
        return None, (
            f"Картинка больше {PRACTICE_IMAGE_MAX_BYTES // (1024 * 1024)} МБ."
        )

    info = sniff_image(data)

    if info is None:
        return None, "Нужна картинка PNG, JPEG или GIF."

    if assignment.images.count() >= PRACTICE_IMAGES_MAX:
        return None, (
            f"В отчёте уже {PRACTICE_IMAGES_MAX} картинок, это предел."
        )

    image = PracticeImage.objects.create(
        assignment=assignment, content=data, content_type=info[0],
        size=len(data),
    )

    return image, ""


def image_url(image):
    return rich_text.IMAGE_URL.format(image.pk)


def image_handler(assignment):
    """Что делать с картинкой из присланного HTML.

    Своя картинка этого студента остаётся; картинка data: (вставка из
    буфера) сохраняется в базу и получает адрес сайта; всё остальное
    (чужие адреса, файлы на компьютере) отбрасывается.
    """
    own = set(assignment.images.values_list("pk", flat=True))
    state = {"stored": {}}

    def handle(src):
        number = rich_text.image_id_of(src)

        if number is not None:
            return src if number in own else None

        found = _DATA_IMAGE.match(src or "")

        if not found:
            return None

        key = src

        if key in state["stored"]:
            return state["stored"][key]

        try:
            data = base64.b64decode(re.sub(r"\s+", "", found.group(1)))
        except (binascii.Error, ValueError):
            return None

        image, _error = store_image(assignment, data)
        result = image_url(image) if image else None
        state["stored"][key] = result

        return result

    return handle


def prune_images(assignment, keep_ids):
    """Удаляет давно загруженные картинки, которых нет в тексте отчёта."""
    border = timezone.now() - timedelta(days=KEEP_UNUSED_IMAGES_DAYS)
    assignment.images.filter(created_at__lt=border).exclude(
        pk__in=list(keep_ids)
    ).delete()


# ---------------------------------------------------------------------------
# Отчёт
# ---------------------------------------------------------------------------


def get_report(assignment):
    return PracticeReport.objects.filter(assignment=assignment).first()


def save_report(assignment, raw_html):
    """Очищает и сохраняет текст отчёта. Возвращает (отчёт, ошибки)."""
    raw_html = raw_html or ""

    if len(raw_html) > PRACTICE_REPORT_MAX * 4:
        return None, ["Отчёт слишком большой: сократи текст или картинки."]

    with transaction.atomic():
        blocks = rich_text.parse(raw_html, image_handler(assignment))
        clean = rich_text.to_html(blocks)

        if len(clean) > PRACTICE_REPORT_MAX:
            transaction.set_rollback(True)

            return None, ["Отчёт слишком большой: сократи текст."]

        report, _created = PracticeReport.objects.get_or_create(
            assignment=assignment
        )
        report.body = clean
        report.edited_at = timezone.now()
        report.save(update_fields=["body", "edited_at"])
        prune_images(
            assignment, rich_text.image_ids(rich_text.parse(clean))
        )

    return report, []


def submit_report(assignment, report):
    """Сдаёт отчёт руководителю. Возвращает (ошибка или "", уведомлений)."""
    if report_state(report) == STATE_NONE:
        return "Отчёт пустой: сначала напиши текст.", 0

    report.submitted_at = timezone.now()
    report.save(update_fields=["submitted_at"])
    supervisor = assignment.effective_supervisor
    sent = 0

    if supervisor is not None:
        sent = notify(
            users_of_teachers(supervisor), NOTE_PRACTICE,
            f"Практика: отчёт сдан — {student_name(assignment)}",
            f"{assignment.practice.name}. Откройте отчёт и поставьте оценку.",
            url=reverse(
                "practice_report", kwargs={"assignment_id": assignment.pk}
            ),
            on_date=timezone.localdate(),
        )

    return "", sent


def grade_report(assignment, user, score_raw, comment_raw):
    """Оценка отчёта. Пустой балл снимает оценку. (отчёт, ошибки)."""
    comment = clean_text(comment_raw)
    score_raw = (score_raw or "").strip()
    errors = []
    score = None

    if score_raw:
        if not score_raw.isdigit() or not 0 <= int(score_raw) <= 100:
            errors.append("Оценка: целое число баллов от 0 до 100.")
        else:
            score = int(score_raw)

    if len(comment) > PRACTICE_GRADE_NOTE_MAX:
        errors.append(
            f"Комментарий: не длиннее {PRACTICE_GRADE_NOTE_MAX} знаков."
        )

    existing = get_report(assignment)

    if score is not None and report_state(existing) == STATE_NONE:
        errors.append("Оценить можно, когда студент написал отчёт.")

    if errors:
        return None, errors

    report, _created = PracticeReport.objects.get_or_create(
        assignment=assignment
    )
    before = report.score
    report.score = score
    report.grade_comment = comment
    report.graded_by = user if score is not None else None
    report.graded_at = timezone.now() if score is not None else None
    report.save(
        update_fields=["score", "grade_comment", "graded_by", "graded_at"]
    )

    if score is not None and score != before:
        notify(
            [assignment.student], NOTE_PRACTICE,
            f"Практика: оценка за отчёт — {score}",
            comment or assignment.practice.name,
            url=work_url(assignment), on_date=timezone.localdate(),
        )

    return report, []


# ---------------------------------------------------------------------------
# Итоги практики студента
# ---------------------------------------------------------------------------


def practice_results(student):
    """Практики студента для итогов: оценка отдельной строкой, не в среднем.

    Только практики, где студенту назначено предприятие, по датам. Оценка
    практики стоит по шкале 0–100 и в средние по предметам не входит.
    """
    items = (
        PracticeAssignment.objects.filter(student=student)
        .exclude(company="")
        .select_related(
            "practice", "practice__group", "practice__supervisor",
            "supervisor", "report",
        )
        .order_by("practice__start_date", "pk")
    )
    results = []

    for item in items:
        report = getattr(item, "report", None)
        state = report_state(report)
        results.append({
            "item": item,
            "name": item.practice.name,
            "company": item.company,
            "start": item.effective_start,
            "end": item.effective_end,
            "state": state,
            "label": REPORT_LABELS[state],
            "score": report.score if report else None,
            "comment": report.grade_comment if report else "",
            "url": work_url(item),
        })

    return results


# ---------------------------------------------------------------------------
# Word
# ---------------------------------------------------------------------------


def report_lines(assignment):
    """Шапка отчёта в Word: кто, где, когда."""
    practice = assignment.practice
    supervisor = assignment.effective_supervisor
    lines = [
        ("Студент", student_name(assignment)),
        ("Группа", practice.group.group_name),
        ("Практика", practice.name),
        (
            "Сроки",
            (
                f"{day_text(assignment.effective_start)} — "
                f"{day_text(assignment.effective_end)}"
            ),
        ),
    ]

    if assignment.company:
        lines.append(("Предприятие", assignment.company))

    if assignment.address:
        lines.append(("Адрес", assignment.address))

    if assignment.boss:
        boss = assignment.boss + (
            f", {assignment.boss_post}" if assignment.boss_post else ""
        )
        lines.append(("Руководитель от предприятия", boss))

    if supervisor is not None:
        lines.append(("Руководитель от колледжа", supervisor.teacher_name))

    return lines


def _lines(text):
    """Строки описания как куски абзаца с переносами между ними."""
    runs = []

    for number, line in enumerate((text or "").split("\n")):
        if number:
            runs.append(rich_text.Run("br"))

        if line:
            runs.append(rich_text.Run("text", text=line))

    return runs


def _cell(runs):
    return rich_text.Cell(blocks=[rich_text.Block("p", runs=runs)])


def diary_blocks(assignment, heading=True):
    """Дневник как блоки документа: заголовок и таблица «дата, название, описание»."""
    entries = list(assignment.diary_entries.all())

    if not entries:
        return []

    head = [
        rich_text.Cell(
            header=True,
            blocks=[rich_text.Block("p", runs=[rich_text.Run("text", text=title)])],
        )
        for title in ("Дата", "Название", "Описание")
    ]
    rows = [head]

    for entry in entries:
        rows.append([
            _cell([rich_text.Run(
                "text",
                text=f"{day_text(entry.entry_date)} ({weekday_text(entry.entry_date)})",
            )]),
            _cell(_lines(entry.title)),
            _cell(_lines(entry.body)),
        ])

    blocks = []

    if heading:
        blocks.append(rich_text.Block(
            "h", level=2, runs=[rich_text.Run("text", text="Дневник практики")]
        ))

    blocks.append(rich_text.Block("table", rows=rows, widths=[17, 28, 55]))

    return blocks


def has_diary(assignment):
    return assignment.diary_entries.exists()


def _images_for(assignment, blocks):
    ids = rich_text.image_ids(blocks)
    images = {
        image.pk: (bytes(image.content), image.content_type)
        for image in assignment.images.filter(pk__in=ids)
    }

    return lambda src: images.get(rich_text.image_id_of(src))


def report_docx(assignment, report, diary=True):
    """Байты .docx: шапка, текст отчёта и (если есть) дневник на новой странице."""
    blocks = rich_text.parse(report.body if report else "")
    written = report_state(report) != STATE_NONE
    title = "Отчёт по практике"

    if diary and has_diary(assignment):
        if written:
            blocks.append(rich_text.Block("pagebreak"))
        else:
            title = "Дневник практики"

        blocks.extend(diary_blocks(assignment, heading=written))

    return build_docx(
        blocks, _images_for(assignment, blocks), title=title,
        lines=report_lines(assignment),
    )


def diary_docx(assignment):
    """Байты .docx только с дневником практики."""
    blocks = diary_blocks(assignment, heading=False)

    return build_docx(
        blocks, None, title="Дневник практики", lines=report_lines(assignment)
    )


def docx_filename(assignment, kind="Отчёт"):
    name = re.sub(r"[^\w\-]+", "_", student_name(assignment)).strip("_")

    return f"{kind}_практика_{name or assignment.pk}.docx"
