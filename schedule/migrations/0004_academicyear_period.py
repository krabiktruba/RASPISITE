# Учебные годы и периоды (раунд 51). Если `manage.py makemigrations --check`
# скажет, что есть изменения, удалите этот файл и создайте миграцию заново:
#     python manage.py makemigrations schedule
# Если ваша прошлая миграция называется иначе, чем 0003_notification,
# поправьте имя в dependencies.

import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0003_notification"),
    ]

    operations = [
        migrations.CreateModel(
            name="AcademicYear",
            fields=[
                (
                    "year_id",
                    models.AutoField(primary_key=True, serialize=False),
                ),
                ("start_date", models.DateField(db_column="start_date")),
                ("end_date", models.DateField(db_column="end_date")),
            ],
            options={
                "db_table": "AcademicYear",
            },
        ),
        migrations.AddConstraint(
            model_name="academicyear",
            constraint=models.CheckConstraint(
                condition=models.Q(("end_date__gt", models.F("start_date"))),
                name="academic_year_dates_order",
            ),
        ),
        migrations.CreateModel(
            name="Period",
            fields=[
                (
                    "period_id",
                    models.AutoField(primary_key=True, serialize=False),
                ),
                ("name", models.CharField(max_length=80)),
                (
                    "description",
                    models.CharField(blank=True, default="", max_length=300),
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
                (
                    "effect",
                    models.CharField(
                        choices=[
                            ("none", "Только цвет в календаре"),
                            ("hides", "Пары бледные, поверх надпись"),
                            ("session", "Экзаменационная сессия"),
                        ],
                        default="hides",
                        max_length=8,
                    ),
                ),
                ("start_date", models.DateField()),
                ("end_date", models.DateField()),
                ("for_all_groups", models.BooleanField(default=True)),
                (
                    "groups",
                    models.ManyToManyField(
                        blank=True,
                        db_table="PeriodGroup",
                        related_name="periods",
                        to="schedule.group",
                    ),
                ),
            ],
            options={
                "db_table": "Period",
            },
        ),
        migrations.AddIndex(
            model_name="period",
            index=models.Index(
                fields=["start_date", "end_date"], name="period_dates_idx"
            ),
        ),
        migrations.AddConstraint(
            model_name="period",
            constraint=models.CheckConstraint(
                condition=models.Q(("end_date__gte", models.F("start_date"))),
                name="period_dates_order",
            ),
        ),
        migrations.AddConstraint(
            model_name="period",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("effect__in", ["none", "hides", "session"])
                ),
                name="period_effect_valid",
            ),
        ),
    ]
