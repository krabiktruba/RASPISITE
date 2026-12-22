"""Ссылки, которые зависят от режима «Расписание | Дневник».

Правило: в режиме «Расписание» имена ведут на страницы расписания, в режиме
«Дневник» — на страницы дневника. Режим определяет раздел, в котором открыта
страница; на общих страницах (карточки, календарь, справка) берётся режим,
запомненный в cookie (см. modes.py), а без него — расписание.

Если в режиме «Дневник» у человека нет права открыть дневник нужной группы,
ссылка ведёт на расписание этой группы: мёртвых ссылок не бывает.
"""

from urllib.parse import urlencode

from django.urls import reverse

from .access import (
    ROLE_ADMIN,
    ROLE_STUDENT,
    ROLE_TEACHER,
    own_group_id,
    own_teacher_id,
    user_role,
)
from .context import zone_of
from .modes import MODE_DIARY, MODE_SCHEDULE, read_mode


def page_mode(request):
    """Режим ссылок на этой странице: «schedule» или «diary»."""
    match = getattr(request, "resolver_match", None)
    zone, _label = zone_of(match.url_name if match else None)

    if zone == "schedule":
        return MODE_SCHEDULE

    if zone == "diary":
        return MODE_DIARY

    return read_mode(request)


def _diary_group_ids(request):
    """Группы, дневник которых может открыть пользователь (кэш на запрос).

    None — любые (администратор).
    """
    if hasattr(request, "_diary_group_ids"):
        return request._diary_group_ids

    user = request.user
    role = user_role(user)

    if role == ROLE_ADMIN:
        ids = None
    elif role == ROLE_TEACHER:
        from diary.lessons import teacher_group_ids

        ids = teacher_group_ids(own_teacher_id(user))
    elif role == ROLE_STUDENT:
        group_id = own_group_id(user)
        ids = {group_id} if group_id else set()
    else:
        ids = set()

    request._diary_group_ids = ids

    return ids


def _query(**params):
    params = {key: value for key, value in params.items() if value}

    return "?" + urlencode(params) if params else ""


def schedule_group_url(group_id, date_iso=""):
    return reverse("group_schedule", kwargs={"group_id": group_id}) + _query(
        date=date_iso
    )


def diary_group_url(request, group_id, date_iso=""):
    """Дневник группы или None, если пользователю он недоступен."""
    ids = _diary_group_ids(request)

    if ids is not None and group_id not in ids:
        return None

    # Студенту открывается его собственный дневник, а не таблица группы
    if user_role(request.user) == ROLE_STUDENT:
        return reverse("diary_home") + _query(date=date_iso)

    return reverse("diary_group", kwargs={"group_id": group_id}) + _query(
        date=date_iso
    )


def group_url(request, group_id, date_iso="", mode=None):
    """Куда ведёт имя группы в текущем режиме."""
    mode = mode or page_mode(request)

    if mode == MODE_DIARY:
        url = diary_group_url(request, group_id, date_iso)

        if url:
            return url

    return schedule_group_url(group_id, date_iso)


def teacher_url(request, teacher_id, date_iso="", mode=None):
    """Куда ведёт имя преподавателя: расписание или (в дневнике) карточка.

    У преподавателя нет собственной страницы дневника, поэтому в режиме
    «Дневник» имя ведёт в его карточку: группы и предметы.
    """
    mode = mode or page_mode(request)

    if mode == MODE_DIARY:
        return reverse("teacher_card", kwargs={"teacher_id": teacher_id})

    return reverse("teachers") + _query(teacher=teacher_id, date=date_iso)


def student_url(user_id):
    """Студент: карточка (одна и та же в обоих режимах)."""
    return reverse("student_card", kwargs={"user_id": user_id})
