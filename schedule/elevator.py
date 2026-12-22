"""«Элеватор»: перевод групп на следующий курс (раунд 81).

Решено так (ответы C15.4–C15.5): группа не пересоздаётся, а переименовывается
в новый код с курсом +1 (ПО-107 → ПО-207); студенты, оценки и история
остаются у той же группы. Ничего не архивируется. Переход запускает админ
и подтверждает вручную, увидев список «было → станет».

Что делает переход с группой:

* курс +1 и первая цифра названия +1 (ПО-107 → ПО-207);
* группа последнего курса (дальше курса в таблице курсов нет) не переводится
  и по умолчанию остаётся как есть (ничего не архивируется). Но её код
  занимает место: ПО-307 при переходе станет ПО-407, а ПО-407 уже есть.
  Поэтому для выпускной группы можно выбрать «Выпустить»: к названию
  добавляется год («ПО-407 (вып. 2027)»), код освобождается, студенты и
  история остаются у той же группы;
* группа, которую админ пометил «Остаётся» (например, целиком осталась на
  второй год), не переводится;
* название не по образцу или не совпадающее с курсом сайт не трогает
  и просит поправить вручную;
* если после перевода два названия совпали бы (ПО-207 уже есть и остаётся),
  применить нельзя, пока админ не разрешит конфликт.

Куратор, смена, кабинет, предметы группы и расписание не меняются. Весь
переход — одна транзакция; его можно отменить, пока группы не изменили
вручную (отдельные студенты-второгодники пока не поддерживаются).
"""

import hashlib
from collections import Counter
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .group_names import check_group_name, is_standard_name
from .models import (
    TRANSITION_APPLIED,
    TRANSITION_ROLLED_BACK,
    Course,
    Group,
    GroupTransition,
)

MOVE = "move"
STAY = "stay"
GRADUATE = "graduate"

# Если переход уже был недавно, повторить его случайно легко: нужно ещё
# одно подтверждение
RECENT_DAYS = 200
NAME_MAX = 100

KIND_MOVE = "move"
KIND_LAST = "last"          # последний курс: выпуск
KIND_ODD = "odd"            # название не по образцу
KIND_STAYS = "stays"        # админ оставил группу на курсе


class ElevatorError(Exception):
    """Переход нельзя выполнить (текст для человека)."""


def _renamed(name):
    """Название на курс старше: ПО-107 → ПО-207."""
    return name[:3] + str(int(name[3]) + 1) + name[4:]


def graduated_name(name, year):
    """«ПО-407» → «ПО-407 (вып. 2027)»."""
    return f"{name} (вып. {year})"


def _entry(group, courses, chosen, year):
    name = group.group_name
    course = group.group_course_id
    odd = not (
        is_standard_name(name) and int(name[3]) == course
    )
    entry = {
        "group_id": group.pk, "old_name": name, "old_course": course,
        "new_name": name, "new_course": course, "kind": KIND_MOVE,
        "action": STAY, "note": "", "problem": "", "can_move": False,
        "can_graduate": False,
    }

    if odd:
        entry["kind"] = KIND_ODD
        entry["note"] = (
            "название не по образцу «ПО-107» или не совпадает с курсом: "
            "переименуйте и перенесите вручную"
        )

        return entry

    if course + 1 not in courses:
        entry["kind"] = KIND_LAST
        entry["can_graduate"] = True
        entry["note"] = "последний курс: по умолчанию остаётся как есть"

        if chosen == GRADUATE:
            entry["action"] = GRADUATE
            entry["new_name"] = graduated_name(name, year)
            entry["note"] = "выпуск: к названию добавится год, код освободится"

        return entry

    entry["can_move"] = True
    entry["new_name"] = _renamed(name)
    entry["new_course"] = course + 1
    entry["action"] = chosen if chosen in (MOVE, STAY) else MOVE

    if entry["action"] == STAY:
        entry["kind"] = KIND_STAYS
        entry["note"] = "остаётся на курсе по решению администратора"
        entry["new_name"] = name
        entry["new_course"] = course

    return entry


def build_plan(choices=None, year=None):
    """План перехода: {"entries": [...], "problems": [...], "movers": n,
    "stayers": n, "signature": "…"}.

    choices — {id группы (строкой): "move" или "stay"}; не указанные
    переводятся, если их можно перевести.
    """
    choices = {str(key): value for key, value in (choices or {}).items()}
    year = year or timezone.localdate().year
    courses = set(Course.objects.values_list("course_id", flat=True))
    groups = Group.objects.order_by("-group_course_id", "group_name", "group_id")
    entries = [
        _entry(group, courses, choices.get(str(group.pk)), year) for group in groups
    ]

    final = Counter(entry["new_name"] for entry in entries)
    holders = {
        entry["old_name"]: entry for entry in entries
        if entry["action"] == STAY
    }
    problems = []

    for entry in entries:
        if entry["action"] not in (MOVE, GRADUATE):
            continue

        try:
            if entry["action"] == MOVE:
                check_group_name(entry["new_name"], entry["new_course"])
            elif len(entry["new_name"]) > NAME_MAX:
                raise ValueError("название получилось слишком длинным")
        except ValueError as exc:
            entry["problem"] = str(exc)
        else:
            if final[entry["new_name"]] > 1:
                entry["problem"] = (
                    f"после перехода название «{entry['new_name']}» "
                    f"совпало бы с другой группой"
                )
                holder = holders.get(entry["new_name"])

                if holder is not None and holder["can_graduate"]:
                    entry["problem"] += (
                        ": это выпускная группа, выберите для неё «Выпустить»"
                    )

        if entry["problem"]:
            problems.append(f"{entry['old_name']}: {entry['problem']}")

    movers = sum(1 for entry in entries if entry["action"] == MOVE)
    graduates = sum(1 for entry in entries if entry["action"] == GRADUATE)

    return {
        "entries": entries,
        "problems": problems,
        "movers": movers,
        "graduates": graduates,
        "stayers": len(entries) - movers - graduates,
        "signature": signature(entries),
    }


def signature(entries):
    """Отпечаток плана: по нему видно, что админ подтверждает то, что видел."""
    text = "|".join(
        f"{e['group_id']}:{e['old_name']}:{e['old_course']}:{e['action']}:"
        f"{e['new_name']}"
        for e in entries
    )

    return hashlib.sha1(text.encode()).hexdigest()[:16]


def recent_transition():
    """Недавний выполненный переход (или None) — повод спросить дважды."""
    since = timezone.now() - timedelta(days=RECENT_DAYS)

    return GroupTransition.objects.filter(
        status=TRANSITION_APPLIED, created_at__gte=since
    ).first()


def apply_plan(plan, user):
    """Выполняет переход по плану. Возвращает GroupTransition.

    ElevatorError — план нельзя выполнить (конфликт, группа изменилась).
    """
    if plan["problems"]:
        raise ElevatorError("в плане есть конфликты: " + "; ".join(plan["problems"]))

    movers = [
        entry for entry in plan["entries"]
        if entry["action"] in (MOVE, GRADUATE)
    ]

    if not movers:
        raise ElevatorError("не выбрано ни одной группы для перевода или выпуска")

    with transaction.atomic():
        groups = {
            group.pk: group
            for group in Group.objects.select_for_update().filter(
                pk__in=[entry["group_id"] for entry in movers]
            )
        }
        items = []

        # Сначала выпускные (код освобождается), потом старшие курсы: так
        # названия не совпадают даже на миг
        for entry in sorted(
            movers, key=lambda e: (e["action"] != GRADUATE, -e["old_course"])
        ):
            group = groups.get(entry["group_id"])

            if (
                group is None or group.group_name != entry["old_name"]
                or group.group_course_id != entry["old_course"]
            ):
                raise ElevatorError(
                    f"группа «{entry['old_name']}» изменилась, пока вы смотрели "
                    f"список: обновите страницу"
                )

            group.group_name = entry["new_name"]
            group.group_course_id = entry["new_course"]
            group.save(update_fields=["group_name", "group_course"])
            items.append({
                "group_id": group.pk,
                "old_name": entry["old_name"], "new_name": entry["new_name"],
                "old_course": entry["old_course"],
                "new_course": entry["new_course"],
                "kind": entry["action"],
            })

        return GroupTransition.objects.create(
            user=user if getattr(user, "pk", None) else None,
            user_name=(user.get_username() if user else "")[:150],
            items=items,
            stayed=plan["stayers"],
        )


def last_applied():
    return GroupTransition.objects.filter(
        status=TRANSITION_APPLIED
    ).order_by("-transition_id").first()


def undo(transition, user, dry_run=False):
    """Отмена перехода: возвращает названия и курсы.

    Только последнего из выполненных. Группа, которую после перехода
    переименовали или перевели вручную, не трогается. Возвращает
    {"restored": [старые названия], "kept": [названия]}.
    """
    with transaction.atomic():
        locked = GroupTransition.objects.select_for_update().filter(
            pk=transition.pk
        ).first()

        if locked is None or locked.status != TRANSITION_APPLIED:
            raise ElevatorError("этот переход не выполнен или уже отменён")

        newer = GroupTransition.objects.filter(
            status=TRANSITION_APPLIED, transition_id__gt=locked.pk
        ).first()

        if newer is not None:
            raise ElevatorError(
                f"сначала отмените более поздний переход №{newer.pk}: "
                f"отменять можно только с последнего"
            )

        restored, kept = [], []
        groups = {
            group.pk: group for group in Group.objects.select_for_update().filter(
                pk__in=[item["group_id"] for item in locked.items]
            )
        }

        # Младшие курсы первыми: названия не совпадают даже на миг
        for item in sorted(locked.items, key=lambda i: i["old_course"]):
            group = groups.get(item["group_id"])

            if (
                group is None or group.group_name != item["new_name"]
                or group.group_course_id != item["new_course"]
            ):
                if group is None:
                    kept.append(f"{item['new_name']} (группы нет)")
                elif group.group_name != item["new_name"]:
                    kept.append(
                        f"{item['new_name']} (сейчас {group.group_name})"
                    )
                else:
                    kept.append(item["new_name"])

                continue

            restored.append(item["old_name"])

            if not dry_run:
                group.group_name = item["old_name"]
                group.group_course_id = item["old_course"]
                group.save(update_fields=["group_name", "group_course"])

        if not dry_run:
            locked.status = TRANSITION_ROLLED_BACK
            locked.rolled_back_at = timezone.now()
            locked.rolled_back_by = (user.get_username() if user else "")[:150]
            locked.rollback_note = (
                f"возвращено групп: {len(restored)}"
                + (f"; не тронуты (изменены вручную): {', '.join(kept)}" if kept else "")
            )
            locked.save()

    return {"restored": restored, "kept": kept}


def summary_text(transition):
    """Строка для журнала и списка."""
    graduated = sum(
        1 for item in transition.items if item.get("kind") == GRADUATE
    )
    moved = len(transition.items) - graduated
    text = f"переведено групп: {moved}"

    if graduated:
        text += f", выпущено: {graduated}"

    return f"{text}, осталось на месте: {transition.stayed}"
