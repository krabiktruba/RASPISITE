from django.urls import path

from . import (
    closing_views,
    constructor_views,
    exam_views,
    journal_views,
    student_views,
    views,
)

urlpatterns = [
    path("", views.diary_home, name="diary_home"),
    path("journal/", journal_views.diary_journal, name="diary_journal"),
    path(
        "journal/rows/",
        journal_views.diary_journal_rows,
        name="diary_journal_rows",
    ),
    path(
        "journal/export/",
        journal_views.diary_journal_export,
        name="diary_journal_export",
    ),
    path(
        "journal/general/",
        journal_views.diary_journal_general,
        name="diary_journal_general",
    ),
    path("group/<int:group_id>/", views.diary_group, name="diary_group"),
    path(
        "finished/",
        closing_views.diary_finished,
        name="diary_finished",
    ),
    path("my/", student_views.student_journal, name="my_journal"),
    path("my/all/", student_views.student_all, name="my_all"),
    path(
        "my/pair/<int:pair_id>/",
        student_views.student_pair,
        name="my_pair",
    ),
    path(
        "student/<int:user_id>/",
        student_views.student_journal,
        name="student_journal",
    ),
    path(
        "student/<int:user_id>/all/",
        student_views.student_all,
        name="student_all",
    ),
    path(
        "student/<int:user_id>/pair/<int:pair_id>/",
        student_views.student_pair,
        name="student_pair",
    ),
    path("exams/", exam_views.exam_overview, name="exam_overview"),
    path("exams/export/", exam_views.exam_export, name="exam_export"),
    path(
        "exams/<int:event_id>/sheet.xlsx",
        exam_views.exam_sheet_xlsx,
        name="exam_sheet_xlsx",
    ),
    path(
        "exams/<int:event_id>/sheet.pdf",
        exam_views.exam_sheet_pdf,
        name="exam_sheet_pdf",
    ),
    path(
        "exams/<int:event_id>/",
        exam_views.exam_event,
        name="exam_event",
    ),
    path(
        "constructor/",
        constructor_views.constructor_home,
        name="constructor_home",
    ),
    path(
        "constructor/grades/",
        constructor_views.constructor_grades,
        name="constructor_grades",
    ),
    path(
        "constructor/schedule/",
        constructor_views.constructor_schedule,
        name="constructor_schedule",
    ),
    path(
        "constructor/rules/",
        constructor_views.constructor_rules,
        name="constructor_rules",
    ),
]
