from django.contrib import admin

from .models import (
    AcademicYear,
    BreakHours,
    Calendar,
    Course,
    Day,
    Group,
    GroupTag,
    Memo,
    Pair,
    PairGroup,
    Period,
    ScheduleChange,
    Semester,
    Shift,
    StudyHours,
    Teacher,
    TeacherTag,
    Weekday,
)

admin.site.register(GroupTag)
admin.site.register(TeacherTag)
admin.site.register(Teacher)
admin.site.register(Course)
admin.site.register(Shift)
admin.site.register(Group)
admin.site.register(Pair)
admin.site.register(PairGroup)
admin.site.register(Semester)
admin.site.register(AcademicYear)
admin.site.register(Period)
admin.site.register(Weekday)
admin.site.register(Day)


@admin.register(Calendar)
class CalendarAdmin(admin.ModelAdmin):
    """Здесь отмечаются праздничные и нерабочие дни."""

    list_display = ("date", "weekday", "is_holiday", "holiday_name")
    list_editable = ("is_holiday", "holiday_name")
    list_filter = ("is_holiday",)
    date_hierarchy = "date"
    ordering = ("date",)
    readonly_fields = ("weekday",)

admin.site.register(StudyHours)
admin.site.register(BreakHours)
admin.site.register(ScheduleChange)
admin.site.register(Memo)