"""Плавающий поиск: серверная часть (раунд 63).

Одно поле — один список. Каждый источник (source) знает, по какому списку
ищет и кому его можно показывать; поле «группа» ищет среди групп, поле
«студент» — среди студентов (при необходимости только выбранной группы), а не
по всей базе. Сервер отвечает на каждый набранный запрос и возвращает не
больше PICK_LIMIT совпадений, поэтому список на тысячи строк не попадает на
страницу целиком.

Как ищем: запрос приводится к нижнему регистру, «ё» заменяется на «е»,
режется на слова (не больше MAX_WORDS). Строка списка подходит, если КАЖДОЕ
слово встречается в её «поисковом тексте» (ФИО + логин, название группы…),
тоже приведённом к нижнему регистру и без «ё». Совпавшие с начала текста
(фамилия, название группы) идут первыми. В базе это один запрос с LIMIT.
"""

from django.db.models import Case, IntegerField, Value, When
from django.db.models.functions import Concat, Lower, Replace

from .access import ROLE_STUDENT, full_name, real_teachers
from .models import ActionLog, Group, Profile
from .replacements import candidates_for

# Сколько совпадений возвращается за раз (мало: чтобы не перегружать
# и экран, и сервер); если их больше, поле просит уточнить запрос
PICK_LIMIT = 10

MAX_WORDS = 5
MAX_WORD_LENGTH = 40
MAX_QUERY_LENGTH = 120


def normalize(text):
    """«Ёлкин  ПЁТР» → «елкин петр»."""
    # NUL база не принимает в строке запроса, поэтому его убираем
    text = str(text or "").replace("\x00", " ")

    return " ".join(text.lower().replace("ё", "е").split())


def query_words(query):
    """Слова запроса: не больше MAX_WORDS, каждое не длиннее MAX_WORD_LENGTH."""
    return [
        word[:MAX_WORD_LENGTH]
        for word in normalize(str(query or "")[:MAX_QUERY_LENGTH]).split()
    ][:MAX_WORDS]


def _fold(expression):
    """Поисковый текст в базе: нижний регистр, «ё» → «е»."""
    return Replace(Lower(expression), Value("ё"), Value("е"))


def _match(queryset, words):
    """Оставляет строки, где есть каждое слово; первые — те, что начинаются
    с первого слова (поле search уже посчитано)."""
    for word in words:
        queryset = queryset.filter(search__contains=word)

    if words:
        queryset = queryset.annotate(rank=Case(
            When(search__startswith=words[0], then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        ))
    else:
        queryset = queryset.annotate(rank=Value(0, output_field=IntegerField()))

    return queryset


def _cut(rows):
    """(первые PICK_LIMIT строк, есть ли ещё)."""
    rows = list(rows[:PICK_LIMIT + 1])

    return rows[:PICK_LIMIT], len(rows) > PICK_LIMIT


# ---------------------------------------------------------------------------
# Источники. Каждый: функция (пользователь, слова, параметры) → (элементы, ещё)
# Элемент: {"id": строка, "text": что видно, "hint": пояснение}
# ---------------------------------------------------------------------------

def search_groups(user, words, params):
    """Группы: названия видны всем вошедшим (расписание общее)."""
    queryset = Group.objects.annotate(search=_fold("group_name"))
    rows, more = _cut(
        _match(queryset, words).order_by("rank", "group_name", "pk")
    )

    return [
        {
            "id": str(group.pk),
            "text": group.group_name,
            "hint": f"{group.group_course_id} курс · {group.shift_id} смена",
        }
        for group in rows
    ], more


def search_teachers(user, words, params):
    """Преподаватели с учётной записью (их выбирают куратором и в пару).

    params["replace_for"] — правило замены (раунд 55): только те, кто вправе
    заменить этого преподавателя (тот же тег; без тега у заменяемого —
    любой). Подпись — тег преподавателя.
    """
    replace_for = params.get("replace_for")
    base = candidates_for(replace_for) if replace_for else real_teachers()
    queryset = base.select_related("teacher_tag").annotate(
        search=_fold("teacher_name")
    )
    rows, more = _cut(
        _match(queryset, words).order_by("rank", "teacher_name", "pk")
    )

    return [
        {
            "id": str(teacher.pk),
            "text": teacher.teacher_name,
            "hint": teacher.teacher_tag.tag_name if teacher.teacher_tag else "",
        }
        for teacher in rows
    ], more


def search_students(user, words, params):
    """Студенты; params["group"] ограничивает списком одной группы."""
    queryset = Profile.objects.filter(role=ROLE_STUDENT).select_related(
        "user", "group"
    )
    group = params.get("group")

    if group:
        queryset = queryset.filter(group_id=group)

    queryset = queryset.annotate(search=_fold(Concat(
        "user__last_name", Value(" "), "user__first_name", Value(" "),
        "patronymic", Value(" "), "user__username",
    )))
    rows, more = _cut(_match(queryset, words).order_by(
        "rank", "user__last_name", "user__first_name", "pk"
    ))

    return [
        {
            "id": str(profile.user_id),
            "text": full_name(profile.user, profile)
            or profile.user.get_username(),
            "hint": profile.group.group_name if profile.group else "",
        }
        for profile in rows
    ], more


def search_actors(user, words, params):
    """Имена из журнала действий (фильтр «Кто»): значение — само имя."""
    queryset = ActionLog.objects.exclude(actor_name="").annotate(
        search=_fold("actor_name")
    )

    for word in words:
        queryset = queryset.filter(search__contains=word)

    names = list(
        queryset.order_by("actor_name").values_list("actor_name", flat=True)
        .distinct()[:PICK_LIMIT + 1]
    )

    return [
        {"id": name, "text": name, "hint": ""} for name in names[:PICK_LIMIT]
    ], len(names) > PICK_LIMIT


# source → (функция, только для персонала?)
SOURCES = {
    "groups": (search_groups, False),
    "teachers": (search_teachers, False),
    "students": (search_students, True),
    "actors": (search_actors, True),
}


def parse_params(source, raw):
    """Параметры правил отбора из адреса: только известные и только числа."""
    params = {}

    names = {"students": ("group",), "teachers": ("replace_for",)}

    for name in names.get(source, ()):
        value = str(raw.get(name, "")).strip()

        if value.isdigit():
            params[name] = int(value)

    return params


def search(source, user, query, raw_params=None):
    """Ответ источника: {"items": [...], "more": bool, "limit": N}.

    Неизвестный источник — KeyError; право на источник проверяет вью.
    """
    function, _ = SOURCES[source]
    items, more = function(
        user, query_words(query), parse_params(source, raw_params or {})
    )

    return {"items": items, "more": more, "limit": PICK_LIMIT}
