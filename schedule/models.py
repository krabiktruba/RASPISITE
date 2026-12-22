from datetime import date

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

from .limits import BREAK_COUNT, DESCRIPTION_MAX, LAST_PAIR, ROOM_MAX
from .tags import TAG_COLOR_DEFAULT, color_class

# «С начала времён»: дата начала у расписания, которому срок не задавали
SCHEDULE_FROM = date(2000, 1, 1)


class TagBase(models.Model):
    """Общие поля тега: название и цвет метки.

    Теги групп и теги преподавателей — две отдельные таблицы (GroupTag и
    TeacherTag): у них свои названия и свои цвета, и один не мешает другому.
    """

    tag_id = models.AutoField(primary_key=True)
    tag_name = models.CharField(max_length=100, unique=True)
    # Цвет метки тега: #RRGGBB
    tag_color = models.CharField(
        max_length=7,
        blank=True,
        default=TAG_COLOR_DEFAULT,
        db_column="tag_color",
        validators=[
            RegexValidator(
                r"^#[0-9a-fA-F]{6}$",
                "Цвет нужно указать в виде #RRGGBB.",
            )
        ],
    )

    class Meta:
        abstract = True

    def __str__(self):
        return self.tag_name

    @property
    def full_name(self):
        """Имя тега для подписей и подсказок."""
        return self.tag_name

    @property
    def color_class(self):
        return color_class(self.tag_color)


class GroupTag(TagBase):
    """Факультет (в базе по-прежнему таблица тегов групп).

    Название — полное («Программное обеспечение»), код — две заглавные
    русские буквы («ПО»). Код становится началом названия группы: ПО-207.
    """

    code = models.CharField(
        "Код факультета",
        max_length=2,
        unique=True,
        validators=[
            RegexValidator(
                r"^[А-ЯЁ]{2}$",
                "Код — две заглавные русские буквы, например ПО или ЮР.",
            )
        ],
    )

    class Meta:
        db_table = "GroupTag"

    @property
    def full_name(self):
        return f"{self.code} — {self.tag_name}"


class TeacherTag(TagBase):
    """Тег преподавателя."""

    class Meta:
        db_table = "TeacherTag"


class Teacher(models.Model):
    teacher_id = models.AutoField(primary_key=True)
    teacher_tag = models.ForeignKey(
        TeacherTag,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="teacher_tag"
    )
    teacher_name = models.CharField(max_length=150)

    class Meta:
        db_table = "Teacher"

    def __str__(self):
        return self.teacher_name


class Course(models.Model):
    course_id = models.SmallIntegerField(
        primary_key=True
    )

    class Meta:
        db_table = "Course"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(course_id__gte=1, course_id__lte=4),
                name="course_id_range",
            ),
        ]

    def __str__(self):
        return f"{self.course_id} курс"


class Shift(models.Model):
    shift_id = models.AutoField(primary_key=True)

    class Meta:
        db_table = "Shift"

    def __str__(self):
        return f"{self.shift_id} смена"


class Group(models.Model):
    group_id = models.AutoField(primary_key=True)
    # Факультет обязателен; пока в нём есть группы, его не удалить
    group_tag = models.ForeignKey(
        GroupTag,
        on_delete=models.PROTECT,
        related_name="groups",
        db_column="group_tag"
    )
    group_curator = models.ForeignKey(
        Teacher,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="group_curator_id"
    )
    group_course = models.ForeignKey(
        Course,
        on_delete=models.PROTECT,
        db_column="group_course"
    )
    shift = models.ForeignKey(
        Shift,
        on_delete=models.PROTECT,
        db_column="shift"
    )
    group_name = models.CharField(max_length=100)
    # Обычный кабинет группы; у отдельной пары может быть особый (Day.room)
    room = models.CharField(max_length=ROOM_MAX, blank=True, default="")

    class Meta:
        db_table = "Group"
        indexes = [
            # «Кураторы» и группа преподавателя: поиск по куратору
            models.Index(fields=["group_curator"], name="group_curator_idx"),
        ]

    def __str__(self):
        return self.group_name


GRADING_PERCENT = "percent"
GRADING_CREDIT = "credit"

GRADING_CHOICES = [
    (GRADING_PERCENT, "Процентный (оценки баллами)"),
    (GRADING_CREDIT, "Зачётный (зачтено / не зачтено)"),
]


class Pair(models.Model):
    """Пара: предмет с преподавателем.

    Самостоятельный объект: одна и та же пара привязывается к нескольким
    группам (связь PairGroup). В расписание группы ставятся только пары,
    привязанные к ней.
    """

    pair_id = models.AutoField(primary_key=True)
    teacher = models.ForeignKey(
        Teacher,
        on_delete=models.PROTECT,
        db_column="teacher"
    )
    pair_name = models.CharField(max_length=150)
    # Пара принадлежит факультету и курсу и привязывается только к группам
    # этого факультета и курса
    faculty = models.ForeignKey(
        GroupTag,
        on_delete=models.PROTECT,
        related_name="pairs",
        db_column="faculty",
    )
    course = models.ForeignKey(
        Course,
        on_delete=models.PROTECT,
        related_name="pairs",
        db_column="course",
    )
    description = models.CharField(
        "Описание предмета",
        max_length=DESCRIPTION_MAX,
        blank=True,
        default="",
    )
    # Зачётный предмет всегда зачётный (твой ответ C12.4): по нему ставят
    # «З» / «НЗ», по процентному — баллы
    grading = models.CharField(
        "Тип предмета",
        max_length=7,
        choices=GRADING_CHOICES,
        default=GRADING_PERCENT,
    )
    groups = models.ManyToManyField(
        Group,
        through="PairGroup",
        related_name="pairs",
    )

    class Meta:
        db_table = "Pairs"

    def __str__(self):
        return self.pair_name


class PairGroup(models.Model):
    """Привязка пары к группе."""

    pair_group_id = models.AutoField(primary_key=True)
    pair = models.ForeignKey(
        Pair,
        on_delete=models.CASCADE,
        db_column="pair_id"
    )
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        db_column="group_id"
    )

    class Meta:
        db_table = "PairGroup"
        constraints = [
            models.UniqueConstraint(
                fields=["pair", "group"],
                name="unique_pair_group"
            )
        ]

    def __str__(self):
        return f"{self.pair_id} → {self.group_id}"


# Семестры: по два на курс, номера 1–8 (курс N = семестры 2N-1 и 2N)
SEMESTER_NUMBERS = range(1, 9)


class Semester(models.Model):
    """Учебный семестр: номер и даты. Один интервал на номер."""

    semester_id = models.AutoField(primary_key=True)
    semester_number = models.SmallIntegerField(
        unique=True,
        choices=[(n, f"{n} семестр") for n in SEMESTER_NUMBERS],
        db_column="semester_number",
        error_messages={
            "unique": "Этот семестр уже задан: измените его через «Изменить».",
        },
    )
    start_date = models.DateField(db_column="start_date")
    end_date = models.DateField(db_column="end_date")
    # Первая неделя семестра по умолчанию верхняя; галочка меняет местами
    swap_weeks = models.BooleanField(default=False, db_column="swap_weeks")

    class Meta:
        db_table = "Semester"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F("start_date")),
                name="semester_dates_order",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    semester_number__gte=1, semester_number__lte=8
                ),
                name="semester_number_range",
            ),
        ]

    @property
    def course(self):
        return (self.semester_number + 1) // 2

    def __str__(self):
        return f"{self.semester_number} семестр"


class Weekday(models.Model):
    weekday_id = models.SmallIntegerField(primary_key=True)
    weekday_name = models.CharField(max_length=20, unique=True)

    class Meta:
        db_table = "Weekday"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(weekday_id__gte=1, weekday_id__lte=6),
                name="weekday_id_range",
            ),
        ]

    def __str__(self):
        return self.weekday_name


class Day(models.Model):
    day_id = models.AutoField(primary_key=True)
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        db_column="group"
    )
    pair = models.ForeignKey(
        Pair,
        on_delete=models.CASCADE,
        db_column="pair_id"
    )
    pair_number = models.IntegerField()
    weekday = models.ForeignKey(
        Weekday,
        on_delete=models.PROTECT,
        db_column="weekday"
    )
    # Особый кабинет этой пары; пусто — кабинет группы
    room = models.CharField(max_length=ROOM_MAX, blank=True, default="")
    # 0 — каждую неделю, 1 — верхняя, 2 — нижняя (см. schedule/weeks.py)
    week = models.SmallIntegerField(default=0)
    # Срок действия записи (раунд 69). Записи одной «версии расписания» группы
    # имеют одинаковые valid_from и valid_to; valid_to пусто — без конца.
    # Расписание, которому срок не задавали, действует с SCHEDULE_FROM без конца
    valid_from = models.DateField(default=SCHEDULE_FROM)
    valid_to = models.DateField(null=True, blank=True)

    class Meta:
        db_table = "Day"
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "group", "weekday", "pair_number", "week", "valid_from",
                ],
                name="unique_group_weekday_pair_week_from"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(valid_to__isnull=True)
                    | models.Q(valid_to__gte=models.F("valid_from"))
                ),
                name="day_valid_range",
            ),
            models.CheckConstraint(
                condition=models.Q(week__gte=0) & models.Q(week__lte=2),
                name="day_week_range",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    pair_number__gte=1, pair_number__lte=LAST_PAIR
                ),
                name="day_pair_number_range",
            ),
        ]

    def __str__(self):
        return (
            f"{self.group_id}: день {self.weekday_id}, "
            f"пара {self.pair_number}"
        )


class Duty(models.Model):
    """Дежурный преподаватель: день недели и смена, без чётности недель.

    На один день и смену можно назначить несколько преподавателей.
    """

    duty_id = models.AutoField(primary_key=True)
    shift = models.ForeignKey(
        Shift,
        on_delete=models.CASCADE,
        db_column="shift"
    )
    weekday = models.SmallIntegerField()
    teacher = models.ForeignKey(
        Teacher,
        on_delete=models.CASCADE,
        db_column="teacher_id"
    )

    class Meta:
        db_table = "Duty"
        constraints = [
            models.UniqueConstraint(
                fields=["shift", "weekday", "teacher"],
                name="unique_duty_shift_weekday_teacher"
            ),
            models.CheckConstraint(
                condition=models.Q(weekday__gte=1, weekday__lte=6),
                name="duty_weekday_range"
            ),
        ]

    def __str__(self):
        return f"{self.weekday} · {self.shift_id} смена · {self.teacher}"


class Calendar(models.Model):
    calendar_id = models.AutoField(primary_key=True)
    date = models.DateField(unique=True)
    weekday = models.SmallIntegerField()
    is_holiday = models.BooleanField(default=False)
    holiday_name = models.CharField(
        max_length=150,
        null=True,
        blank=True
    )

    class Meta:
        db_table = "Calendar"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(weekday__gte=1, weekday__lte=7),
                name="calendar_weekday_range",
            ),
        ]

    def save(self, *args, **kwargs):
        # День недели всегда берётся из даты, чтобы не расходиться с календарём.
        if self.date:
            self.weekday = self.date.isoweekday()

        super().save(*args, **kwargs)

    def __str__(self):
        return str(self.date)


class StudyHours(models.Model):
    study_hours_id = models.AutoField(primary_key=True)

    shift = models.ForeignKey(
        Shift,
        on_delete=models.CASCADE,
        db_column="shift"
    )

    pair_number = models.IntegerField()
    pair_start_time = models.TimeField()
    pair_end_time = models.TimeField()

    class Meta:
        db_table = "StudyHours"
        constraints = [
            models.UniqueConstraint(
                fields=["shift", "pair_number"],
                name="unique_shift_pair"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    pair_number__gte=1, pair_number__lte=LAST_PAIR
                ),
                name="study_hours_pair_number_range",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    pair_start_time__lt=models.F("pair_end_time")
                ),
                name="study_hours_time_order",
            ),
        ]

    def __str__(self):
        return (
            f"Пара {self.pair_number}: "
            f"{self.pair_start_time:%H:%M}–{self.pair_end_time:%H:%M}"
        )


class BreakHours(models.Model):
    break_hours_id = models.AutoField(primary_key=True)
    shift = models.ForeignKey(
        Shift,
        on_delete=models.CASCADE,
        db_column="shift"
    )
    break_number = models.IntegerField()
    break_start_time = models.TimeField()
    break_end_time = models.TimeField()

    class Meta:
        db_table = "BreakHours"
        constraints = [
            models.UniqueConstraint(
                fields=["shift", "break_number"],
                name="unique_shift_break"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    break_number__gte=1, break_number__lte=BREAK_COUNT
                ),
                name="break_hours_number_range",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    break_start_time__lt=models.F("break_end_time")
                ),
                name="break_hours_time_order",
            ),
        ]

    def __str__(self):
        return (
            f"Перемена {self.break_number}: "
            f"{self.break_start_time:%H:%M}–{self.break_end_time:%H:%M}"
        )


# Виды разовых правок; те же значения заданы в schedule/changes.py
CHANGE_TYPE_VALUES = ("CANCEL", "MOVE", "REPLACE")


class ScheduleChange(models.Model):
    change_id = models.AutoField(primary_key=True)

    calendar = models.ForeignKey(
        Calendar,
        on_delete=models.CASCADE,
        db_column="calendar"
    )

    # Группа, у которой меняется занятие: одна пара ведётся у нескольких групп
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        db_column="group"
    )

    pair = models.ForeignKey(
        Pair,
        on_delete=models.CASCADE,
        db_column="pair"
    )

    # Номер пары в исходный день: у одной Pair бывает несколько слотов в день
    old_pair_number = models.IntegerField(
        null=True,
        blank=True,
        db_column="old_pair_number"
    )

    new_calendar = models.ForeignKey(
        Calendar,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="new_calendar_id",
        related_name="schedule_changes"
    )

    new_teacher = models.ForeignKey(
        Teacher,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="new_teacher"
    )

    new_pair_number = models.IntegerField(
        null=True,
        blank=True
    )

    new_pair_name = models.CharField(
        max_length=150,
        null=True,
        blank=True
    )

    study_hours = models.ForeignKey(
        StudyHours,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="study_hours_id"
    )

    # Допустимые значения: CANCEL, MOVE, REPLACE (см. schedule/changes.py)
    change_type = models.CharField(max_length=20)

    # Причина отмены: свободный текст, необязательно (раунд 56)
    reason = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "ScheduleChange"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    change_type__in=CHANGE_TYPE_VALUES
                ),
                name="schedule_change_type_valid",
            ),
        ]

    def __str__(self):
        return f"{self.change_type}: {self.pair}"


ROLE_STUDENT = "student"
ROLE_TEACHER = "teacher"
ROLE_ADMIN = "admin"

ROLE_CHOICES = [
    (ROLE_STUDENT, "Студент"),
    (ROLE_TEACHER, "Преподаватель"),
    (ROLE_ADMIN, "Администратор"),
]


class Profile(models.Model):
    """Роль пользователя на сайте.

    Для преподавателя здесь же хранится связь с записью Teacher,
    а для студента — его учебная группа.
    """

    profile_id = models.AutoField(primary_key=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
        db_column="user_id"
    )
    role = models.CharField(
        max_length=10,
        choices=ROLE_CHOICES,
        default=ROLE_STUDENT
    )
    teacher = models.ForeignKey(
        Teacher,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="teacher"
    )
    group = models.ForeignKey(
        Group,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="students",
        db_column="group"
    )
    # Имя и фамилия лежат в самом пользователе (first_name, last_name),
    # отчество необязательно и хранится здесь
    patronymic = models.CharField(
        max_length=150,
        blank=True,
        default="",
        db_column="patronymic"
    )

    class Meta:
        db_table = "Profile"
        indexes = [
            # Фильтры страницы «Пользователи»: роль, группа, преподаватель
            models.Index(fields=["role"], name="profile_role_idx"),
            models.Index(fields=["group"], name="profile_group_idx"),
            models.Index(fields=["teacher"], name="profile_teacher_idx"),
        ]

    def __str__(self):
        return f"{self.user} — {self.get_role_display()}"


# --- Журнал действий (раунд 49) ---------------------------------------

LOG_AREA_SCHEDULE = "schedule"
LOG_AREA_CHANGES = "changes"
LOG_AREA_CALENDAR = "calendar"
LOG_AREA_REFERENCE = "reference"
LOG_AREA_PEOPLE = "people"
LOG_AREA_ACCOUNTS = "accounts"
LOG_AREA_DIARY = "diary"
LOG_AREA_SYSTEM = "system"

LOG_AREA_CHOICES = [
    (LOG_AREA_SCHEDULE, "Расписание"),
    (LOG_AREA_CHANGES, "Разовые правки"),
    (LOG_AREA_CALENDAR, "Календарь и семестры"),
    (LOG_AREA_REFERENCE, "Справочники"),
    (LOG_AREA_PEOPLE, "Группы и преподаватели"),
    (LOG_AREA_ACCOUNTS, "Пользователи и роли"),
    (LOG_AREA_DIARY, "Оценки"),
    (LOG_AREA_SYSTEM, "Система"),
]

LOG_CREATE = "create"
LOG_UPDATE = "update"
LOG_DELETE = "delete"
LOG_OTHER = "other"

LOG_ACTION_CHOICES = [
    (LOG_CREATE, "Добавлено"),
    (LOG_UPDATE, "Изменено"),
    (LOG_DELETE, "Удалено"),
    (LOG_OTHER, "Действие"),
]


class ActionLog(models.Model):
    """Одна строка журнала: кто, когда и что изменил.

    Логин и название группы записаны текстом: после удаления пользователя
    или группы строка остаётся понятной. Хранится два года
    (команда prune_action_log).
    """

    log_id = models.AutoField(primary_key=True)
    created_at = models.DateTimeField(default=timezone.now)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_column="actor_id",
    )
    actor_name = models.CharField(max_length=150, blank=True, default="")
    area = models.CharField(max_length=12, choices=LOG_AREA_CHOICES)
    action = models.CharField(max_length=8, choices=LOG_ACTION_CHOICES)
    object_type = models.CharField(max_length=40, blank=True, default="")
    object_id = models.IntegerField(null=True, blank=True)
    summary = models.CharField(max_length=300)
    # [{"f": "Кабинет", "o": "101", "n": "102"}, ...]
    changes = models.JSONField(default=list, blank=True)
    group = models.ForeignKey(
        Group,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_column="group_id",
    )
    group_name = models.CharField(max_length=100, blank=True, default="")
    on_date = models.DateField(null=True, blank=True)

    class Meta:
        db_table = "ActionLog"
        indexes = [
            models.Index(fields=["-created_at"], name="actionlog_time_idx"),
            models.Index(
                fields=["area", "-created_at"], name="actionlog_area_idx"
            ),
            models.Index(fields=["group"], name="actionlog_group_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    area__in=[value for value, _label in LOG_AREA_CHOICES]
                ),
                name="actionlog_area_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    action__in=[value for value, _label in LOG_ACTION_CHOICES]
                ),
                name="actionlog_action_valid",
            ),
        ]

    def __str__(self):
        return (
            f"{self.created_at:%d.%m.%Y %H:%M} "
            f"{self.actor_name}: {self.summary}"
        )


# --- Уведомления (раунд 50) -------------------------------------------

NOTE_SCHEDULE = "schedule"
NOTE_MARK = "mark"
NOTE_NOTE = "note"
NOTE_EXAM = "exam"
NOTE_PRACTICE = "practice"
NOTE_SYSTEM = "system"

NOTE_KIND_CHOICES = [
    (NOTE_SCHEDULE, "Расписание"),
    (NOTE_MARK, "Оценки"),
    (NOTE_NOTE, "Записки"),
    (NOTE_EXAM, "Экзамены"),
    (NOTE_PRACTICE, "Практика"),
    (NOTE_SYSTEM, "Система"),
]


class Notification(models.Model):
    """Уведомление человеку внутри сайта (вкладка и колокольчик в шапке).

    Хранится бессрочно. Человек сам отмечает прочитанным и удаляет;
    чужие уведомления ему недоступны.
    """

    notification_id = models.AutoField(primary_key=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
        db_column="user_id",
    )
    kind = models.CharField(max_length=8, choices=NOTE_KIND_CHOICES)
    title = models.CharField(max_length=120)
    text = models.CharField(max_length=400, blank=True, default="")
    # Куда ведёт уведомление (адрес внутри сайта)
    url = models.CharField(max_length=300, blank=True, default="")
    # К какой дате относится событие
    on_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "Notification"
        indexes = [
            models.Index(
                fields=["user", "-created_at"], name="notification_user_idx"
            ),
            models.Index(
                fields=["user", "read_at"], name="notification_unread_idx"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    kind__in=[value for value, _label in NOTE_KIND_CHOICES]
                ),
                name="notification_kind_valid",
            ),
        ]

    def __str__(self):
        return f"{self.title}: {self.text}"

    @property
    def is_read(self):
        return self.read_at is not None


# ---------------------------------------------------------------------
# Раунд 51: учебный год и периоды
# ---------------------------------------------------------------------

class AcademicYear(models.Model):
    """Учебный год: даты начала и конца. Название («2026/27») считается само.

    Семестры в нём не хранятся списком: семестр относится к году, если его
    даты попадают в даты года (см. semesters()).
    """

    year_id = models.AutoField(primary_key=True)
    start_date = models.DateField(db_column="start_date")
    end_date = models.DateField(db_column="end_date")

    class Meta:
        db_table = "AcademicYear"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gt=models.F("start_date")),
                name="academic_year_dates_order",
            ),
        ]

    @property
    def name(self):
        first, last = self.start_date.year, self.end_date.year

        if first == last:
            return str(first)

        return f"{first}/{str(last)[-2:]}"

    def semesters(self):
        """Семестры, которые пересекаются с годом, по порядку номеров."""
        return Semester.objects.filter(
            start_date__lte=self.end_date, end_date__gte=self.start_date
        ).order_by("semester_number")

    def __str__(self):
        return self.name


# Как период влияет на расписание
PERIOD_NONE = "none"
PERIOD_HIDES = "hides"
PERIOD_SESSION = "session"

PERIOD_EFFECT_CHOICES = [
    (PERIOD_NONE, "Только цвет в календаре"),
    (PERIOD_HIDES, "Пары бледные, поверх надпись"),
    (PERIOD_SESSION, "Экзаменационная сессия"),
]


class Period(models.Model):
    """Период со своими датами: практика, каникулы, сессия, праздник.

    Один справочник на все виды периодов. Период относится ко всему колледжу
    или к выбранным группам. Пересекающиеся периоды допустимы.
    """

    period_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=80)
    description = models.CharField(max_length=300, blank=True, default="")
    # Хранится уже с заданными яркостью и насыщенностью (palette.fix_color)
    color = models.CharField(
        max_length=7,
        default="#3b9be0",
        validators=[
            RegexValidator(
                r"^#[0-9a-fA-F]{6}$", "Цвет нужно указать в виде #RRGGBB."
            )
        ],
    )
    effect = models.CharField(
        max_length=8, choices=PERIOD_EFFECT_CHOICES, default=PERIOD_HIDES
    )
    start_date = models.DateField()
    end_date = models.DateField()
    for_all_groups = models.BooleanField(default=True)
    groups = models.ManyToManyField(
        Group, blank=True, related_name="periods", db_table="PeriodGroup"
    )

    class Meta:
        db_table = "Period"
        indexes = [
            models.Index(
                fields=["start_date", "end_date"], name="period_dates_idx"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F("start_date")),
                name="period_dates_order",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    effect__in=[value for value, _label in PERIOD_EFFECT_CHOICES]
                ),
                name="period_effect_valid",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.start_date:%d.%m.%Y} — {self.end_date:%d.%m.%Y})"


# ---------------------------------------------------------------------------
# Записки в субботней карточке (раунд 60)
# ---------------------------------------------------------------------------

MEMO_ALL = "all"
MEMO_GROUPS = "groups"
MEMO_STUDENTS = "students"

MEMO_SCOPE_CHOICES = [
    (MEMO_ALL, "Все группы"),
    (MEMO_GROUPS, "Выбранные группы"),
    (MEMO_STUDENTS, "Выбранные студенты"),
]

MEMO_TEXT_MAX = 500


class Memo(models.Model):
    """Записка: показывается в субботней карточке недели.

    Назначается на неделю (хранится дата её понедельника), а хранится
    бессрочно. Пишут преподаватели и админы; адресаты: все группы, выбранные
    группы или выбранные студенты.
    """

    memo_id = models.AutoField(primary_key=True)
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="memos_written",
        db_column="author_id",
    )
    week_start = models.DateField()
    text = models.CharField(max_length=MEMO_TEXT_MAX)
    bold = models.BooleanField(default=False)
    italic = models.BooleanField(default=False)
    # Цвет текста: только у админов; хранится уже с подобранной яркостью
    color = models.CharField(max_length=7, blank=True, default="")
    important = models.BooleanField(default=False)
    scope = models.CharField(
        max_length=8, choices=MEMO_SCOPE_CHOICES, default=MEMO_GROUPS
    )
    groups = models.ManyToManyField(
        Group, blank=True, related_name="memos", db_table="MemoGroup"
    )
    students = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        blank=True,
        related_name="memos_received",
        db_table="MemoStudent",
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "Memo"
        indexes = [
            models.Index(fields=["week_start"], name="memo_week_idx"),
        ]

    def __str__(self):
        return f"{self.week_start:%d.%m.%Y}: {self.text[:40]}"


# ---------------------------------------------------------------------
# Экзаменационные события (раунд 72)
# ---------------------------------------------------------------------

EXAM_EXAM = "exam"
EXAM_CREDIT = "credit"
EXAM_DEFENSE = "defense"
EXAM_RETAKE = "retake"
EXAM_CONSULT = "consult"
EXAM_QUALIFYING = "qualifying"

EXAM_KIND_CHOICES = [
    (EXAM_EXAM, "Экзамен"),
    (EXAM_CREDIT, "Зачёт"),
    (EXAM_DEFENSE, "Защита курсового"),
    (EXAM_RETAKE, "Пересдача"),
    (EXAM_CONSULT, "Консультация"),
    (EXAM_QUALIFYING, "Квалификационный экзамен"),
]

EXAM_TIME_MAX = 40
EXAM_COMMISSION_MAX = 300
EXAM_NOTE_MAX = 300


class ExamEvent(models.Model):
    """Экзаменационное событие группы: экзамен, зачёт, защита курсового,
    пересдача, консультация или квалификационный экзамен.

    В день события у группы обычных пар нет: расписание показывает синюю
    плашку. Время — свободный текст («9:00», «после обеда»). Комиссия — тоже
    текст, чтобы вписать внешнего члена (представителя предприятия).
    Назначает только администратор.
    """

    event_id = models.AutoField(primary_key=True)
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        related_name="exam_events",
        db_column="group_id",
    )
    pair = models.ForeignKey(
        Pair,
        on_delete=models.CASCADE,
        related_name="exam_events",
        db_column="pair",
    )
    kind = models.CharField(
        max_length=12, choices=EXAM_KIND_CHOICES, default=EXAM_EXAM
    )
    date = models.DateField()
    time_text = models.CharField(
        max_length=EXAM_TIME_MAX, blank=True, default=""
    )
    room = models.CharField(max_length=ROOM_MAX, blank=True, default="")
    examiner = models.ForeignKey(
        Teacher,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="exam_events",
        db_column="examiner_id",
    )
    commission = models.CharField(
        max_length=EXAM_COMMISSION_MAX, blank=True, default=""
    )
    note = models.CharField(max_length=EXAM_NOTE_MAX, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "ExamEvent"
        ordering = ["date", "event_id"]
        indexes = [
            models.Index(fields=["date"], name="exam_event_date_idx"),
            models.Index(fields=["group", "date"], name="exam_event_group_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(
                    kind__in=[value for value, _label in EXAM_KIND_CHOICES]
                ),
                name="exam_event_kind_valid",
            ),
        ]

    @property
    def kind_label(self):
        return dict(EXAM_KIND_CHOICES)[self.kind]

    def __str__(self):
        return f"{self.kind_label}: {self.pair} · {self.group} · {self.date:%d.%m.%Y}"


# --- Практика (раунд 75) ----------------------------------------------------

PRACTICE_NAME_MAX = 120
PRACTICE_NOTE_MAX = 300
PRACTICE_COMPANY_MAX = 200
PRACTICE_ADDRESS_MAX = 200
PRACTICE_BOSS_MAX = 150
PRACTICE_POST_MAX = 100
PRACTICE_ENTRY_TITLE_MAX = 100
PRACTICE_ENTRY_BODY_MAX = 5000
PRACTICE_REPORT_MAX = 400000
PRACTICE_GRADE_NOTE_MAX = 500
PRACTICE_IMAGE_MAX_BYTES = 5 * 1024 * 1024
PRACTICE_IMAGES_MAX = 40


class Practice(models.Model):
    """Практика группы: название, даты и руководитель от колледжа.

    Практика у всей группы одна, а предприятие у каждого студента своё
    (PracticeAssignment). Даты практики — отдельное поле; в календаре
    пары скрывает обычный период «Практика» (Период → «Пары бледные»),
    сайт только предупреждает, если такого периода у группы нет.
    """

    practice_id = models.AutoField(primary_key=True)
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        related_name="practices",
        db_column="group_id",
    )
    name = models.CharField(max_length=PRACTICE_NAME_MAX)
    start_date = models.DateField()
    end_date = models.DateField()
    # Руководитель от колледжа «по умолчанию»; у студента может быть свой
    supervisor = models.ForeignKey(
        Teacher,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="practices",
        db_column="supervisor_id",
    )
    note = models.CharField(
        max_length=PRACTICE_NOTE_MAX, blank=True, default=""
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "Practice"
        ordering = ["-start_date", "practice_id"]
        indexes = [
            models.Index(fields=["group", "start_date"], name="practice_group_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F("start_date")),
                name="practice_dates_order",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.group_id}): {self.start_date} — {self.end_date}"


class PracticeAssignment(models.Model):
    """Практика одного студента: предприятие, оба руководителя, свои даты."""

    assignment_id = models.AutoField(primary_key=True)
    practice = models.ForeignKey(
        Practice,
        on_delete=models.CASCADE,
        related_name="assignments",
        db_column="practice_id",
    )
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="practice_assignments",
        db_column="student_id",
    )
    company = models.CharField(
        max_length=PRACTICE_COMPANY_MAX, blank=True, default=""
    )
    address = models.CharField(
        max_length=PRACTICE_ADDRESS_MAX, blank=True, default=""
    )
    # Руководитель от предприятия: ФИО и должность текстом
    boss = models.CharField(max_length=PRACTICE_BOSS_MAX, blank=True, default="")
    boss_post = models.CharField(
        max_length=PRACTICE_POST_MAX, blank=True, default=""
    )
    # Руководитель от колледжа именно этого студента (пусто — как у практики)
    supervisor = models.ForeignKey(
        Teacher,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="practice_assignments",
        db_column="supervisor_id",
    )
    # Свои даты, если студент выходит позже или заканчивает раньше
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    note = models.CharField(
        max_length=PRACTICE_NOTE_MAX, blank=True, default=""
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "PracticeAssignment"
        indexes = [
            models.Index(fields=["student"], name="practice_assign_student_idx"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["practice", "student"], name="unique_practice_student"
            ),
            models.CheckConstraint(
                condition=models.Q(start_date__isnull=True)
                | models.Q(end_date__isnull=True)
                | models.Q(end_date__gte=models.F("start_date")),
                name="practice_assign_dates_order",
            ),
        ]

    def __str__(self):
        return f"{self.practice_id} · {self.student_id}: {self.company}"

    @property
    def effective_supervisor(self):
        return self.supervisor or self.practice.supervisor

    @property
    def effective_start(self):
        return self.start_date or self.practice.start_date

    @property
    def effective_end(self):
        return self.end_date or self.practice.end_date


class PracticeDiaryEntry(models.Model):
    """Запись дневника практики за один день (раунд 76)."""

    entry_id = models.AutoField(primary_key=True)
    assignment = models.ForeignKey(
        PracticeAssignment,
        on_delete=models.CASCADE,
        related_name="diary_entries",
        db_column="assignment_id",
    )
    title = models.CharField(max_length=PRACTICE_ENTRY_TITLE_MAX)
    entry_date = models.DateField()
    body = models.TextField(blank=True, default="")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_column="author_id",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "PracticeDiaryEntry"
        ordering = ["entry_date", "entry_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["assignment", "entry_date"],
                name="unique_practice_entry_day",
            ),
        ]

    def __str__(self):
        return f"{self.assignment_id} · {self.entry_date}: {self.title}"


class PracticeReport(models.Model):
    """Отчёт студента о практике и оценка руководителя (раунд 76).

    body — уже очищенный HTML (schedule.rich_text). Оценка — отдельная
    шкала 0–100 с комментарием; в средние баллы предметов она не входит.
    """

    report_id = models.AutoField(primary_key=True)
    assignment = models.OneToOneField(
        PracticeAssignment,
        on_delete=models.CASCADE,
        related_name="report",
        db_column="assignment_id",
    )
    body = models.TextField(blank=True, default="")
    edited_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    score = models.PositiveSmallIntegerField(null=True, blank=True)
    grade_comment = models.CharField(
        max_length=PRACTICE_GRADE_NOTE_MAX, blank=True, default=""
    )
    graded_at = models.DateTimeField(null=True, blank=True)
    graded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_column="graded_by_id",
    )

    class Meta:
        db_table = "PracticeReport"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(score__isnull=True)
                | models.Q(score__lte=100),
                name="practice_report_score_range",
            ),
        ]

    def __str__(self):
        return f"Отчёт {self.assignment_id}: {self.score}"


class PracticeImage(models.Model):
    """Картинка отчёта: хранится в базе (раздачи файлов в проекте нет)."""

    image_id = models.AutoField(primary_key=True)
    assignment = models.ForeignKey(
        PracticeAssignment,
        on_delete=models.CASCADE,
        related_name="images",
        db_column="assignment_id",
    )
    content = models.BinaryField()
    content_type = models.CharField(max_length=20)
    size = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "PracticeImage"
        indexes = [
            models.Index(fields=["assignment"], name="practice_image_assign_idx"),
        ]

    def __str__(self):
        return f"Картинка {self.image_id} ({self.size} байт)"


class PracticeCompany(models.Model):
    """Справочник предприятий практики (раунд 77).

    Администратор выбирает предприятие из списка или вводит новое: новое
    попадает сюда. Данные копируются в строку студента, поэтому правка
    справочника уже внесённые практики не меняет.
    """

    company_id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=PRACTICE_COMPANY_MAX)
    address = models.CharField(
        max_length=PRACTICE_ADDRESS_MAX, blank=True, default=""
    )
    boss = models.CharField(max_length=PRACTICE_BOSS_MAX, blank=True, default="")
    boss_post = models.CharField(
        max_length=PRACTICE_POST_MAX, blank=True, default=""
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "PracticeCompany"
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"), name="practice_company_name_unique"
            ),
        ]

    def __str__(self):
        return self.name


# --- Журнал загрузок данных (раунд 78) ----------------------------------

IMPORT_PREVIEW = "preview"
IMPORT_APPLIED = "applied"
IMPORT_ROLLED_BACK = "rolled_back"

IMPORT_STATUS_CHOICES = [
    (IMPORT_PREVIEW, "Предпросмотр"),
    (IMPORT_APPLIED, "Загружено"),
    (IMPORT_ROLLED_BACK, "Откачено"),
]

IMPORT_CREATED = "created"
IMPORT_UPDATED = "updated"


class ImportBatch(models.Model):
    """Одна загрузка файлов: от предпросмотра до отката.

    Пока идёт предпросмотр, в payload лежат прочитанные таблицы (чтобы
    админ мог поправить типы и столбцы и пересчитать), в plan — его выбор.
    После загрузки payload очищается, а в ImportRecord остаётся то, что
    загрузка добавила и изменила: по этому журналу её можно откатить.
    """

    batch_id = models.AutoField(primary_key=True)
    created_at = models.DateTimeField(default=timezone.now)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_column="user_id",
    )
    user_name = models.CharField(max_length=150, blank=True, default="")
    filenames = models.CharField(max_length=500, blank=True, default="")
    status = models.CharField(
        max_length=12, choices=IMPORT_STATUS_CHOICES, default=IMPORT_PREVIEW
    )
    payload = models.JSONField(default=list, blank=True)
    plan = models.JSONField(default=list, blank=True)
    # Ответы на вопросы предпросмотра («создать преподавателя?»), раунд 79:
    # {"items": {"teacher|ФИО": "yes"}, "yes_all": ["group"], "no_all": []}
    decisions = models.JSONField(default=dict, blank=True)
    summary = models.JSONField(default=dict, blank=True)
    applied_at = models.DateTimeField(null=True, blank=True)
    rolled_back_at = models.DateTimeField(null=True, blank=True)
    rolled_back_by = models.CharField(max_length=150, blank=True, default="")
    rollback_note = models.TextField(blank=True, default="")

    class Meta:
        db_table = "ImportBatch"
        ordering = ["-batch_id"]
        indexes = [
            models.Index(
                fields=["status", "created_at"], name="import_batch_status_idx"
            ),
        ]

    def __str__(self):
        return f"Загрузка №{self.batch_id}"


class ImportRecord(models.Model):
    """Что загрузка сделала с одной записью: добавила или изменила.

    before и after у изменённой записи содержат только изменившиеся поля
    (имя поля в базе -> значение), чтобы откат вернул их назад и не стёр
    более поздние правки тех же полей.
    """

    record_id = models.AutoField(primary_key=True)
    batch = models.ForeignKey(
        ImportBatch, on_delete=models.CASCADE, related_name="records",
        db_column="batch_id",
    )
    seq = models.PositiveIntegerField()
    model_label = models.CharField(max_length=80)
    object_pk = models.CharField(max_length=40)
    action = models.CharField(max_length=8)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = "ImportRecord"
        ordering = ["batch", "seq"]
        indexes = [
            models.Index(fields=["batch", "seq"], name="import_record_seq_idx"),
        ]

    def __str__(self):
        return f"{self.model_label} {self.object_pk}: {self.action}"


TRANSITION_APPLIED = "applied"
TRANSITION_ROLLED_BACK = "rolled_back"
TRANSITION_STATUS_CHOICES = [
    (TRANSITION_APPLIED, "Выполнен"),
    (TRANSITION_ROLLED_BACK, "Отменён"),
]


class GroupTransition(models.Model):
    """Один «элеватор»: перевод групп на следующий курс (раунд 81).

    В items лежит, что сделано с каждой переведённой группой: [{"group_id",
    "old_name", "new_name", "old_course", "new_course"}]. По этому списку
    переход можно отменить, пока группы не успели поменять вручную.
    """

    transition_id = models.AutoField(primary_key=True)
    created_at = models.DateTimeField(default=timezone.now)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_column="user_id",
    )
    user_name = models.CharField(max_length=150, blank=True, default="")
    status = models.CharField(
        max_length=12, choices=TRANSITION_STATUS_CHOICES,
        default=TRANSITION_APPLIED,
    )
    items = models.JSONField(default=list, blank=True)
    stayed = models.PositiveIntegerField(default=0)
    rolled_back_at = models.DateTimeField(null=True, blank=True)
    rolled_back_by = models.CharField(max_length=150, blank=True, default="")
    rollback_note = models.TextField(blank=True, default="")

    class Meta:
        db_table = "GroupTransition"
        ordering = ["-transition_id"]

    def __str__(self):
        return f"Переход групп №{self.transition_id}"


class SiteSetting(models.Model):
    """Одна настройка сайта, изменённая администратором (раунд 85).

    Хранятся только значения, отличающиеся от стандартных: нет строки —
    действует значение по умолчанию из schedule/site_settings.py.
    """

    key = models.CharField(max_length=40, primary_key=True)
    value = models.IntegerField()
    updated_at = models.DateTimeField(default=timezone.now)
    updated_by = models.CharField(max_length=150, blank=True, default="")

    class Meta:
        db_table = "SiteSetting"

    def __str__(self):
        return f"{self.key} = {self.value}"
