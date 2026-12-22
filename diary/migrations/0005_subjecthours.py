# Учебный план в часах (раунд 70). Если `makemigrations --check` скажет, что
# есть изменения, удалите этот файл и выполните `python manage.py
# makemigrations diary`. Имена в dependencies поправьте, если у вас иначе.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("diary", "0004_subjectclosure"),
        ("schedule", "0008_day_validity"),
    ]

    operations = [
        migrations.CreateModel(
            name="SubjectHours",
            fields=[
                ("hours_id", models.AutoField(primary_key=True, serialize=False)),
                (
                    "total",
                    models.PositiveIntegerField(default=0, verbose_name="Всего часов"),
                ),
                (
                    "theory",
                    models.PositiveIntegerField(default=0, verbose_name="Теория"),
                ),
                (
                    "practice",
                    models.PositiveIntegerField(default=0, verbose_name="Практика"),
                ),
                (
                    "lab",
                    models.PositiveIntegerField(default=0, verbose_name="Лабораторные"),
                ),
                (
                    "consult",
                    models.PositiveIntegerField(default=0, verbose_name="Консультации"),
                ),
                (
                    "course",
                    models.PositiveIntegerField(default=0, verbose_name="Курсовой"),
                ),
                (
                    "group",
                    models.ForeignKey(
                        db_column="group_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="subject_hours",
                        to="schedule.group",
                    ),
                ),
                (
                    "pair",
                    models.ForeignKey(
                        db_column="pair",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="hours",
                        to="schedule.pair",
                    ),
                ),
                (
                    "semester",
                    models.ForeignKey(
                        db_column="semester_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="subject_hours",
                        to="schedule.semester",
                    ),
                ),
            ],
            options={
                "db_table": "DiarySubjectHours",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("pair", "group", "semester"),
                        name="unique_subject_hours",
                    )
                ],
            },
        ),
    ]
