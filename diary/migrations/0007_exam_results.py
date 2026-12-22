# Допуск, пересдача, экзаменационная оценка (раунд 73). Если
# `makemigrations --check` скажет, что есть изменения, удалите этот файл и
# выполните `python manage.py makemigrations diary`.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("schedule", "0009_examevent"),
        ("diary", "0006_loadrule"),
    ]

    operations = [
        migrations.CreateModel(
            name="AdmissionRule",
            fields=[
                ("rule_id", models.AutoField(primary_key=True, serialize=False)),
                (
                    "pass_score",
                    models.PositiveSmallIntegerField(
                        default=50, verbose_name="Низкая оценка — ниже"
                    ),
                ),
                (
                    "min_average",
                    models.PositiveSmallIntegerField(
                        blank=True, null=True,
                        verbose_name="Допуск: средний балл не ниже",
                    ),
                ),
                (
                    "max_absences",
                    models.PositiveSmallIntegerField(
                        blank=True, null=True,
                        verbose_name="Допуск: пропусков не больше",
                    ),
                ),
            ],
            options={"db_table": "DiaryAdmissionRule"},
        ),
        migrations.AddConstraint(
            model_name="admissionrule",
            constraint=models.CheckConstraint(
                condition=models.Q(("pass_score__lte", 100)),
                name="diary_admission_pass_score",
            ),
        ),
        migrations.AddConstraint(
            model_name="admissionrule",
            constraint=models.CheckConstraint(
                condition=models.Q(("min_average__isnull", True))
                | models.Q(("min_average__lte", 100)),
                name="diary_admission_min_average",
            ),
        ),
        migrations.CreateModel(
            name="ExamEntry",
            fields=[
                ("entry_id", models.AutoField(primary_key=True, serialize=False)),
                ("admitted", models.BooleanField(blank=True, null=True)),
                (
                    "note",
                    models.CharField(blank=True, default="", max_length=200),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "event",
                    models.ForeignKey(
                        db_column="event_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="entries",
                        to="schedule.examevent",
                    ),
                ),
                (
                    "student",
                    models.ForeignKey(
                        db_column="student_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="exam_entries",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"db_table": "DiaryExamEntry"},
        ),
        migrations.AddConstraint(
            model_name="examentry",
            constraint=models.UniqueConstraint(
                fields=("event", "student"), name="unique_exam_entry"
            ),
        ),
        migrations.AddIndex(
            model_name="examentry",
            index=models.Index(
                fields=["student"], name="exam_entry_student_idx"
            ),
        ),
    ]
