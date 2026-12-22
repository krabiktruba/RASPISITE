"""Дневник: оценки и отметки студентов за занятия.

Приложение отдельное от расписания, но занятие определяется так же, как у
разовых правок расписания: дата + пара + номер пары в этот день (номер нужен,
потому что одна и та же пара может стоять в дне дважды).

Таблица создаётся миграциями Django (python manage.py migrate).
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Q

from schedule.limits import FIRST_PAIR, LAST_PAIR, pair_range_text
from schedule.models import ExamEvent, Group, Pair, Semester, Teacher

MARK_SCORE = "score"
MARK_ABSENT = "absent"
MARK_ILL = "ill"
MARK_PASS = "pass"   # зачтено (только зачётные предметы)
MARK_FAIL = "fail"   # не зачтено

MARK_CHOICES = [
    (MARK_SCORE, "Оценка"),
    (MARK_ABSENT, "Н (не был)"),
    (MARK_ILL, "Б (болеет)"),
    (MARK_PASS, "З (зачтено)"),
    (MARK_FAIL, "НЗ (не зачтено)"),
]

# Короткие подписи для отметок без баллов
MARK_SHORT = {
    MARK_ABSENT: "Н",
    MARK_ILL: "Б",
    MARK_PASS: "З",
    MARK_FAIL: "НЗ",
}

# Зачёт и незачёт: отметки зачётных предметов
CREDIT_KINDS = (MARK_PASS, MARK_FAIL)

MIN_SCORE = 0
MAX_SCORE = 100
FIRST_PAIR_NUMBER = FIRST_PAIR
LAST_PAIR_NUMBER = LAST_PAIR


# Как ведёт себя тип оценки
TYPE_SCORE = "score"      # баллы 0–100 вводит преподаватель
TYPE_CREDIT = "credit"    # зачёт / не зачёт (только зачётные предметы)
TYPE_COMPUTED = "computed"  # считается по формуле, вручную не ставится

TYPE_BEHAVIOR_CHOICES = [
    (TYPE_SCORE, "Баллы"),
    (TYPE_CREDIT, "Зачёт"),
    (TYPE_COMPUTED, "По формуле"),
]

TYPE_COLOR_DEFAULT = "#3b9be0"
MAX_WEIGHT = 100


class GradeType(models.Model):
    """Тип оценки: обычная, контрольная, экзамен и т. д.

    Заводит админ в «Конструкторе → Оценки». Цвет рисует метку под датой,
    вес — доля типа в итоговой оценке, в процентах (один на тип во всей
    системе). У стартовых типов есть код (code): по нему сайт находит их,
    даже если переименовали. Тип, по которому уже есть оценки, не удаляют, а
    скрывают: старые оценки остаются, новые с ним не ставятся.
    """

    type_id = models.AutoField(primary_key=True)
    code = models.CharField(max_length=20, blank=True, default="")
    name = models.CharField(max_length=60, unique=True)
    description = models.CharField(max_length=200, blank=True, default="")
    # Хранится с заданными яркостью и насыщенностью (schedule.palette.fix_color)
    color = models.CharField(
        max_length=7,
        default=TYPE_COLOR_DEFAULT,
        validators=[
            RegexValidator(
                r"^#[0-9a-fA-F]{6}$", "Цвет нужно указать в виде #RRGGBB."
            )
        ],
    )
    weight = models.SmallIntegerField(default=0)
    behavior = models.CharField(
        max_length=8, choices=TYPE_BEHAVIOR_CHOICES, default=TYPE_SCORE
    )
    is_hidden = models.BooleanField(default=False)
    position = models.SmallIntegerField(default=0)

    class Meta:
        db_table = "DiaryGradeType"
        ordering = ["position", "type_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["code"],
                condition=~Q(code=""),
                name="diary_grade_type_code",
            ),
            models.CheckConstraint(
                condition=Q(weight__gte=0, weight__lte=MAX_WEIGHT),
                name="diary_grade_type_weight",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_system(self):
        return bool(self.code)


class Mark(models.Model):
    """Одна запись дневника: студент, занятие и оценка (или Н / Б).

    На одно занятие у студента одна запись. Оценка по 100-балльной шкале
    либо отметка «Н» (не был) или «Б» (болеет); для отметок баллов нет.
    """

    mark_id = models.AutoField(primary_key=True)
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="diary_marks",
        db_column="student_id",
    )
    pair = models.ForeignKey(
        Pair,
        on_delete=models.CASCADE,
        related_name="diary_marks",
        db_column="pair",
    )
    lesson_date = models.DateField()
    pair_number = models.SmallIntegerField()
    kind = models.CharField(
        max_length=6,
        choices=MARK_CHOICES,
        default=MARK_SCORE,
    )
    score = models.SmallIntegerField(null=True, blank=True)
    # Тип оценки: у баллов — выбранный, у «З» и «НЗ» — «Зачёт», у «Н» и «Б»
    # его нет; у старых записей он пустой и читается как «обычная»
    grade_type = models.ForeignKey(
        GradeType,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="marks",
        db_column="grade_type",
    )
    # Кто поставил (при замене это может быть не преподаватель пары)
    teacher = models.ForeignKey(
        Teacher,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="diary_marks",
        db_column="teacher",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "DiaryMark"
        constraints = [
            models.UniqueConstraint(
                fields=["student", "pair", "lesson_date", "pair_number"],
                name="unique_diary_mark_slot",
            ),
            models.CheckConstraint(
                condition=(
                    Q(
                        kind=MARK_SCORE,
                        score__isnull=False,
                        score__gte=MIN_SCORE,
                        score__lte=MAX_SCORE,
                    )
                    | (~Q(kind=MARK_SCORE) & Q(score__isnull=True))
                ),
                name="diary_mark_kind_score",
            ),
            models.CheckConstraint(
                condition=Q(
                    pair_number__gte=FIRST_PAIR_NUMBER,
                    pair_number__lte=LAST_PAIR_NUMBER,
                ),
                name="diary_mark_pair_number",
            ),
        ]
        indexes = [
            # «Дневник студента»: его записи по датам
            models.Index(
                fields=["student", "lesson_date"],
                name="diary_mark_student_date",
            ),
            # «Журнал занятия»: все оценки одного занятия
            models.Index(
                fields=["pair", "lesson_date", "pair_number"],
                name="diary_mark_slot",
            ),
        ]

    def __str__(self):
        return f"{self.student_id} · {self.lesson_date}: {self.label}"

    @property
    def label(self):
        """Что показывать в дневнике: баллы, «Н», «Б», «З» или «НЗ»."""
        if self.kind == MARK_SCORE:
            return "" if self.score is None else str(self.score)

        return MARK_SHORT.get(self.kind, "")

    def clean(self):
        if not FIRST_PAIR_NUMBER <= (self.pair_number or 0) <= LAST_PAIR_NUMBER:
            raise ValidationError(
                {"pair_number": f"Номер пары должен быть {pair_range_text()}."}
            )

        if self.kind == MARK_SCORE:
            if self.score is None or not MIN_SCORE <= self.score <= MAX_SCORE:
                raise ValidationError(
                    {"score": "Оценка — число от 0 до 100."}
                )

        elif self.kind in MARK_SHORT:
            if self.score is not None:
                raise ValidationError(
                    {"score": "У отметки Н, Б, З или НЗ баллов нет."}
                )

        else:
            raise ValidationError({"kind": "Неизвестный вид записи."})


class SubjectClosure(models.Model):
    """Закрытый предмет: предмет группы за семестр, оценки которого не меняются.

    Предмет становится «законченным», когда семестр кончился, а закрыть его
    можно, когда у каждого студента группы есть итог (раунд 68). Пока запись
    есть, в таблице группы оценки этого предмета за даты семестра не
    правятся; администратор может открыть предмет заново (запись удаляется).
    """

    closure_id = models.AutoField(primary_key=True)
    pair = models.ForeignKey(
        Pair,
        on_delete=models.CASCADE,
        related_name="closures",
        db_column="pair",
    )
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        related_name="subject_closures",
        db_column="group_id",
    )
    semester = models.ForeignKey(
        Semester,
        on_delete=models.CASCADE,
        related_name="subject_closures",
        db_column="semester_id",
    )
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        db_column="closed_by",
    )
    closed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "DiarySubjectClosure"
        constraints = [
            models.UniqueConstraint(
                fields=["pair", "group", "semester"],
                name="unique_subject_closure",
            ),
        ]

    def __str__(self):
        return f"{self.pair} · {self.group} · {self.semester_id}"


class SubjectHours(models.Model):
    """Учебный план в часах: сколько часов отведено на предмет группы в семестре.

    «Всего» — норма семестра в академических часах (час = 45 минут, одна пара
    = два академических часа). Остальные поля — как эта норма разложена по
    видам занятий; в сумме виды не могут превышать «всего». Эти числа не
    ставят пары в расписание сами: по ним калькулятор часов (раунд 70)
    подсказывает, сколько пар в неделю нужно.
    """

    hours_id = models.AutoField(primary_key=True)
    pair = models.ForeignKey(
        Pair,
        on_delete=models.CASCADE,
        related_name="hours",
        db_column="pair",
    )
    group = models.ForeignKey(
        Group,
        on_delete=models.CASCADE,
        related_name="subject_hours",
        db_column="group_id",
    )
    semester = models.ForeignKey(
        Semester,
        on_delete=models.CASCADE,
        related_name="subject_hours",
        db_column="semester_id",
    )
    total = models.PositiveIntegerField("Всего часов", default=0)
    theory = models.PositiveIntegerField("Теория", default=0)
    practice = models.PositiveIntegerField("Практика", default=0)
    lab = models.PositiveIntegerField("Лабораторные", default=0)
    consult = models.PositiveIntegerField("Консультации", default=0)
    course = models.PositiveIntegerField("Курсовой", default=0)

    class Meta:
        db_table = "DiarySubjectHours"
        constraints = [
            models.UniqueConstraint(
                fields=["pair", "group", "semester"],
                name="unique_subject_hours",
            ),
        ]

    def __str__(self):
        return f"{self.pair} · {self.group} · {self.semester_id}: {self.total} ч"


class LoadRule(models.Model):
    """Правила нагрузки преподавателей (раунд 71): одна строка на весь сайт.

    Пустое значение — правила нет и предупреждений по нему не будет. Правила
    только предупреждают: поставить пару сверх предела можно.
    """

    rule_id = models.AutoField(primary_key=True)
    max_week_hours = models.PositiveIntegerField(
        "Часов в неделю не больше", null=True, blank=True
    )
    max_day_pairs = models.PositiveIntegerField(
        "Пар в день не больше", null=True, blank=True
    )

    class Meta:
        db_table = "DiaryLoadRule"

    @classmethod
    def current(cls):
        """Единственная строка правил (создаётся пустой при первом обращении)."""
        rule = cls.objects.order_by("pk").first()

        if rule is None:
            rule = cls.objects.create()

        return rule

    @property
    def is_empty(self):
        return not (self.max_week_hours or self.max_day_pairs)

    def __str__(self):
        return (
            f"≤ {self.max_week_hours or '—'} ч в неделю, "
            f"≤ {self.max_day_pairs or '—'} пар в день"
        )


class AdmissionRule(models.Model):
    """Правила допуска к экзамену и «низкой оценки» (раунд 73): одна строка.

    Допуск считает сайт (твой ответ C6.4, вариант «б»): студент не допущен,
    если средний балл по предмету до дня события ниже min_average или
    пропусков («Н») больше max_absences. Пустое значение — правила нет.
    Администратор может переопределить допуск каждому студенту вручную.
    pass_score — ниже этого балла оценка считается низкой: такие студенты
    попадают в список для пересдачи.
    """

    rule_id = models.AutoField(primary_key=True)
    pass_score = models.PositiveSmallIntegerField(
        "Низкая оценка — ниже", default=50
    )
    min_average = models.PositiveSmallIntegerField(
        "Допуск: средний балл не ниже", null=True, blank=True
    )
    max_absences = models.PositiveSmallIntegerField(
        "Допуск: пропусков не больше", null=True, blank=True
    )

    class Meta:
        db_table = "DiaryAdmissionRule"
        constraints = [
            models.CheckConstraint(
                condition=Q(pass_score__lte=MAX_SCORE),
                name="diary_admission_pass_score",
            ),
            models.CheckConstraint(
                condition=Q(min_average__isnull=True)
                | Q(min_average__lte=MAX_SCORE),
                name="diary_admission_min_average",
            ),
        ]

    @classmethod
    def current(cls):
        """Единственная строка правил (создаётся при первом обращении)."""
        rule = cls.objects.order_by("pk").first()

        if rule is None:
            rule = cls.objects.create()

        return rule

    def __str__(self):
        return (
            f"допуск: средний ≥ {self.min_average or '—'}, "
            f"пропусков ≤ {self.max_absences if self.max_absences is not None else '—'}; "
            f"низкая оценка < {self.pass_score}"
        )


class ExamEntry(models.Model):
    """Студент в событии: ручной допуск или участие в пересдаче (раунд 73).

    Для обычного события запись есть только у тех, кому администратор
    переопределил допуск (admitted True/False) или оставил заметку; у
    остальных допуск считается правилом. Для пересдачи запись — это сам
    студент в списке пересдачи. Оценка лежит в обычной записи дневника
    (Mark) на дату события.
    """

    entry_id = models.AutoField(primary_key=True)
    event = models.ForeignKey(
        ExamEvent,
        on_delete=models.CASCADE,
        related_name="entries",
        db_column="event_id",
    )
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="exam_entries",
        db_column="student_id",
    )
    # None — решает правило; True / False — решил администратор
    admitted = models.BooleanField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "DiaryExamEntry"
        constraints = [
            models.UniqueConstraint(
                fields=["event", "student"], name="unique_exam_entry"
            ),
        ]
        indexes = [
            models.Index(fields=["student"], name="exam_entry_student_idx"),
        ]

    def __str__(self):
        return f"{self.event_id} · {self.student_id}"
