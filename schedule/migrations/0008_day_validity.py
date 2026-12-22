# Срок действия расписания (раунд 69): версии недельного шаблона группы.
# Если `manage.py makemigrations --check` скажет, что есть изменения, удалите
# этот файл и выполните `python manage.py makemigrations schedule`.

import datetime

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0007_pair_grading"),
    ]

    operations = [
        migrations.AddField(
            model_name="day",
            name="valid_from",
            field=models.DateField(default=datetime.date(2000, 1, 1)),
        ),
        migrations.AddField(
            model_name="day",
            name="valid_to",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.RemoveConstraint(
            model_name="day",
            name="unique_group_weekday_pair_week",
        ),
        migrations.AddConstraint(
            model_name="day",
            constraint=models.UniqueConstraint(
                fields=(
                    "group", "weekday", "pair_number", "week", "valid_from",
                ),
                name="unique_group_weekday_pair_week_from",
            ),
        ),
        migrations.AddConstraint(
            model_name="day",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(("valid_to__isnull", True))
                    | models.Q(("valid_to__gte", models.F("valid_from")))
                ),
                name="day_valid_range",
            ),
        ),
    ]
