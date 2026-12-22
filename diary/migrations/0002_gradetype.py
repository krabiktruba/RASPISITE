# Типы оценок (раунд 65). Если `manage.py makemigrations --check` скажет, что
# есть изменения, удалите этот файл и создайте миграцию заново:
#     python manage.py makemigrations diary
# Если ваша первая миграция diary называется иначе, чем 0001_initial, или
# уже есть 0002, поправьте имя в dependencies (и номер этого файла).

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models
from django.db.models import Q

# Стартовые типы (копия diary.grade_types.INITIAL_TYPES на момент раунда 65)
INITIAL = (
    ("regular", "Обычная", "#666666", 20, "score",
     "Оценка за ответ на занятии, работу в классе."),
    ("test", "Контрольная", "#df8020", 10, "score",
     "Контрольная работа по пройденной теме."),
    ("lab", "Лабораторная / практическая", "#3ac571", 10, "score",
     "Лабораторная или практическая работа."),
    ("selfwork", "Самостоятельная", "#dfb120", 10, "score",
     "Самостоятельная работа."),
    ("coursework", "Курсовой", "#5a20df", 0, "score",
     "Курсовая работа или проект; в среднюю не входит."),
    ("exam", "Экзамен", "#205cdf", 50, "score",
     "Результат экзамена; он один за семестр."),
    ("credit", "Зачёт", "#20dfce", 0, "credit",
     "Зачёт / не зачёт: только по зачётным предметам."),
    ("final", "Итоговая за семестр", "#df207e", 0, "computed",
     "Считается по формуле из долей типов, вручную не ставится."),
)


def seed(apps, schema_editor):
    grade_type = apps.get_model("diary", "GradeType")
    mark = apps.get_model("diary", "Mark")

    for position, (code, name, color, weight, behavior, text) in enumerate(
        INITIAL, start=1
    ):
        grade_type.objects.get_or_create(
            code=code,
            defaults={
                "name": name, "color": color, "weight": weight,
                "behavior": behavior, "description": text,
                "position": position,
            },
        )

    regular = grade_type.objects.get(code="regular")
    mark.objects.filter(kind="score", grade_type__isnull=True).update(
        grade_type=regular
    )


class Migration(migrations.Migration):

    dependencies = [
        ("diary", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="GradeType",
            fields=[
                (
                    "type_id",
                    models.AutoField(primary_key=True, serialize=False),
                ),
                (
                    "code",
                    models.CharField(blank=True, default="", max_length=20),
                ),
                ("name", models.CharField(max_length=60, unique=True)),
                (
                    "description",
                    models.CharField(blank=True, default="", max_length=200),
                ),
                (
                    "color",
                    models.CharField(
                        default="#3b9be0",
                        max_length=7,
                        validators=[
                            django.core.validators.RegexValidator(
                                "^#[0-9a-fA-F]{6}$",
                                "Цвет нужно указать в виде #RRGGBB.",
                            )
                        ],
                    ),
                ),
                ("weight", models.SmallIntegerField(default=0)),
                (
                    "behavior",
                    models.CharField(
                        choices=[
                            ("score", "Баллы"),
                            ("credit", "Зачёт"),
                            ("computed", "По формуле"),
                        ],
                        default="score",
                        max_length=8,
                    ),
                ),
                ("is_hidden", models.BooleanField(default=False)),
                ("position", models.SmallIntegerField(default=0)),
            ],
            options={
                "db_table": "DiaryGradeType",
                "ordering": ["position", "type_id"],
            },
        ),
        migrations.AddConstraint(
            model_name="gradetype",
            constraint=models.UniqueConstraint(
                condition=~Q(code=""),
                fields=("code",),
                name="diary_grade_type_code",
            ),
        ),
        migrations.AddConstraint(
            model_name="gradetype",
            constraint=models.CheckConstraint(
                condition=Q(weight__gte=0, weight__lte=100),
                name="diary_grade_type_weight",
            ),
        ),
        migrations.AddField(
            model_name="mark",
            name="grade_type",
            field=models.ForeignKey(
                blank=True,
                db_column="grade_type",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="marks",
                to="diary.gradetype",
            ),
        ),
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
