"""Роли и учётные записи пользователей."""

from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models import Q
from django.http import QueryDict
from django.shortcuts import redirect, render
from django.urls import reverse

from ..access import (
    full_name,
    own_group_id,
    own_teacher_id,
    role_label,
    set_group,
    set_role,
    set_teacher_tag,
    update_account,
    user_role,
)
from ..forms import (
    NewUserForm,
    UserEditForm,
)
from ..mail import send_email_change_notice
from ..models import (
    ROLE_ADMIN,
    ROLE_CHOICES,
    ROLE_STUDENT,
    ROLE_TEACHER,
    Group,
    GroupTag,
    TeacherTag,
)
from .common import (
    _int_param,
    _page_numbers,
    staff_required,
)

USERS_PER_PAGE = 15


# Префикс полей формы «Новый пользователь»
NEW_USER_FORM_PREFIX = "new_user"


# Роль и группа, выбранные при добавлении, хранятся в сессии. Благодаря
# этому они не сбрасываются ни после добавления, ни при обновлении страницы
# (сбрасываются только ФИО, почта и пароль).
NEW_USER_GROUP_SESSION_KEY = "new_user_group_id"


NEW_USER_ROLE_SESSION_KEY = "new_user_role"


NEW_USER_ROLES = (ROLE_STUDENT, ROLE_TEACHER)


def _remembered_new_user(request):
    """Начальные значения формы: роль и группа прошлого добавления."""
    role = request.session.get(NEW_USER_ROLE_SESSION_KEY)

    if role not in NEW_USER_ROLES:
        role = ROLE_STUDENT

    initial = {"role": role}

    # Группа запоминается для студентов: преподавателю она не нужна
    # (выбранная группа после его добавления уже занята куратором)
    if role == ROLE_STUDENT:
        initial["group"] = _int_param(
            request.session.get(NEW_USER_GROUP_SESSION_KEY)
        )

    return initial


def _remember_new_user(request, form):
    """Запоминает роль и (для студента) группу из формы."""
    cleaned = getattr(form, "cleaned_data", {})
    role = cleaned.get("role")
    group = cleaned.get("group")

    if role in NEW_USER_ROLES:
        request.session[NEW_USER_ROLE_SESSION_KEY] = role

        if role == ROLE_STUDENT and group is not None:
            request.session[NEW_USER_GROUP_SESSION_KEY] = group.pk


MAX_USER_SEARCH = 100


USER_ROLE_FILTERS = (ROLE_STUDENT, ROLE_TEACHER, ROLE_ADMIN)


def _users_url(page="", query="", new=None):
    """Адрес списка: страница, фильтры (готовая строка) и новый пользователь."""
    params = []

    if query:
        params.append(query)

    if str(page).isdigit():
        params.append(f"page={page}")

    if new:
        params.append(f"new={new}")

    url = reverse("users")

    return f"{url}?{'&'.join(params)}" if params else url


def _parse_tag_filter(raw, group_tag_ids, teacher_tag_ids):
    """Тег из адреса: «g5» — тег группы, «t3» — тег преподавателя."""
    raw = (raw or "").strip()
    number = _int_param(raw[1:])

    if raw[:1] == "g" and number in group_tag_ids:
        return f"g{number}"

    if raw[:1] == "t" and number in teacher_tag_ids:
        return f"t{number}"

    return ""


def _parse_user_filters(params, group_ids, group_tag_ids, teacher_tag_ids):
    """Фильтры списка из адреса; всё неизвестное тихо отбрасывается."""
    role = params.get("role", "")
    group = _int_param(params.get("group"))

    return {
        "q": " ".join(params.get("q", "").split())[:MAX_USER_SEARCH],
        "role": role if role in USER_ROLE_FILTERS else "",
        "group": group if group in group_ids else None,
        "tag": _parse_tag_filter(
            params.get("tag"), group_tag_ids, teacher_tag_ids
        ),
        "nogroup": params.get("nogroup") == "1",
        "curators": params.get("curators") == "1",
        "sort": "name" if params.get("sort") == "name" else "new",
    }


def _filters_query(filters):
    """Строка адреса из фильтров (только заданные), без страницы."""
    params = []

    for key in ("q", "role", "group", "tag"):
        if filters[key] not in ("", None):
            params.append((key, filters[key]))

    for key in ("nogroup", "curators"):
        if filters[key]:
            params.append((key, "1"))

    if filters["sort"] != "new":
        params.append(("sort", filters["sort"]))

    return urlencode(params)


def _filter_users(queryset, filters):
    """Применяет фильтры к списку пользователей одним запросом к базе."""
    for word in filters["q"].split()[:5]:
        queryset = queryset.filter(
            Q(last_name__icontains=word)
            | Q(first_name__icontains=word)
            | Q(username__icontains=word)
            | Q(email__icontains=word)
            | Q(profile__patronymic__icontains=word)
        )

    role = filters["role"]
    student = Q(is_staff=False) & (
        Q(profile__isnull=True) | Q(profile__role=ROLE_STUDENT)
    )

    if role == ROLE_ADMIN:
        queryset = queryset.filter(is_staff=True)
    elif role == ROLE_TEACHER:
        queryset = queryset.filter(
            is_staff=False, profile__role=ROLE_TEACHER
        )
    elif role == ROLE_STUDENT:
        queryset = queryset.filter(student)

    if filters["group"]:
        queryset = queryset.filter(
            is_staff=False,
            profile__role=ROLE_STUDENT,
            profile__group_id=filters["group"],
        )

    if filters["nogroup"]:
        queryset = queryset.filter(student).filter(
            Q(profile__isnull=True) | Q(profile__group__isnull=True)
        )

    if filters["curators"]:
        queryset = queryset.filter(
            is_staff=False,
            profile__role=ROLE_TEACHER,
            profile__teacher_id__in=Group.objects.filter(
                group_curator__isnull=False
            ).values("group_curator_id"),
        )

    if filters["tag"]:
        kind, tag = filters["tag"][0], int(filters["tag"][1:])

        if kind == "t":
            # Тег преподавателя: сами преподаватели
            queryset = queryset.filter(
                is_staff=False,
                profile__role=ROLE_TEACHER,
                profile__teacher__teacher_tag_id=tag,
            )
        else:
            # Тег группы: студенты этой группы
            queryset = queryset.filter(
                is_staff=False,
                profile__role=ROLE_STUDENT,
                profile__group__group_tag_id=tag,
            )

    return queryset


def _save_user(request, User, group_by_id, teacher_tag_by_id, valid_roles):
    """Одна кнопка «Сохранить» в строке пользователя.

    Из формы приходит только то, что есть в строке: роль (если её можно
    менять), группа (у студента) или тег (у преподавателя). Если роль
    изменилась, группа и тег в этом же запросе не трогаются: они относятся
    к прежней роли.
    """
    post = request.POST
    target = User.objects.filter(
        pk=_int_param(post.get("user_id"))
    ).first()

    if target is None:
        messages.error(request, "Пользователь не найден.")

        return

    name = target.get_username()
    done = False

    # Роль
    new_role = post.get("role") if "role" in post else None

    if new_role is not None and new_role not in valid_roles:
        messages.error(request, "Выберите роль из списка.")

        return

    if new_role is not None and new_role != user_role(target):
        if target.pk == request.user.pk:
            messages.error(request, "Свою роль изменить нельзя.")

        elif target.is_superuser:
            messages.error(
                request,
                "Роль суперпользователя меняется только в админке.",
            )

        else:
            set_role(target, new_role)
            messages.success(
                request, f"Пользователь {name}: {role_label(new_role)}."
            )

        return

    # Группа студента
    if "group" in post:
        raw_group = post.get("group", "").strip()
        group = group_by_id.get(_int_param(raw_group))

        if raw_group and group is None:
            messages.error(request, "Выберите группу из списка.")

            return

        if not set_group(target, group):
            messages.error(request, "Группа назначается только студентам.")

            return

        done = True
        messages.success(
            request,
            f"Студент {name}: "
            + (f"группа {group}." if group else "группа не назначена."),
        )

    # Тег преподавателя
    if "tag" in post:
        raw_tag = post.get("tag", "").strip()
        tag = teacher_tag_by_id.get(_int_param(raw_tag))

        if raw_tag and tag is None:
            messages.error(request, "Выберите тег из списка.")

            return

        if not set_teacher_tag(target, tag):
            messages.error(request, "Тег назначается только преподавателям.")

            return

        done = True
        messages.success(
            request,
            f"Преподаватель {name}: "
            + (f"тег {tag.full_name}." if tag else "тег снят."),
        )

    if not done:
        messages.info(request, f"Пользователь {name}: изменений нет.")


def _edit_user(request, target, form):
    """Сохраняет правку ФИО, почты и доступа; True, если всё сохранено."""
    if not form.is_valid():
        return False

    data = form.cleaned_data
    name = target.get_username()

    try:
        changed_email = update_account(
            target,
            data["last_name"],
            data["first_name"],
            data["patronymic"],
            data["username"],
            data["is_active"],
        )
    except DatabaseError:
        form.add_error(None, "Не удалось сохранить. Попробуйте ещё раз.")

        return False

    messages.success(request, f"Пользователь {name}: данные сохранены.")

    if not target.is_active:
        messages.warning(
            request, f"Доступ пользователя {target.get_username()} закрыт: "
            "войти он не сможет."
        )

    if changed_email:
        old, new = changed_email
        failed = send_email_change_notice(full_name(target) or new, old, new)

        if failed:
            messages.warning(
                request,
                "Почта изменена, но письмо не ушло на: "
                + ", ".join(failed) + ".",
            )
        else:
            messages.info(
                request, f"Письмо об изменении отправлено на {old} и {new}."
            )

    return True


@staff_required
def users_roles(request):
    User = get_user_model()

    groups = list(
        Group.objects.select_related("group_curator").order_by(
            "group_name", "group_id"
        )
    )
    group_by_id = {group.pk: group for group in groups}
    group_tags = list(
        GroupTag.objects.order_by("tag_name", "tag_id")
    )
    teacher_tags = list(
        TeacherTag.objects.order_by("tag_name", "tag_id")
    )
    teacher_tag_by_id = {tag.pk: tag for tag in teacher_tags}
    group_tag_ids = {tag.pk for tag in group_tags}
    valid_roles = {value for value, _ in ROLE_CHOICES}

    page = request.POST.get("page") or request.GET.get("page") or ""
    new_user_form = None
    edit_form = None
    edit_user_id = _int_param(request.GET.get("edit"))

    if request.method == "POST":
        action = request.POST.get("action", "")

        # Новый пользователь: роль, ФИО, почта Gmail, пароль и группа
        if action == "create_user":
            new_user_form = NewUserForm(
                request.POST,
                prefix=NEW_USER_FORM_PREFIX,
            )

            if new_user_form.is_valid():
                try:
                    created = new_user_form.save()

                except DatabaseError:
                    new_user_form.add_error(
                        None,
                        "Не удалось создать пользователя. "
                        "Попробуйте ещё раз.",
                    )

                else:
                    _remember_new_user(request, new_user_form)
                    cleaned = new_user_form.cleaned_data
                    who = f"{full_name(created)} ({created.get_username()})"
                    group = cleaned["group"]

                    if cleaned["role"] == ROLE_TEACHER:
                        text = f"Преподаватель {who} добавлен"

                        if group is not None:
                            text += f", куратор группы {group}"
                    else:
                        text = f"Студент {who} добавлен в группу {group}"

                    messages.success(request, text + ".")

                    # Новый человек в начале списка и подсвечен; страница и
                    # фильтры сбрасываются, чтобы он точно был виден
                    return redirect(_users_url(new=created.pk))

            # При ошибке форма показывается снова с введёнными данными
            _remember_new_user(request, new_user_form)

        elif action == "edit_user":
            target = get_user_model().objects.filter(
                pk=_int_param(request.POST.get("user_id"))
            ).first()

            if target is None:
                messages.error(request, "Пользователь не найден.")

                return redirect(_users_url(page))

            edit_form = UserEditForm(
                target, request.POST,
                can_disable=not (
                    target.is_superuser or target.pk == request.user.pk
                ),
            )
            edit_user_id = target.pk

            if _edit_user(request, target, edit_form):
                kept = _parse_user_filters(
                    QueryDict(request.POST.get("qs", "")), set(group_by_id),
                    group_tag_ids, set(teacher_tag_by_id),
                )

                return redirect(_users_url(page, _filters_query(kept)))

        elif action == "save_user":
            _save_user(
                request, User, group_by_id, teacher_tag_by_id, valid_roles
            )
            kept = _parse_user_filters(
                QueryDict(request.POST.get("qs", "")), set(group_by_id),
                group_tag_ids, set(teacher_tag_by_id),
            )

            return redirect(_users_url(page, _filters_query(kept)))

        else:
            messages.error(request, "Неизвестное действие.")

            return redirect(_users_url(page))

    if new_user_form is None:
        new_user_form = NewUserForm(
            prefix=NEW_USER_FORM_PREFIX,
            initial=_remembered_new_user(request),
        )

    filters = _parse_user_filters(
        request.GET, set(group_by_id), group_tag_ids, set(teacher_tag_by_id)
    )
    ordering = (
        ("last_name", "first_name", "username", "pk")
        if filters["sort"] == "name" else ("-pk",)
    )
    paginator = Paginator(
        _filter_users(
            User.objects.select_related("profile", "profile__teacher"),
            filters,
        ).order_by(*ordering),
        USERS_PER_PAGE,
    )
    page_obj = paginator.get_page(page)
    new_id = _int_param(request.GET.get("new"))

    # Форма правки открывается у одного пользователя за раз
    if edit_form is None and edit_user_id:
        target = next(
            (u for u in page_obj.object_list if u.pk == edit_user_id), None
        )

        if target is not None:
            edit_form = UserEditForm(
                target,
                initial={
                    "last_name": target.last_name,
                    "first_name": target.first_name,
                    "patronymic": (
                        target.profile.patronymic
                        if hasattr(target, "profile") else ""
                    ),
                    "username": target.get_username(),
                    "is_active": target.is_active,
                },
                can_disable=not (
                    target.is_superuser or target.pk == request.user.pk
                ),
            )

    # Кто какие группы курирует — из уже загруженного списка групп
    curated = {}

    for group in groups:
        if group.group_curator_id:
            curated.setdefault(group.group_curator_id, []).append(group)

    rows = []

    for item in page_obj.object_list:
        role = user_role(item)
        current_teacher_id = own_teacher_id(item)
        current_group = group_by_id.get(own_group_id(item))

        rows.append({
            "user": item,
            "full_name": full_name(item),
            "role": role,
            "role_label": role_label(role),
            "is_student": role == ROLE_STUDENT,
            "is_teacher": role == ROLE_TEACHER,
            "is_new": item.pk == new_id,
            "is_active": item.is_active,
            "edit_form": (
                edit_form if edit_form is not None
                and item.pk == edit_user_id else None
            ),
            "teacher_id": current_teacher_id,
            "teacher_tag_id": (
                item.profile.teacher.teacher_tag_id
                if current_teacher_id else None
            ),
            "group": current_group,
            "curator": (
                current_group.group_curator
                if current_group and role == ROLE_STUDENT else None
            ),
            "curated": curated.get(current_teacher_id, []),
            "last_login": item.last_login,
            "locked": (
                item.is_superuser or item.pk == request.user.pk
            ),
        })

    context = {
        "rows": rows,
        "groups": groups,
        "teacher_tags": teacher_tags,
        "tag_filter_groups": [
            (
                "Факультеты",
                [(f"g{tag.pk}", tag.tag_name) for tag in group_tags],
            ),
            (
                "Теги преподавателей",
                [(f"t{tag.pk}", tag.tag_name) for tag in teacher_tags],
            ),
        ],
        "new_user_form": new_user_form,
        "role_choices": ROLE_CHOICES,
        "page_obj": page_obj,
        "page_numbers": _page_numbers(paginator, page_obj),
        "filters": filters,
        "filter_query": _filters_query(filters),
        "has_filters": bool(_filters_query({**filters, "sort": "new"})),
        "found_count": paginator.count,
        "user_role_filters": [
            (value, role_label(value)) for value in USER_ROLE_FILTERS
        ],
    }

    return render(request, "users.html", context)
