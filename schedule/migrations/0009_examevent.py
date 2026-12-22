# Экзаменационные события (раунд 72). Если `makemigrations --check` скажет,
# что есть изменения, удалите этот файл и выполните `python manage.py
# makemigrations schedule`. Имя 0008_day_validity поправьте, если у вас иное.

import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0008_day_validity"),
    ]

    operations = [
        migrations.CreateModel(
            name="ExamEvent",
            fields=[
                ("event_id", models.AutoField(primary_key=True, serialize=False)),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("exam", "Экзамен"),
                            ("credit", "Зачёт"),
                            ("defense", "Защита курсового"),
                            ("retake", "Пересдача"),
                            ("consult", "Консультация"),
                            ("qualifying", "Квалификационный экзамен"),
                        ],
                        default="exam",
                        max_length=12,
                    ),
                ),
                ("date", models.DateField()),
                (
                    "time_text",
                    models.CharField(blank=True, default="", max_length=40),
                ),
                (
                    "room",
                    models.CharField(blank=True, default="", max_length=20),
                ),
                (
                    "commission",
                    models.CharField(blank=True, default="", max_length=300),
                ),
                (
                    "note",
                    models.CharField(blank=True, default="", max_length=300),
                ),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                (
                    "examiner",
                    models.ForeignKey(
                        blank=True,
                        db_column="examiner_id",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="exam_events",
                        to="schedule.teacher",
                    ),
                ),
                (
                    "group",
                    models.ForeignKey(
                        db_column="group_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="exam_events",
                        to="schedule.group",
                    ),
                ),
                (
                    "pair",
                    models.ForeignKey(
                        db_column="pair",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="exam_events",
                        to="schedule.pair",
                    ),
                ),
            ],
            options={
                "db_table": "ExamEvent",
                "ordering": ["date", "event_id"],
                "indexes": [
                    models.Index(fields=["date"], name="exam_event_date_idx"),
                    models.Index(
                        fields=["group", "date"], name="exam_event_group_idx"
                    ),
                ],
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "kind__in",
                                [
                                    "exam",
                                    "credit",
                                    "defense",
                                    "retake",
                                    "consult",
                                    "qualifying",
                                ],
                            )
                        ),
                        name="exam_event_kind_valid",
                    ),
                ],
            },
        ),
    ]
