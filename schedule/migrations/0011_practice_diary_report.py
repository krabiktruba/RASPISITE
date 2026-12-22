# Дневник, отчёт и картинки практики (раунд 76). Если
# `makemigrations --check` скажет, что есть изменения, удалите этот файл и
# выполните `python manage.py makemigrations schedule`.

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("schedule", "0010_practice"),
    ]

    operations = [
        migrations.CreateModel(
            name="PracticeDiaryEntry",
            fields=[
                ("entry_id", models.AutoField(primary_key=True, serialize=False)),
                ("title", models.CharField(max_length=100)),
                ("entry_date", models.DateField()),
                ("body", models.TextField(blank=True, default="")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "assignment",
                    models.ForeignKey(
                        db_column="assignment_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="diary_entries",
                        to="schedule.practiceassignment",
                    ),
                ),
                (
                    "author",
                    models.ForeignKey(
                        blank=True,
                        db_column="author_id",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "PracticeDiaryEntry",
                "ordering": ["entry_date", "entry_id"],
            },
        ),
        migrations.AddConstraint(
            model_name="practicediaryentry",
            constraint=models.UniqueConstraint(
                fields=("assignment", "entry_date"),
                name="unique_practice_entry_day",
            ),
        ),
        migrations.CreateModel(
            name="PracticeReport",
            fields=[
                ("report_id", models.AutoField(primary_key=True, serialize=False)),
                ("body", models.TextField(blank=True, default="")),
                ("edited_at", models.DateTimeField(blank=True, null=True)),
                ("submitted_at", models.DateTimeField(blank=True, null=True)),
                ("score", models.PositiveSmallIntegerField(blank=True, null=True)),
                (
                    "grade_comment",
                    models.CharField(blank=True, default="", max_length=500),
                ),
                ("graded_at", models.DateTimeField(blank=True, null=True)),
                (
                    "assignment",
                    models.OneToOneField(
                        db_column="assignment_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="report",
                        to="schedule.practiceassignment",
                    ),
                ),
                (
                    "graded_by",
                    models.ForeignKey(
                        blank=True,
                        db_column="graded_by_id",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"db_table": "PracticeReport"},
        ),
        migrations.AddConstraint(
            model_name="practicereport",
            constraint=models.CheckConstraint(
                condition=models.Q(("score__isnull", True), ("score__lte", 100), _connector="OR"),
                name="practice_report_score_range",
            ),
        ),
        migrations.CreateModel(
            name="PracticeImage",
            fields=[
                ("image_id", models.AutoField(primary_key=True, serialize=False)),
                ("content", models.BinaryField()),
                ("content_type", models.CharField(max_length=20)),
                ("size", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "assignment",
                    models.ForeignKey(
                        db_column="assignment_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="images",
                        to="schedule.practiceassignment",
                    ),
                ),
            ],
            options={"db_table": "PracticeImage"},
        ),
        migrations.AddIndex(
            model_name="practiceimage",
            index=models.Index(
                fields=["assignment"], name="practice_image_assign_idx"
            ),
        ),
    ]
