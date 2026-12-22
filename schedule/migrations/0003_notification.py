# Уведомления (раунд 50). Если `manage.py makemigrations --check` скажет,
# что есть изменения, удалите этот файл и создайте миграцию заново:
#     python manage.py makemigrations schedule
# Если ваша прошлая миграция называется иначе, чем 0002_actionlog,
# поправьте имя в dependencies.

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0002_actionlog"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Notification",
            fields=[
                (
                    "notification_id",
                    models.AutoField(primary_key=True, serialize=False),
                ),
                (
                    "kind",
                    models.CharField(
                        choices=[
                            ("schedule", "Расписание"),
                            ("mark", "Оценки"),
                            ("note", "Записки"),
                            ("exam", "Экзамены"),
                            ("system", "Система"),
                        ],
                        max_length=8,
                    ),
                ),
                ("title", models.CharField(max_length=120)),
                (
                    "text",
                    models.CharField(blank=True, default="", max_length=400),
                ),
                (
                    "url",
                    models.CharField(blank=True, default="", max_length=300),
                ),
                ("on_date", models.DateField(blank=True, null=True)),
                (
                    "created_at",
                    models.DateTimeField(default=django.utils.timezone.now),
                ),
                ("read_at", models.DateTimeField(blank=True, null=True)),
                (
                    "user",
                    models.ForeignKey(
                        db_column="user_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="notifications",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "Notification",
            },
        ),
        migrations.AddIndex(
            model_name="notification",
            index=models.Index(
                fields=["user", "-created_at"], name="notification_user_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="notification",
            index=models.Index(
                fields=["user", "read_at"], name="notification_unread_idx"
            ),
        ),
        migrations.AddConstraint(
            model_name="notification",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "kind__in",
                        ["schedule", "mark", "note", "exam", "system"],
                    )
                ),
                name="notification_kind_valid",
            ),
        ),
    ]
