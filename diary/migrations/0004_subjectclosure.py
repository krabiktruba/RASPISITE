# Закрытые предметы (раунд 68). Если `makemigrations --check` скажет, что есть
# изменения, удалите этот файл и выполните `python manage.py makemigrations
# diary`. Имена в dependencies поправьте, если у вас иначе.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("diary", "0003_mark_credit_kinds"),
        ("schedule", "0007_pair_grading"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="SubjectClosure",
            fields=[
                ("closure_id", models.AutoField(primary_key=True, serialize=False)),
                ("closed_at", models.DateTimeField(auto_now_add=True)),
                (
                    "closed_by",
                    models.ForeignKey(
                        blank=True,
                        db_column="closed_by",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "group",
                    models.ForeignKey(
                        db_column="group_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="subject_closures",
                        to="schedule.group",
                    ),
                ),
                (
                    "pair",
                    models.ForeignKey(
                        db_column="pair",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="closures",
                        to="schedule.pair",
                    ),
                ),
                (
                    "semester",
                    models.ForeignKey(
                        db_column="semester_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="subject_closures",
                        to="schedule.semester",
                    ),
                ),
            ],
            options={
                "db_table": "DiarySubjectClosure",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("pair", "group", "semester"),
                        name="unique_subject_closure",
                    )
                ],
            },
        ),
    ]
