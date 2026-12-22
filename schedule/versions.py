"""Версии расписания группы (раунд 69): срок действия недельного шаблона.

Недельное расписание группы (таблица Day) теперь может иметь несколько
версий. Версия — набор записей Day с одинаковыми valid_from и valid_to:
«с даты по дату» (valid_to пусто — без конца). Версии одной группы не
пересекаются. Между ними может быть разрыв (например, практика): в эти дни
у группы нет пар по расписанию. Расписание, которому срок не задавали,
считается одной версией «с начала без конца» (SCHEDULE_FROM) — всё, что
было до этого раунда, работает как раньше.

Как этим пользоваться:
- читатели расписания по дате отбирают записи через active_q(день) или
  in_force(запись, день);
- редактор правит одну версию (её начало — «ключ» версии);
- «новая версия» копирует выбранную с новой даты на N недель или по дату
  (твоя «экспанда»: неделя копируется на столько дней, сколько введёшь).
"""

from datetime import timedelta

from django.db import transaction
from django.db.models import Q

from .models import SCHEDULE_FROM, Day

ONE_DAY = timedelta(days=1)

NO_VERSION = "Такой версии расписания нет."


# ---------------------------------------------------------------------------
# Отбор по дате
# ---------------------------------------------------------------------------

def active_q(day, prefix=""):
    """Условие для запроса: запись Day действует в этот день."""
    return Q(**{f"{prefix}valid_from__lte": day}) & (
        Q(**{f"{prefix}valid_to__isnull": True})
        | Q(**{f"{prefix}valid_to__gte": day})
    )


def overlap_q(first, last, prefix=""):
    """Условие: запись Day действует хотя бы в один день отрезка."""
    return Q(**{f"{prefix}valid_from__lte": last}) & (
        Q(**{f"{prefix}valid_to__isnull": True})
        | Q(**{f"{prefix}valid_to__gte": first})
    )


def in_force(record, day):
    """То же для уже загруженной записи Day."""
    return record.valid_from <= day and (
        record.valid_to is None or record.valid_to >= day
    )


# ---------------------------------------------------------------------------
# Версии группы
# ---------------------------------------------------------------------------

def list_versions(group_id):
    """Версии группы по дате начала: [{start, end, count}]."""
    found = {}

    for start, end in Day.objects.filter(group_id=group_id).values_list(
        "valid_from", "valid_to"
    ):
        item = found.setdefault(
            start, {"start": start, "end": end, "count": 0}
        )
        item["count"] += 1

        # Записи одной версии заканчиваются одинаково; при расхождении
        # берём самый поздний конец (пустой — «без конца»)
        if item["end"] is not None and (end is None or end > item["end"]):
            item["end"] = end

    return [found[start] for start in sorted(found)]


def current_start(group_id, today):
    """Версия, которую открывать по умолчанию: действующая сегодня, иначе
    ближайшая будущая, иначе последняя. SCHEDULE_FROM, если версий нет."""
    versions = list_versions(group_id)

    if not versions:
        return SCHEDULE_FROM

    for item in versions:
        if item["start"] <= today and (
            item["end"] is None or item["end"] >= today
        ):
            return item["start"]

    future = [item for item in versions if item["start"] > today]

    if future:
        return future[0]["start"]

    return versions[-1]["start"]


def current_starts(group_ids, today):
    """{группа: начало версии по умолчанию} для списка групп одним запросом
    (правило то же, что у current_start). Групп без записей в словаре нет."""
    spans = {}

    for group_id, start, end in Day.objects.filter(
        group_id__in=group_ids
    ).values_list("group_id", "valid_from", "valid_to").distinct():
        spans.setdefault(group_id, []).append((start, end))

    result = {}

    for group_id, items in spans.items():
        items.sort()
        chosen = None

        for start, end in items:
            if start <= today and (end is None or end >= today):
                chosen = start
                break

        if chosen is None:
            future = [start for start, _end in items if start > today]
            chosen = future[0] if future else items[-1][0]

        result[group_id] = chosen

    return result


def version_at(group_id, start):
    """Версия группы с этим началом или None."""
    for item in list_versions(group_id):
        if item["start"] == start:
            return item

    return None


def date_text(day):
    return f"{day:%d.%m.%Y}"


def range_text(start, end):
    """Подпись срока: «01.09.2026 — 20.12.2026», «с 05.01.2027», «без срока»."""
    if start == SCHEDULE_FROM and end is None:
        return "без срока"

    first = "с начала" if start == SCHEDULE_FROM else date_text(start)

    if end is None:
        return f"с {date_text(start)}" if start != SCHEDULE_FROM else first

    return f"{first} — {date_text(end)}"


def end_after_weeks(start, weeks):
    """Последний день версии, которая идёт weeks недель с даты start."""
    return start + timedelta(days=7 * weeks - 1)


# ---------------------------------------------------------------------------
# Изменения версий. Каждая функция возвращает (получилось, сообщение).
# ---------------------------------------------------------------------------

def _copy_rows(rows, start, end):
    Day.objects.bulk_create([
        Day(
            group_id=row.group_id, pair_id=row.pair_id,
            pair_number=row.pair_number, weekday_id=row.weekday_id,
            room=row.room, week=row.week, valid_from=start, valid_to=end,
        )
        for row in rows
    ])


def create_version(group_id, source_start, start, end):
    """Новая версия — копия версии source_start, действующая с start до end
    (end пусто — до следующей версии или без конца).

    Если start попадает внутрь другой версии, та заканчивается накануне, а
    если новая версия короче неё — её «хвост» после новой остаётся копией.
    """
    versions = list_versions(group_id)
    source = next((v for v in versions if v["start"] == source_start), None)

    if source is None:
        return False, NO_VERSION

    if start < SCHEDULE_FROM + ONE_DAY:
        return False, "Дата начала слишком ранняя."

    if end is not None and end < start:
        return False, "Конец версии раньше её начала."

    if any(v["start"] == start for v in versions):
        return False, "С этой даты версия уже есть."

    later = [v for v in versions if v["start"] > start]

    if later:
        following = later[0]["start"]

        if end is None:
            end = following - ONE_DAY
        elif end >= following:
            return False, (
                "Версия заходит на следующую, которая начинается "
                f"{date_text(following)}. Закончи её раньше."
            )

    covering = next(
        (
            v for v in versions
            if v["start"] < start and (v["end"] is None or v["end"] >= start)
        ),
        None,
    )

    with transaction.atomic():
        rows = list(Day.objects.filter(
            group_id=group_id, valid_from=source_start
        ))
        covering_rows = []

        if covering is not None:
            covering_rows = list(Day.objects.filter(
                group_id=group_id, valid_from=covering["start"]
            ))
            Day.objects.filter(
                group_id=group_id, valid_from=covering["start"]
            ).update(valid_to=start - ONE_DAY)

        _copy_rows(rows, start, end)

        if (
            covering is not None and end is not None
            and (covering["end"] is None or covering["end"] > end)
        ):
            _copy_rows(covering_rows, end + ONE_DAY, covering["end"])

    text = f"Версия {range_text(start, end)} создана."

    if covering is not None:
        text += (
            f" Предыдущая версия теперь заканчивается "
            f"{date_text(start - ONE_DAY)}."
        )

    return True, text


def set_range(group_id, start, new_start, new_end):
    """Меняет срок версии (её начало — start). Версии не должны пересекаться."""
    versions = list_versions(group_id)

    if not any(v["start"] == start for v in versions):
        return False, NO_VERSION

    if new_end is not None and new_end < new_start:
        return False, "Конец версии раньше её начала."

    # «С начала» (пустая дата) — это сама SCHEDULE_FROM; раньше неё нельзя
    if (
        new_start != start and new_start != SCHEDULE_FROM
        and new_start < SCHEDULE_FROM + ONE_DAY
    ):
        return False, "Дата начала слишком ранняя."

    for other in versions:
        if other["start"] == start:
            continue

        other_end = other["end"]
        before = other_end is not None and other_end < new_start
        after = new_end is not None and new_end < other["start"]

        if not (before or after):
            return False, (
                f"Срок пересекается с версией {range_text(other['start'], other_end)}."
            )

    Day.objects.filter(group_id=group_id, valid_from=start).update(
        valid_from=new_start, valid_to=new_end
    )

    return True, f"Срок версии: {range_text(new_start, new_end)}."


def delete_version(group_id, start):
    """Удаляет версию. Единственную версию удалить нельзя."""
    versions = list_versions(group_id)

    if not any(v["start"] == start for v in versions):
        return False, NO_VERSION

    if len(versions) < 2:
        return False, (
            "Единственную версию удалить нельзя: очисти ячейки в редакторе."
        )

    deleted, _ = Day.objects.filter(
        group_id=group_id, valid_from=start
    ).delete()

    return True, f"Версия удалена (записей: {deleted})."
