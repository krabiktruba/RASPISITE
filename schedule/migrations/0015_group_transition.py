# Переход групп на следующий курс (раунд 81). Если `makemigrations --check`
# скажет, что есть изменения, удалите этот файл и выполните
# `python manage.py makemigrations schedule`.

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0014_import_decisions"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="GroupTransition",
            fields=[
                ("transition_id", models.AutoField(primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("user_name", models.CharField(blank=True, default="", max_length=150)),
                (
                    "status",
                    models.CharField(
                        choices=[("applied", "Выполнен"), ("rolled_back", "Отменён")],
                        default="applied",
                        max_length=12,
                    ),
                ),
                ("items", models.JSONField(blank=True, default=list)),
                ("stayed", models.PositiveIntegerField(default=0)),
                ("rolled_back_at", models.DateTimeField(blank=True, null=True)),
                ("rolled_back_by", models.CharField(blank=True, default="", max_length=150)),
                ("rollback_note", models.TextField(blank=True, default="")),
                (
                    "user",
                    models.ForeignKey(
                        blank=True,
                        db_column="user_id",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "GroupTransition",
                "ordering": ["-transition_id"],
            },
        ),
    ]
