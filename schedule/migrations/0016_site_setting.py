# Настройки сайта (раунд 85). Если `makemigrations --check` скажет, что есть
# изменения, удалите этот файл и выполните `python manage.py makemigrations schedule`.

import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0015_group_transition"),
    ]

    operations = [
        migrations.CreateModel(
            name="SiteSetting",
            fields=[
                ("key", models.CharField(max_length=40, primary_key=True, serialize=False)),
                ("value", models.IntegerField()),
                ("updated_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_by", models.CharField(blank=True, default="", max_length=150)),
            ],
            options={"db_table": "SiteSetting"},
        ),
    ]
