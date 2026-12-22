# Записки в субботней карточке (раунд 60). Если `manage.py makemigrations
# --check` скажет, что есть изменения, удалите этот файл и создайте
# миграцию заново:
#     python manage.py makemigrations schedule
# Если ваша прошлая миграция называется иначе, чем 0005_schedulechange_reason,
# поправьте имя в dependencies.

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0005_schedulechange_reason"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Memo",
            fields=[
                (
                    "memo_id",
                    models.AutoField(primary_key=True, serialize=False),
                ),
                ("week_start", models.DateField()),
                ("text", models.CharField(max_length=500)),
                ("bold", models.BooleanField(default=False)),
                ("italic", models.BooleanField(default=False)),
                (
                    "color",
                    models.CharField(blank=True, default="", max_length=7),
                ),
                ("important", models.BooleanField(default=False)),
                (
                    "scope",
                    models.CharField(
                        choices=[
                            ("all", "Все группы"),
                            ("groups", "Выбранные группы"),
                            ("students", "Выбранные студенты"),
                        ],
                        default="groups",
                        max_length=8,
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                (
                    "author",
                    models.ForeignKey(
                        blank=True,
                        db_column="author_id",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="memos_written",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "groups",
                    models.ManyToManyField(
                        blank=True,
                        db_table="MemoGroup",
                        related_name="memos",
                        to="schedule.group",
                    ),
                ),
                (
                    "students",
                    models.ManyToManyField(
                        blank=True,
                        db_table="MemoStudent",
                        related_name="memos_received",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "Memo",
            },
        ),
        migrations.AddIndex(
            model_name="memo",
            index=models.Index(fields=["week_start"], name="memo_week_idx"),
        ),
    ]
