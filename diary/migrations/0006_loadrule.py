# Правила нагрузки преподавателей (раунд 71). Если `makemigrations --check`
# скажет, что есть изменения, удалите этот файл и выполните `python manage.py
# makemigrations diary`.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("diary", "0005_subjecthours"),
    ]

    operations = [
        migrations.CreateModel(
            name="LoadRule",
            fields=[
                ("rule_id", models.AutoField(primary_key=True, serialize=False)),
                (
                    "max_week_hours",
                    models.PositiveIntegerField(
                        blank=True, null=True,
                        verbose_name="Часов в неделю не больше",
                    ),
                ),
                (
                    "max_day_pairs",
                    models.PositiveIntegerField(
                        blank=True, null=True,
                        verbose_name="Пар в день не больше",
                    ),
                ),
            ],
            options={
                "db_table": "DiaryLoadRule",
            },
        ),
    ]
