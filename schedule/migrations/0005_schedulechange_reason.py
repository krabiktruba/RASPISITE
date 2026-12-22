# Причина отмены пары (раунд 56). Если `manage.py makemigrations --check`
# скажет, что есть изменения, удалите этот файл и создайте миграцию заново:
#     python manage.py makemigrations schedule

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0004_academicyear_period"),
    ]

    operations = [
        migrations.AddField(
            model_name="schedulechange",
            name="reason",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
    ]
