"""Страницы расписания (пакет вместо одного большого файла).

Все имена, которые раньше были в schedule/views.py, доступны и отсюда, так что
адреса в urls.py и настройки (CSRF_FAILURE_VIEW) работают без изменений.
"""

# Тесты подменяют schedule.views.timezone.localdate, поэтому имя нужно здесь.
from django.utils import timezone  # noqa: F401

from ..lang_middleware import set_language  # noqa: F401
from ..theme import set_theme  # noqa: F401
from .bulk_pages import (  # noqa: F401
    bulk_changes,
    change_rollback,
    changes_list,
    move_day,
    replace_period,
)
from .calendar_pages import (  # noqa: F401
    _calendar_target,
    _holidays,
    _off_reason,
    _sync_calendar,
    _weekday_names,
    calendar_view,
    calendar_year,
)
from .cards import (  # noqa: F401
    _name_sort_key,
    _user_row_url,
    group_card,
    student_card,
    teacher_card,
)
from .changes_pages import (  # noqa: F401
    CHANGE_KINDS,
    _calendar_row,
    _changes_page,
    _clear_slot_changes,
    _save_cancel,
    _save_move,
    _save_replace,
    group_change,
    group_free_teachers,
)
from .common import (  # noqa: F401
    _int_param,
    _page_numbers,
    csrf_failed,
    main_page,
    staff_required,
    tag_styles,
)
from .editor import (  # noqa: F401
    group_edit,
    group_versions,
)
from .elevator_pages import elevator_home, elevator_undo  # noqa: F401
from .exam_pages import group_exams  # noqa: F401
from .import_pages import (  # noqa: F401
    import_home,
    import_preview,
    import_rollback,
)
from .log_page import (  # noqa: F401
    LOG_PER_PAGE,
    _filter_log,
    _filter_query,
    _parse_date,
    _parse_log_filters,
    action_log,
)
from .memos_pages import (  # noqa: F401
    memo_delete,
    memo_form,
)
from .notifications_page import (  # noqa: F401
    NOTES_PER_PAGE,
    notifications,
)
from .picker_pages import pick  # noqa: F401
from .practice_company_pages import practice_companies  # noqa: F401
from .practice_pages import (  # noqa: F401
    practice_detail,
    practice_form,
    practice_home,
    practice_sheet_xlsx,
)
from .practice_work_pages import (  # noqa: F401
    practice_diary_docx,
    practice_grade,
    practice_image,
    practice_image_upload,
    practice_report,
    practice_report_docx,
    practice_work,
)
from .schedule_pages import (  # noqa: F401
    GROUPS_PER_PAGE,
    MAX_GROUP_SEARCH,
    _group_schedule_stats,
    _open_change_form,
    _teachers_url,
    daily_schedule,
    group_schedule,
    teachers_load,
    teachers_schedule,
)
from .settings_pages import graduate_archive, site_settings_page  # noqa: F401
from .users import (  # noqa: F401
    MAX_USER_SEARCH,
    NEW_USER_FORM_PREFIX,
    NEW_USER_GROUP_SESSION_KEY,
    NEW_USER_ROLE_SESSION_KEY,
    NEW_USER_ROLES,
    USER_ROLE_FILTERS,
    USERS_PER_PAGE,
    _edit_user,
    _filter_users,
    _filters_query,
    _parse_tag_filter,
    _parse_user_filters,
    _remember_new_user,
    _remembered_new_user,
    _save_user,
    _users_url,
    users_roles,
)
from .workshop import (  # noqa: F401
    EDIT_ACTIONS,
    FORM_PREFIXES,
    WORKSHOP_CARDS,
    WORKSHOP_FORMS,
    _build_cards,
    _build_workshop_context,
    _build_workshop_forms,
    _edit_state,
    _form_has_input,
    _format_time,
    _make_edit_form,
    _parse_time_updates,
    _run_import,
    _save_time_updates,
    _selected_time_settings,
    _time_table_context,
    _workshop_url,
    schedule_overview,
    workshop,
    workshop_export,
    workshop_export_all,
)
