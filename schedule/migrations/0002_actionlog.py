# Журнал действий (раунд 49). Если `manage.py makemigrations --check` скажет,
# что есть изменения, удалите этот файл и создайте миграцию заново:
#     python manage.py makemigrations schedule

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ActionLog",
            fields=[
                ("log_id", models.AutoField(primary_key=True, serialize=False)),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                (
                    "actor_name",
                    models.CharField(blank=True, default="", max_length=150),
                ),
                (
                    "area",
                    models.CharField(
                        choices=[
                            ("schedule", "Расписание"),
                            ("changes", "Разовые правки"),
                            ("calendar", "Календарь и семестры"),
                            ("reference", "Справочники"),
                            ("people", "Группы и преподаватели"),
                            ("accounts", "Пользователи и роли"),
                            ("diary", "Оценки"),
                            ("system", "Система"),
                        ],
                        max_length=12,
                    ),
                ),
                (
                    "action",
                    models.CharField(
                        choices=[
                            ("create", "Добавлено"),
                            ("update", "Изменено"),
                            ("delete", "Удалено"),
                            ("other", "Действие"),
                        ],
                        max_length=8,
                    ),
                ),
                (
                    "object_type",
                    models.CharField(blank=True, default="", max_length=40),
                ),
                ("object_id", models.IntegerField(blank=True, null=True)),
                ("summary", models.CharField(max_length=300)),
                ("changes", models.JSONField(blank=True, default=list)),
                (
                    "group_name",
                    models.CharField(blank=True, default="", max_length=100),
                ),
                ("on_date", models.DateField(blank=True, null=True)),
                (
                    "actor",
                    models.ForeignKey(
                        blank=True,
                        db_column="actor_id",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "group",
                    models.ForeignKey(
                        blank=True,
                        db_column="group_id",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to="schedule.group",
                    ),
                ),
            ],
            options={
                "db_table": "ActionLog",
            },
        ),
        migrations.AddIndex(
            model_name="actionlog",
            index=models.Index(
                fields=["-created_at"], name="actionlog_time_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="actionlog",
            index=models.Index(
                fields=["area", "-created_at"], name="actionlog_area_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="actionlog",
            index=models.Index(fields=["group"], name="actionlog_group_idx"),
        ),
        migrations.AddConstraint(
            model_name="actionlog",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "area__in",
                        [
                            "schedule", "changes", "calendar", "reference",
                            "people", "accounts", "diary", "system",
                        ],
                    )
                ),
                name="actionlog_area_valid",
            ),
        ),
        migrations.AddConstraint(
            model_name="actionlog",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("action__in", ["create", "update", "delete", "other"])
                ),
                name="actionlog_action_valid",
            ),
        ),
    ]
