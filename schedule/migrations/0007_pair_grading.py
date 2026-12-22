# Тип предмета: процентный / зачётный (раунд 66). Если
# `manage.py makemigrations --check` скажет, что есть изменения, удалите этот
# файл и выполните `python manage.py makemigrations schedule`.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0006_memo"),
    ]

    operations = [
        migrations.AddField(
            model_name="pair",
            name="grading",
            field=models.CharField(
                choices=[
                    ("percent", "Процентный (оценки баллами)"),
                    ("credit", "Зачётный (зачтено / не зачтено)"),
                ],
                default="percent",
                max_length=7,
                verbose_name="Тип предмета",
            ),
        ),
    ]
