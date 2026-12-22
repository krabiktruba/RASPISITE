# Справочник предприятий практики (раунд 77). Если
# `makemigrations --check` скажет, что есть изменения, удалите этот файл и
# выполните `python manage.py makemigrations schedule`.

import django.db.models.functions.text
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0011_practice_diary_report"),
    ]

    operations = [
        migrations.CreateModel(
            name="PracticeCompany",
            fields=[
                ("company_id", models.AutoField(primary_key=True, serialize=False)),
                ("name", models.CharField(max_length=200)),
                ("address", models.CharField(blank=True, default="", max_length=200)),
                ("boss", models.CharField(blank=True, default="", max_length=150)),
                ("boss_post", models.CharField(blank=True, default="", max_length=100)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "db_table": "PracticeCompany",
                "ordering": ["name"],
            },
        ),
        migrations.AddConstraint(
            model_name="practicecompany",
            constraint=models.UniqueConstraint(
                django.db.models.functions.text.Lower("name"),
                name="practice_company_name_unique",
            ),
        ),
    ]
