# Ответы на вопросы предпросмотра загрузки (раунд 79). Если
# `makemigrations --check` скажет, что есть изменения, удалите этот файл и
# выполните `python manage.py makemigrations schedule`.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0013_import_batch"),
    ]

    operations = [
        migrations.AddField(
            model_name="importbatch",
            name="decisions",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
