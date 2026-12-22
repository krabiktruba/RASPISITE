from django.apps import AppConfig


class ScheduleConfig(AppConfig):
    name = 'schedule'

    def ready(self):
        # Журнал действий (раунд 49): подписка на изменения моделей
        from . import actionlog, import_journal, notifications, site_settings

        actionlog.connect()
        # Уведомления (раунд 50): правки расписания и новые оценки
        notifications.connect()
        # Журнал загрузок (раунд 78): запись изменений для отката
        import_journal.connect()
        # Настройки сайта (раунд 85): границы оценок для score_scale
        site_settings.connect()
