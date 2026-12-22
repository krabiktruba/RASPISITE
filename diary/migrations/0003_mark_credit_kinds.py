# Отметки «зачтено» и «не зачтено» (раунд 66). Если `makemigrations --check`
# скажет, что есть изменения, удалите этот файл и выполните
# `python manage.py makemigrations diary`. Имя 0002_gradetype в dependencies
# поправьте, если у вас иначе.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("diary", "0002_gradetype"),
        ("schedule", "0007_pair_grading"),
    ]

    operations = [
        migrations.AlterField(
            model_name="mark",
            name="kind",
            field=models.CharField(
                choices=[
                    ("score", "Оценка"),
                    ("absent", "Н (не был)"),
                    ("ill", "Б (болеет)"),
                    ("pass", "З (зачтено)"),
                    ("fail", "НЗ (не зачтено)"),
                ],
                default="score",
                max_length=6,
            ),
        ),
    ]
