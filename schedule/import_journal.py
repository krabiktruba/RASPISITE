"""Запись изменений загрузки и откат (раунд 78).

Пока загрузка идёт внутри `with recording() as recorder:`, обработчики
сохранения моделей приложения schedule записывают, что добавлено и что
изменено (и прежние значения изменённых полей). Эти записи уходят в
ImportRecord. Откат:

1. возвращает прежние значения полей, но только те, которые с тех пор никто
   не менял (иначе правка человека была бы потеряна);
2. удаляет добавленные записи, начиная с тех, что созданы позже (пары раньше
   преподавателей и групп). Всё, что на них ссылается, удаляется вместе с
   ними, в том числе оценки дневника (так решено: «откатывать вместе с
   оценками»).

Один и тот же код выполняет и настоящий откат, и «пробный» (для страницы
подтверждения: в конце транзакция отменяется, а счётчики остаются).
"""

import json
from contextlib import contextmanager
from contextvars import ContextVar

from django.apps import apps
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import ProtectedError, RestrictedError
from django.db.models.signals import post_save, pre_save

from .models import IMPORT_CREATED, IMPORT_UPDATED, ImportRecord

# Эти модели загрузка не записывает: служебные, журнальные и справочник
# дней недели, который создаётся при первой загрузке расписания
SKIPPED = {"ActionLog", "Notification", "ImportBatch", "ImportRecord", "Weekday"}

LABELS = {
    "schedule.Teacher": "преподавателей",
    "schedule.TeacherTag": "тегов преподавателей",
    "schedule.Group": "групп",
    "schedule.GroupTag": "факультетов",
    "schedule.Pair": "пар (предмет + преподаватель)",
    "schedule.PairGroup": "привязок пар к группам",
    "schedule.Day": "ячеек расписания",
    "schedule.StudyHours": "времён пар",
    "schedule.BreakHours": "времён перемен",
    "diary.Mark": "оценок дневника",
}

_active = ContextVar("import_recorder", default=None)


class RollbackError(Exception):
    """Откат невозможен (текст для человека)."""


def label_text(label):
    return LABELS.get(label, label)


# ---------------------------------------------------------------------------
# Запись
# ---------------------------------------------------------------------------

def _tracked(sender):
    return (
        sender._meta.app_label == "schedule"
        and sender.__name__ not in SKIPPED
    )


def _names(model):
    return [f.attname for f in model._meta.concrete_fields if not f.primary_key]


def _plain(values):
    """Значения полей в виде, который кладётся в JSON (даты, время, числа)."""
    return json.loads(json.dumps(values, cls=DjangoJSONEncoder))


class Recorder:
    """Собирает записи загрузки: добавлено/изменено, в порядке появления."""

    def __init__(self):
        self.items = {}

    def created(self, label, pk):
        key = (label, str(pk))

        if key not in self.items:
            self.items[key] = {
                "model_label": label, "object_pk": str(pk),
                "action": IMPORT_CREATED, "before": None, "after": None,
            }

    def updated(self, label, pk, before, after):
        key = (label, str(pk))
        item = self.items.get(key)

        # Добавленную этой же загрузкой запись правка не меняет: откат её удалит
        if item is not None and item["action"] == IMPORT_CREATED:
            return

        if item is None:
            self.items[key] = {
                "model_label": label, "object_pk": str(pk),
                "action": IMPORT_UPDATED, "before": dict(before),
                "after": dict(after),
            }
            return

        for name, value in before.items():
            item["before"].setdefault(name, value)

        item["after"].update(after)

    def counts(self):
        """{'created': n, 'updated': n} и по моделям."""
        result = {IMPORT_CREATED: 0, IMPORT_UPDATED: 0}

        for item in self.items.values():
            result[item["action"]] += 1

        return result

    def save(self, batch):
        """Записывает собранное в ImportRecord."""
        ImportRecord.objects.bulk_create([
            ImportRecord(batch=batch, seq=number, **item)
            for number, item in enumerate(self.items.values(), start=1)
        ], batch_size=500)


@contextmanager
def recording():
    recorder = Recorder()
    token = _active.set(recorder)

    try:
        yield recorder
    finally:
        _active.reset(token)


def _on_pre_save(sender, instance, raw=False, **kwargs):
    recorder = _active.get()

    if recorder is None or raw or instance.pk is None or not _tracked(sender):
        return

    names = _names(sender)
    instance._import_old = (
        sender._default_manager.filter(pk=instance.pk).values(*names).first()
    )


def _on_post_save(sender, instance, created=False, raw=False, **kwargs):
    recorder = _active.get()

    if recorder is None or raw or not _tracked(sender):
        return

    label = sender._meta.label

    if created:
        recorder.created(label, instance.pk)
        return

    old = getattr(instance, "_import_old", None)
    instance._import_old = None

    if old is None:
        return

    before, after = {}, {}

    for field in sender._meta.concrete_fields:
        if field.primary_key:
            continue

        new_value = field.value_from_object(instance)

        if old[field.attname] != new_value:
            before[field.attname] = old[field.attname]
            after[field.attname] = new_value

    if before:
        recorder.updated(label, instance.pk, _plain(before), _plain(after))


_connected = False


def connect():
    """Подписаться на сохранения (вызывается из ScheduleConfig.ready)."""
    global _connected

    if _connected:
        return

    pre_save.connect(_on_pre_save, dispatch_uid="import-journal-pre")
    post_save.connect(_on_post_save, dispatch_uid="import-journal-post")
    _connected = True


# ---------------------------------------------------------------------------
# Откат
# ---------------------------------------------------------------------------

def _restore(records):
    """Возвращает прежние значения полей. (возвращено, оставлено)."""
    restored = kept = 0

    for record in reversed(records):
        if record.action != IMPORT_UPDATED:
            continue

        model = apps.get_model(record.model_label)
        fields = {f.attname: f for f in model._meta.concrete_fields}

        for name, value in (record.after or {}).items():
            field = fields.get(name)

            if field is None:
                continue

            changed = model._default_manager.filter(
                pk=record.object_pk, **{name: field.to_python(value)}
            ).update(**{name: field.to_python(record.before[name])})

            if changed:
                restored += 1
            else:
                kept += 1

    return restored, kept


def _protected_text(error):
    objects = (
        getattr(error, "protected_objects", None)
        or getattr(error, "restricted_objects", None) or []
    )
    names = sorted({str(item) for item in objects})[:3]

    return (
        "откат невозможен: добавленные загрузкой данные используются другими, "
        "не связанными с загрузкой записями ("
        + ", ".join(names) + "). Сначала удалите или перенесите их."
    )


def rollback(batch, dry_run=False):
    """Откатывает загрузку.

    Возвращает {"deleted": {модель: сколько}, "restored": n, "kept": n}.
    При dry_run ничего не меняется (счётчики те же, что дал бы откат).
    RollbackError — откат невозможен.
    """
    records = list(batch.records.order_by("seq"))
    result = {"deleted": {}, "restored": 0, "kept": 0}

    try:
        with transaction.atomic():
            result["restored"], result["kept"] = _restore(records)

            order = []
            pks = {}

            for record in records:
                if record.action != IMPORT_CREATED:
                    continue

                if record.model_label not in pks:
                    order.append(record.model_label)
                    pks[record.model_label] = []

                pks[record.model_label].append(record.object_pk)

            # Модели, появившиеся в загрузке позже (пары, ячейки), — первыми
            for label in reversed(order):
                model = apps.get_model(label)
                queryset = model._default_manager.filter(pk__in=pks[label])
                _total, per_model = queryset.delete()

                for name, count in per_model.items():
                    result["deleted"][name] = result["deleted"].get(name, 0) + count

            if dry_run:
                transaction.set_rollback(True)

    except (ProtectedError, RestrictedError) as error:
        raise RollbackError(_protected_text(error)) from None

    return result


def deleted_text(deleted):
    """«12 ячеек расписания, 3 пар (предмет + преподаватель)» по счётчикам."""
    parts = [
        f"{count} {label_text(label)}"
        for label, count in sorted(deleted.items()) if count
    ]

    return ", ".join(parts)
