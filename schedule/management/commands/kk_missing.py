"""Какие русские строки сайта ещё не переведены на казахский (раунд 82).

Пример:  python manage.py kk_missing > not_translated.tsv
Выдаёт таблицу «русская фраза, пустой столбец для перевода, где встречается»;
заполненные строки можно добавить в любой файл schedule/i18n/*.tsv.
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from schedule import i18n_extract, i18n_kk


class Command(BaseCommand):
    help = "Список русских строк сайта, которых нет в каталоге казахского перевода"

    def add_arguments(self, parser):
        parser.add_argument(
            "--no-python", action="store_true",
            help="искать только в шаблонах и скриптах",
        )

    def handle(self, *args, **options):
        catalog = i18n_kk.load_catalog()
        found = i18n_extract.collect(
            str(settings.BASE_DIR), include_python=not options["no_python"]
        )
        missing = [
            (key, sorted(places)) for key, places in sorted(found.items())
            if not _covered(catalog, key)
        ]

        for problem in catalog.problems:
            self.stderr.write(f"Ошибка каталога: {problem}")

        for key, places in missing:
            self.stdout.write(f"{key}\t\t{', '.join(places[:3])}")

        self.stderr.write(
            f"Не переведено: {len(missing)} из {len(found)}; "
            f"в каталоге фраз: {catalog.size}."
        )


def _covered(catalog, key):
    if key in catalog.exact:
        return True

    return catalog.node(key) is not None
