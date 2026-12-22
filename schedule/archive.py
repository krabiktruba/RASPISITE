"""Архив выпускников и срок хранения (раунд 85).

Выпущенная группа — это группа, которую «элеватор» пометил «Выпустить»: к её
названию добавлен год («ПО-407 (вып. 2027)»). Отдельного признака в базе нет,
год берётся из названия. Студенты и оценки остаются у группы как были.
Сайт ничего не удаляет и не скрывает сам: страница показывает, у каких групп
срок хранения (настройка «archive_years») вышел, решение за администратором.
"""

from . import site_settings
from .archive_names import graduated_year, keep_until
from .models import ROLE_STUDENT, Group, Profile


def rows(today):
    """Выпущенные группы: новые сверху; у каждой год, студенты, срок хранения."""
    years = site_settings.get(site_settings.ARCHIVE_YEARS)
    counts = {}

    for group_id in Profile.objects.filter(
        role=ROLE_STUDENT, group__isnull=False
    ).values_list("group_id", flat=True):
        counts[group_id] = counts.get(group_id, 0) + 1

    result = []

    for group in Group.objects.filter(group_name__contains="(вып. "):
        year = graduated_year(group.group_name)

        if year is None:
            continue

        until = keep_until(year, years)
        result.append({
            "group": group,
            "year": year,
            "students": counts.get(group.pk, 0),
            "keep_until": until,
            "expired": today.year > until,
        })

    result.sort(key=lambda row: (-row["year"], row["group"].group_name))

    return result
