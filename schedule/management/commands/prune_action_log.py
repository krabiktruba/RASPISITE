"""Удаляет из журнала действий записи старше двух лет (раунд 49).

    python manage.py prune_action_log            # старше 730 дней
    python manage.py prune_action_log --days 365

Запускайте раз в неделю или месяц (в Windows — «Планировщик заданий»).
"""

from django.core.management.base import BaseCommand, CommandError

from schedule.actionlog import KEEP_DAYS, prune


class Command(BaseCommand):
    help = "Удалить записи журнала действий старше заданного срока."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days", type=int, default=KEEP_DAYS,
            help=f"сколько дней хранить (по умолчанию {KEEP_DAYS})",
        )

    def handle(self, *args, **options):
        days = options["days"]

        if days < 1:
            raise CommandError("Срок хранения должен быть не меньше 1 дня.")

        deleted = prune(days)
        self.stdout.write(
            f"Удалено записей старше {days} дн.: {deleted}."
        )
