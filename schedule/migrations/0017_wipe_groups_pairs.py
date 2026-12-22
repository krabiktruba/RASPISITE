# Раунд 86, часть 1: стирание старых групп, пар и тегов групп.
#
# ВНИМАНИЕ: миграция СТИРАЕТ все группы, все пары и старые теги групп вместе
# со всем, что на них ссылается: расписание, правки, оценки, экзамены,
# записки, периоды практики, переходы курсов. Пользователи остаются, но без
# группы. Перед `python manage.py migrate` сделайте копию базы.
#
# Стирание и изменение таблиц лежат в разных миграциях: PostgreSQL не даёт
# менять таблицу в той же транзакции, где из неё удаляли строки.

from django.db import migrations


def wipe_old_data(apps, schema_editor):
    """Старые группы, пары и теги групп не подходят к новым правилам."""
    for name in ("GroupTransition", "Pair", "Group", "GroupTag"):
        apps.get_model("schedule", name).objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0016_site_setting"),
        # Оценки и записи дневника удаляются каскадом вместе с парами и
        # группами, поэтому их таблицы должны быть в состоянии миграции
        ("diary", "0007_exam_results"),
    ]

    operations = [
        migrations.RunPython(wipe_old_data, migrations.RunPython.noop),
    ]
