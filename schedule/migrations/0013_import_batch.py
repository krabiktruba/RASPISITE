# Журнал загрузок данных (раунд 78). Если `makemigrations --check` скажет, что
# есть изменения, удалите этот файл и выполните
# `python manage.py makemigrations schedule`.

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0012_practice_company"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="ImportBatch",
            fields=[
                ("batch_id", models.AutoField(primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("user_name", models.CharField(blank=True, default="", max_length=150)),
                ("filenames", models.CharField(blank=True, default="", max_length=500)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("preview", "Предпросмотр"),
                            ("applied", "Загружено"),
                            ("rolled_back", "Откачено"),
                        ],
                        default="preview",
                        max_length=12,
                    ),
                ),
                ("payload", models.JSONField(blank=True, default=list)),
                ("plan", models.JSONField(blank=True, default=list)),
                ("summary", models.JSONField(blank=True, default=dict)),
                ("applied_at", models.DateTimeField(blank=True, null=True)),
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
                "db_table": "ImportBatch",
                "ordering": ["-batch_id"],
            },
        ),
        migrations.CreateModel(
            name="ImportRecord",
            fields=[
                ("record_id", models.AutoField(primary_key=True, serialize=False)),
                ("seq", models.PositiveIntegerField()),
                ("model_label", models.CharField(max_length=80)),
                ("object_pk", models.CharField(max_length=40)),
                ("action", models.CharField(max_length=8)),
                ("before", models.JSONField(blank=True, null=True)),
                ("after", models.JSONField(blank=True, null=True)),
                (
                    "batch",
                    models.ForeignKey(
                        db_column="batch_id",
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="records",
                        to="schedule.importbatch",
                    ),
                ),
            ],
            options={
                "db_table": "ImportRecord",
                "ordering": ["batch", "seq"],
            },
        ),
        migrations.AddIndex(
            model_name="importbatch",
            index=models.Index(
                fields=["status", "created_at"], name="import_batch_status_idx"
            ),
        ),
        migrations.AddIndex(
            model_name="importrecord",
            index=models.Index(
                fields=["batch", "seq"], name="import_record_seq_idx"
            ),
        ),
    ]
