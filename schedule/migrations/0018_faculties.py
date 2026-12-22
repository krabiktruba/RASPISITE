# Раунд 86, часть 2: факультеты вместо тегов групп, пары привязаны к
# факультету и курсу. Если `makemigrations --check` скажет, что есть
# изменения, удалите этот файл и выполните
# `python manage.py makemigrations schedule`.

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0017_wipe_groups_pairs"),
    ]

    operations = [
        migrations.AddField(
            model_name="grouptag",
            name="code",
            field=models.CharField(
                default="ХХ",
                max_length=2,
                unique=True,
                validators=[
                    django.core.validators.RegexValidator(
                        "^[А-ЯЁ]{2}$",
                        "Код — две заглавные русские буквы, например ПО или ЮР.",
                    )
                ],
                verbose_name="Код факультета",
            ),
            preserve_default=False,
        ),
        migrations.AlterField(
            model_name="group",
            name="group_tag",
            field=models.ForeignKey(
                db_column="group_tag",
                on_delete=django.db.models.deletion.PROTECT,
                related_name="groups",
                to="schedule.grouptag",
            ),
        ),
        migrations.AddField(
            model_name="pair",
            name="faculty",
            field=models.ForeignKey(
                db_column="faculty",
                default=1,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="pairs",
                to="schedule.grouptag",
            ),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="pair",
            name="course",
            field=models.ForeignKey(
                db_column="course",
                default=1,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="pairs",
                to="schedule.course",
            ),
            preserve_default=False,
        ),
    ]
