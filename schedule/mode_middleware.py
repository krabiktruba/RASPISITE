"""Запоминает режим «Расписание | Дневник» у администратора и преподавателя.

Студенту режим запоминают сами страницы (только его группа, см. views), а
здесь — всем остальным: страница раздела «Расписание» ставит режим
«расписание», страница раздела «Дневник» — «дневник». По режиму общие
страницы (карточки, календарь) выбирают, куда вести ссылки (см. links.py).
"""

from .access import ROLE_STUDENT, user_role
from .context import zone_of
from .modes import MODE_DIARY, MODE_SCHEDULE, remember_mode

ZONE_MODES = {"schedule": MODE_SCHEDULE, "diary": MODE_DIARY}


class RememberModeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        if request.method != "GET" or response.status_code != 200:
            return response

        user = getattr(request, "user", None)
        match = getattr(request, "resolver_match", None)

        if user is None or not user.is_authenticated or match is None:
            return response

        mode = ZONE_MODES.get(zone_of(match.url_name)[0])

        if mode and user_role(user) != ROLE_STUDENT:
            remember_mode(request, response, mode)

        return response
