# Практика (раунд 75). Если `makemigrations --check` скажет, что есть
# изменения, удалите этот файл и выполните `python manage.py makemigrations
# schedule`.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("schedule", "0009_examevent"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="notification",
            name="notification_kind_valid",
        ),
        migrations.AlterField(
            model_name="notification",
            name="kind",
            field=models.CharField(
                choices=[
                    ("schedule", "Расписание"),
                    ("mark", "Оценки"),
                    ("note", "Записки"),
                    ("exam", "Экзамены"),
                    ("practice", "Практика"),
                    ("system", "Система"),
                ],
                max_length=8,
            ),
        ),
        migrations.AddConstraint(
            model_name="notification",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "kind__in",
                        ["schedule", "mark", "note", "exam", "practice", "system"],
                    )
                ),
                name="notification_kind_valid",
            ),
        ),
        migrations.CreateModel(
            name="Practice",
            fields=[
                ("practice_id", models.AutoField(primary_key=True, serialize=False)),
                ("name", models.CharField(max_length=120)),
                ("start_date", models.DateField()),
                ("end_date", models.DateField()),
                ("note", models.CharField(blank=True, default="", max_length=300)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "group",
                    models.ForeignKey(
                        db_column="group_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="practices",
                        to="schedule.group",
                    ),
                ),
                (
                    "supervisor",
                    models.ForeignKey(
                        blank=True,
                        db_column="supervisor_id",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="practices",
                        to="schedule.teacher",
                    ),
                ),
            ],
            options={"db_table": "Practice", "ordering": ["-start_date", "practice_id"]},
        ),
        migrations.CreateModel(
            name="PracticeAssignment",
            fields=[
                ("assignment_id", models.AutoField(primary_key=True, serialize=False)),
                ("company", models.CharField(blank=True, default="", max_length=200)),
                ("address", models.CharField(blank=True, default="", max_length=200)),
                ("boss", models.CharField(blank=True, default="", max_length=150)),
                ("boss_post", models.CharField(blank=True, default="", max_length=100)),
                ("start_date", models.DateField(blank=True, null=True)),
                ("end_date", models.DateField(blank=True, null=True)),
                ("note", models.CharField(blank=True, default="", max_length=300)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "practice",
                    models.ForeignKey(
                        db_column="practice_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="assignments",
                        to="schedule.practice",
                    ),
                ),
                (
                    "student",
                    models.ForeignKey(
                        db_column="student_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="practice_assignments",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "supervisor",
                    models.ForeignKey(
                        blank=True,
                        db_column="supervisor_id",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="practice_assignments",
                        to="schedule.teacher",
                    ),
                ),
            ],
            options={"db_table": "PracticeAssignment"},
        ),
        migrations.AddIndex(
            model_name="practice",
            index=models.Index(fields=["group", "start_date"], name="practice_group_idx"),
        ),
        migrations.AddConstraint(
            model_name="practice",
            constraint=models.CheckConstraint(
                condition=models.Q(("end_date__gte", models.F("start_date"))),
                name="practice_dates_order",
            ),
        ),
        migrations.AddIndex(
            model_name="practiceassignment",
            index=models.Index(fields=["student"], name="practice_assign_student_idx"),
        ),
        migrations.AddConstraint(
            model_name="practiceassignment",
            constraint=models.UniqueConstraint(
                fields=("practice", "student"), name="unique_practice_student"
            ),
        ),
        migrations.AddConstraint(
            model_name="practiceassignment",
            constraint=models.CheckConstraint(
                condition=models.Q(("start_date__isnull", True))
                | models.Q(("end_date__isnull", True))
                | models.Q(("end_date__gte", models.F("start_date"))),
                name="practice_assign_dates_order",
            ),
        ),
    ]
