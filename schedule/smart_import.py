"""Умная загрузка: от файлов до сохранения и отката (раунды 78–79).

Порядок такой:

1. start_batch   — файлы читаются в таблицы, для каждой автоматически
                   определяются тип данных и столбцы; всё кладётся в
                   ImportBatch со статусом «предпросмотр». В базе данных
                   ничего не меняется.
2. preview       — пробная загрузка: всё выполняется внутри транзакции,
                   которая в конце отменяется. Результат (сколько добавится,
                   какие ошибки) показывается на странице.
3. apply_batch   — то же самое по-настоящему. «Всё или ничего»: при любой
                   ошибке не сохраняется ни одна строка ни одной таблицы.
4. rollback_batch — откат последней загрузки (см. import_journal).

Сами строки загружает тот же код, что и строгая загрузка CSV
(csv_io.apply_rows): правила проверки у них общие.

Раунд 79: если в парах, расписании или кураторах встречается преподаватель
или группа, которых нет в базе, сайт не падает с ошибкой, а задаёт вопрос
(settle_unknown): создать / не создавать / для всех / отмена. Пока на
вопросы не ответили, применить загрузку нельзя. Пары, которые подразумевает
расписание, создаются сами. Таблицы, которые не удалось опознать по
правилам, может опознать ИИ (ai_assist; только подсказка, проверяется так
же строго, как и выбор человека).
"""

import hashlib
from collections import defaultdict
from datetime import timedelta

from django.db import DatabaseError, transaction
from django.utils import timezone

from . import (
    ai_assist,
    csv_io,
    import_journal,
    import_map,
    name_match,
    scan_read,
    table_read,
)
from .models import (
    IMPORT_APPLIED,
    IMPORT_PREVIEW,
    IMPORT_ROLLED_BACK,
    Group,
    ImportBatch,
    Teacher,
)

MAX_UPLOAD_BYTES = 30 * 1024 * 1024
PREVIEW_DAYS = 2
SAMPLE_ROWS = 5
SHOWN_ERRORS = 30
JOURNAL_ROWS = 30


class BatchGone(Exception):
    """Загрузка уже применена, отменена или устарела."""


# ---------------------------------------------------------------------------
# Сопоставление имён с тем, что уже есть в базе
# ---------------------------------------------------------------------------

def _is_short(name):
    words = name_match.fold(name).replace(".", " ").split()

    return any(len(word) == 1 for word in words[1:])


class Resolver:
    """Подменяет написание ФИО и названий групп на то, что уже в базе."""

    def __init__(self):
        self.refresh()

    def refresh(self):
        self.teacher_names = set()
        self.teacher_exact = defaultdict(set)
        self.teacher_person = defaultdict(set)
        self.group_names = set()
        self.group_keys = defaultdict(set)

        for name in Teacher.objects.values_list("teacher_name", flat=True):
            self.teacher_names.add(name)
            self.teacher_exact[name_match.exact_key(name)].add(name)
            self.teacher_person[name_match.person_key(name)].add(name)

        for name in Group.objects.values_list("group_name", flat=True):
            self.group_names.add(name)
            self.group_keys[name_match.group_key(name)].add(name)

    def teacher(self, raw):
        name = " ".join((raw or "").split())

        if not name or name in self.teacher_names:
            return name

        same = self.teacher_exact.get(name_match.exact_key(name))

        if same and len(same) == 1:
            return next(iter(same))

        near = {
            item for item in self.teacher_person.get(
                name_match.person_key(name), ()
            )
            if _is_short(name) or _is_short(item)
        }

        if len(near) == 1:
            return next(iter(near))

        return name

    def group(self, raw):
        name = " ".join((raw or "").split())

        if not name or name in self.group_names:
            return name

        same = self.group_keys.get(name_match.group_key(name))

        if same and len(same) == 1:
            return next(iter(same))

        return name_match.format_group_name(name)


# Какие столбцы каждого типа содержат ФИО и названия групп
_PEOPLE = {
    "teachers": ("ФИО",),
    "groups": ("Куратор",),
    "pairs": ("Преподаватель",),
    "schedule": ("Преподаватель",),
}
_GROUPS = {
    "groups": ("Название",),
    "pairs": ("Группа",),
    "schedule": ("Группа",),
}


def resolve_rows(kind, rows, resolver):
    """Приводит имена в строках к написанию из базы.

    Возвращает (строки, пояснения). Строки, ставшие одинаковыми после
    подмены, склеиваются в одну.
    """
    changed = defaultdict(int)
    result = []
    seen = set()
    merged = 0
    headers = csv_io.KINDS[kind]["headers"]

    for line, data in rows:
        data = dict(data)

        for column in _PEOPLE.get(kind, ()):
            value = data.get(column)

            if value:
                better = resolver.teacher(value)

                if better != " ".join(value.split()):
                    changed[(value, better)] += 1

                data[column] = better

        for column in _GROUPS.get(kind, ()):
            value = data.get(column)

            if value:
                better = resolver.group(value)

                if better != " ".join(value.split()):
                    changed[(value, better)] += 1

                data[column] = better

        key = tuple(data.get(name) for name in headers)

        if key in seen:
            merged += 1
            continue

        seen.add(key)
        result.append((line, data))

    notes = []

    for (before, after), count in sorted(changed.items())[:10]:
        notes.append(f"«{before}» записано как «{after}» (строк: {count}).")

    if len(changed) > 10:
        notes.append(f"И ещё замен написания: {len(changed) - 10}.")

    if merged:
        notes.append(
            f"После сопоставления имён одинаковыми стали строки, "
            f"пропущено повторов: {merged}."
        )

    return result, notes


# ---------------------------------------------------------------------------
# Неизвестные преподаватели и группы: вопросы человеку (раунд 79)
# ---------------------------------------------------------------------------

TYPE_TEACHER = "teacher"
TYPE_GROUP = "group"
YES, NO, YES_ALL, NO_ALL, CANCEL = "yes", "no", "yes_all", "no_all", "cancel"
CHOICES = (YES, NO, YES_ALL, NO_ALL, CANCEL)
_TYPE_WORD = {TYPE_TEACHER: "преподавателя", TYPE_GROUP: "группы"}

# Где в таблице каждого типа ссылки на преподавателей и группы
_TEACHER_REFS = {"groups": "Куратор", "pairs": "Преподаватель",
                 "schedule": "Преподаватель"}
_GROUP_REFS = {"pairs": "Группа", "schedule": "Группа"}


def token_of(kind, name):
    """Короткий код вопроса: по нему форма сообщает, о ком ответ."""
    return hashlib.sha1(f"{kind}|{name}".encode()).hexdigest()[:10]


def decide(decisions, kind, name):
    """YES / NO / None (вопрос ещё без ответа)."""
    decisions = decisions or {}
    own = (decisions.get("items") or {}).get(f"{kind}|{name}")

    if own in (YES, NO):
        return own

    if kind in (decisions.get("yes_all") or ()):
        return YES

    if kind in (decisions.get("no_all") or ()):
        return NO

    return None


def record_answer(decisions, questions, token, choice):
    """Запоминает ответ на вопрос с кодом token; возвращает новые решения.

    Для «да для всех» и «нет для всех» запоминается тип (все преподаватели
    или все группы). Ранее отданные ответы по отдельным именам остаются.
    """
    decisions = {
        "items": dict((decisions or {}).get("items") or {}),
        "yes_all": list((decisions or {}).get("yes_all") or []),
        "no_all": list((decisions or {}).get("no_all") or []),
    }
    question = next((q for q in questions if q["token"] == token), None)

    if question is None or choice not in CHOICES or choice == CANCEL:
        return decisions

    kind = question["type"]

    if choice in (YES, NO):
        decisions["items"][f"{kind}|{question['name']}"] = choice
        return decisions

    # «для всех» сильнее ранее отданного общего ответа противоположного вида
    target, other = (
        (decisions["yes_all"], decisions["no_all"]) if choice == YES_ALL
        else (decisions["no_all"], decisions["yes_all"])
    )

    if kind not in target:
        target.append(kind)

    if kind in other:
        other.remove(kind)

    return decisions


def _unknown_refs(kind, rows, resolver):
    """{(тип, имя): [номера строк]} — на кого ссылаются, но в базе их нет."""
    found = defaultdict(list)

    for line, data in rows:
        column = _TEACHER_REFS.get(kind)
        value = data.get(column) if column else None

        if value and value not in resolver.teacher_names:
            found[(TYPE_TEACHER, value)].append(line)

        column = _GROUP_REFS.get(kind)
        value = data.get(column) if column else None

        if value and value not in resolver.group_names:
            found[(TYPE_GROUP, value)].append(line)

    return found


def course_of(name):
    """Курс по названию группы («ПО-107» → «1») или None."""
    return import_map.course_from_name(name) or None


def _create_unknown(typ, name, line, dry_run):
    """Создаёт преподавателя или группу. (создано, тексты ошибок)."""
    if typ == TYPE_TEACHER:
        kind = "teachers"
        data = {"ФИО": name, "Тег": None}
    else:
        kind = "groups"
        data = {
            "Название": name,
            "Курс": course_of(name),
            "Смена": None, "Куратор": None, "Факультет": None,
        }

    report = csv_io.new_report(kind, dry_run)
    csv_io.apply_rows(kind, [(line, data)], report)

    return report["created"], report["errors"]


def settle_unknown(kind, rows, resolver, decisions, report, dry_run):
    """Разбирается с именами, которых нет в базе.

    Возвращает (строки, вопросы). Строки с неизвестным именем при «да»
    остаются (имя создано), при «нет» и без ответа — выбрасываются.
    """
    unknown = _unknown_refs(kind, rows, resolver)

    if not unknown:
        return rows, []

    dropped = set()
    questions = []
    made = defaultdict(int)
    skipped = defaultdict(int)
    declined = set()

    for (typ, name), lines in sorted(unknown.items()):
        answer = decide(decisions, typ, name)
        can_create = (
            typ == TYPE_TEACHER or course_of(name) is not None
        )

        if answer == YES and not can_create:
            answer = None

        if answer == YES:
            created, errors = _create_unknown(typ, name, lines[0], dry_run)
            made[typ] += created
            report["errors"].extend(errors)
            resolver.refresh()
        elif kind == "groups" and answer == NO:
            # Куратор не создан: группа загружается без смены куратора
            declined.add((typ, name))
            report["notes"].append(
                f"Куратор «{name}» не создан: у групп ({len(lines)}) "
                f"куратор остаётся прежним."
            )
        else:
            dropped.update((typ, name, line) for line in lines)
            skipped[(typ, name)] += len(lines)

            if answer is None:
                questions.append({
                    "type": typ,
                    "name": name,
                    "token": token_of(typ, name),
                    "count": len(lines),
                    "lines": lines[:5],
                    "table": report.get("name", ""),
                    "can_create": can_create,
                    "course": course_of(name) if typ == TYPE_GROUP else None,
                })

    if made[TYPE_TEACHER]:
        report["notes"].append(
            f"Преподавателей добавлено автоматически: {made[TYPE_TEACHER]}."
        )

    if made[TYPE_GROUP]:
        report["notes"].append(
            f"Групп добавлено автоматически: {made[TYPE_GROUP]}."
        )

    report["created"] += made[TYPE_TEACHER] + made[TYPE_GROUP]

    for (typ, name), count in sorted(skipped.items()):
        word = "преподавателя" if typ == TYPE_TEACHER else "группы"
        report["notes"].append(
            f"Строки пропущены: {word} «{name}» нет в базе (строк: {count})."
        )

    kept = []

    for line, data in rows:
        if any(
            (typ, name, line) in dropped
            for typ, name in _row_refs(kind, data)
        ):
            continue

        if declined and data.get("Куратор") and (
            TYPE_TEACHER, data["Куратор"]
        ) in declined:
            data = {**data, "Куратор": None}

        kept.append((line, data))

    return kept, questions


def _row_refs(kind, data):
    column = _TEACHER_REFS.get(kind)

    if column and data.get(column):
        yield TYPE_TEACHER, data[column]

    column = _GROUP_REFS.get(kind)

    if column and data.get(column):
        yield TYPE_GROUP, data[column]


def make_implied_pairs(rows, report, dry_run):
    """Пары, которые подразумевает расписание, но которых ещё нет."""
    seen = []
    keys = set()

    for line, data in rows:
        key = (data.get("Группа"), data.get("Предмет"), data.get("Преподаватель"))

        if key not in keys and all(key):
            keys.add(key)
            seen.append((line, {
                "Группа": key[0], "Предмет": key[1], "Преподаватель": key[2],
            }))

    if not seen:
        return

    pair_report = csv_io.new_report("pairs", dry_run)
    csv_io.apply_rows("pairs", seen, pair_report)
    report["errors"].extend(pair_report["errors"])

    if pair_report["created"]:
        report["created"] += pair_report["created"]
        report["notes"].append(
            "Связок «группа — предмет — преподаватель» создано "
            f"автоматически по расписанию: {pair_report['created']}."
        )


# ---------------------------------------------------------------------------
# Пробная и настоящая загрузка
# ---------------------------------------------------------------------------

def _sample(kind, rows):
    headers = csv_io.KINDS[kind]["headers"]

    return [
        [
            "—" if data.get(name) is None else data.get(name)
            for name in headers
        ]
        for _line, data in rows[:SAMPLE_ROWS]
    ]


def run(tables, plans, dry_run=True, decisions=None):
    """Выполняет все таблицы в порядке зависимостей одной транзакцией.

    Возвращает {"results": [отчёт таблицы или None], "failed": bool,
    "pending": bool, "questions": [...], "created": n, "updated": n,
    "unchanged": n}. Сохраняется только если нет ни одной ошибки, нет
    вопросов без ответа и dry_run выключен.
    """
    results = [None] * len(tables)
    questions = []
    chosen = [
        index for index, plan in enumerate(plans)
        if plan.get("kind") and not plan.get("skip")
    ]
    chosen.sort(key=lambda i: (import_map.KIND_ORDER.index(plans[i]["kind"]), i))
    failed = False

    try:
        with transaction.atomic():
            if any(plans[i]["kind"] == "schedule" for i in chosen):
                csv_io.ensure_weekdays()

            resolver = Resolver()

            for index in chosen:
                plan = plans[index]
                kind = plan["kind"]
                report = csv_io.new_report(kind, dry_run)
                report["name"] = tables[index].name
                rows, notes = import_map.convert(tables[index], plan)
                report["notes"] = notes
                missing = import_map.missing_required(kind, plan.get("map", {}))

                if missing:
                    report["fatal"] = (
                        "не найдены столбцы: " + ", ".join(missing)
                    )
                elif not rows:
                    report["fatal"] = "в таблице нет строк с данными"
                elif len(rows) > csv_io.MAX_ROWS:
                    report["fatal"] = (
                        f"в таблице больше {csv_io.MAX_ROWS} строк: "
                        f"разбейте файл на части"
                    )
                else:
                    resolver.refresh()
                    rows, more = resolve_rows(kind, rows, resolver)
                    report["notes"] = notes + more
                    rows, asked = settle_unknown(
                        kind, rows, resolver, decisions, report, dry_run
                    )
                    questions.extend(asked)

                    if kind == "schedule":
                        make_implied_pairs(rows, report, dry_run)

                    report["rows"] = len(rows)
                    report["sample"] = _sample(kind, rows)
                    csv_io.apply_rows(kind, rows, report)

                results[index] = report

                if report["fatal"] or report["errors"]:
                    failed = True

            if dry_run or failed or questions:
                transaction.set_rollback(True)

    except DatabaseError as exc:
        failed = True
        questions = []
        results = [None] * len(tables)

        for index in chosen:
            report = csv_io.new_report(plans[index]["kind"], dry_run)
            report["name"] = tables[index].name
            report["notes"] = []
            report["fatal"] = f"ошибка базы данных ({exc})"
            results[index] = report

    totals = {"created": 0, "updated": 0, "unchanged": 0}

    for report in results:
        if report:
            for key in totals:
                totals[key] += report.get(key, 0)

    return {
        "results": results,
        "failed": failed,
        "pending": bool(questions),
        "questions": _merge_questions(questions),
        **totals,
    }


def _merge_questions(questions):
    """Один вопрос на одного человека или группу, даже если он в нескольких таблицах."""
    merged = {}

    for question in questions:
        old = merged.get(question["token"])

        if old is None:
            merged[question["token"]] = dict(question)
        else:
            old["count"] += question["count"]
            old["lines"] = (old["lines"] + question["lines"])[:5]

            if question["table"] not in old["table"]:
                old["table"] += ", " + question["table"]

    return sorted(merged.values(), key=lambda q: (q["type"], q["name"]))


# ---------------------------------------------------------------------------
# Шаги
# ---------------------------------------------------------------------------

def purge_old_previews():
    ImportBatch.objects.filter(
        status=IMPORT_PREVIEW,
        created_at__lt=timezone.now() - timedelta(days=PREVIEW_DAYS),
    ).delete()


def start_batch(user, files):
    """Читает файлы и создаёт предпросмотр. (загрузка или None, проблемы)."""
    purge_old_previews()
    scanner = scan_read.scanner_from_settings()
    tables, problems = table_read.read_files(files, scanner)
    problems = list(problems) + scanner.warnings

    if not tables:
        return None, problems or ["в файлах нет таблиц с данными"]

    plans = [import_map.auto_plan(table) for table in tables]
    problems = list(problems)
    problems.extend(ai_fill(tables, plans))
    names = ", ".join(name for name, _raw in files)

    batch = ImportBatch.objects.create(
        user=user if getattr(user, "pk", None) else None,
        user_name=(user.get_username() if user else "")[:150],
        filenames=names[:500],
        status=IMPORT_PREVIEW,
        payload=table_read.tables_to_json(tables),
        plan=plans,
    )

    return batch, problems


AI_MAX_TABLES = 4


def needs_ai(plan):
    """Правила не справились: тип не определён или не найдены нужные столбцы."""
    kind = plan.get("kind")

    if plan.get("skip"):
        return False

    if kind not in import_map.SPECS:
        return True

    return bool(import_map.missing_required(kind, plan.get("map", {})))


def ask_ai_for(table, config=None, post=None):
    """План от ИИ для одной таблицы. (план или None, текст ошибки или "")."""
    config = config or ai_assist.get_config()

    if config is None:
        return None, "ИИ не подключён (см. настройки AI_IMPORT_URL)."

    try:
        return ai_assist.suggest(table, config, post=post), ""
    except ai_assist.AiError as exc:
        return None, f"ИИ: {exc}."


def ai_fill(tables, plans, post=None):
    """Просит ИИ разобрать таблицы, которые не разобрали правила.

    Планы меняются на месте. Возвращает тексты предупреждений. Если ИИ не
    подключён, ничего не делает (молча: правила работают сами).
    """
    config = ai_assist.get_config()

    if config is None:
        return []

    notes = []
    asked = 0

    for index, table in enumerate(tables):
        if not needs_ai(plans[index]):
            continue

        if asked >= AI_MAX_TABLES:
            notes.append(
                "ИИ разобрал только первые таблицы; для остальных нажмите "
                "«Спросить ИИ» в предпросмотре."
            )
            break

        asked += 1

        try:
            plan = ai_assist.suggest(table, config, post=post)
        except ai_assist.AiUnavailable as exc:
            notes.append(f"ИИ недоступен: {exc}. Таблицы разобраны правилами.")
            break
        except ai_assist.AiError as exc:
            notes.append(f"ИИ не смог разобрать «{table.name}»: {exc}.")
            continue

        plan["skip"] = False
        plans[index] = plan

    return notes


def load_batch(batch):
    """(таблицы, планы) загрузки; планы достраиваются, если их не хватает."""
    tables = table_read.tables_from_json(batch.payload)
    plans = list(batch.plan or [])

    while len(plans) < len(tables):
        plans.append(import_map.auto_plan(tables[len(plans)]))

    return tables, plans[:len(tables)]


def update_plans(tables, plans, post):
    """Новые планы по данным формы предпросмотра.

    Поля: kind_<i> («skip», пусто или тип), head_<i> (строка заголовков),
    map_<i>_<j> (номер столбца файла для j-й цели типа; пусто — нет).
    """
    result = []

    for index, table in enumerate(tables):
        old = dict(plans[index])
        chosen = (post.get(f"kind_{index}") or "").strip()
        head_raw = (post.get(f"head_{index}") or "").strip()
        header_row = old.get("header_row")

        if head_raw.isdigit() and int(head_raw) < len(table.rows):
            header_row = int(head_raw)

        if chosen == "skip":
            old["skip"] = True
            result.append(old)
            continue

        old["skip"] = False

        if chosen not in import_map.SPECS:
            result.append({**old, "kind": None})
            continue

        if chosen != old.get("kind") or header_row != old.get("header_row"):
            plan = import_map.plan_for_kind(table, chosen, header_row)
            plan["skip"] = False
            result.append(plan)
            continue

        mapping = {}
        width = max((len(row) for row in table.rows), default=0)

        for number, target in enumerate(import_map.targets_of(chosen)):
            raw = (post.get(f"map_{index}_{number}") or "").strip()

            if raw.isdigit() and int(raw) < width:
                mapping[target] = int(raw)

        used = set()
        clean = {}

        for target, column in mapping.items():
            if column not in used:
                clean[target] = column
                used.add(column)

        if clean != old.get("map"):
            old["by"] = None
            old["comment"] = ""

        old["map"] = clean
        old["auto"] = False
        result.append(old)

    return result


def signature(plans):
    """Что в плане важно для результата (чтобы заметить, что выбор менялся)."""
    return [
        (
            plan.get("kind"), bool(plan.get("skip")), plan.get("header_row"),
            sorted((plan.get("map") or {}).items()),
        )
        for plan in plans
    ]


def undecided(tables, plans):
    """Названия таблиц, для которых не выбран ни тип, ни «не загружать»."""
    return [
        table.name for table, plan in zip(tables, plans, strict=True)
        if not plan.get("kind") and not plan.get("skip")
    ]


def preview(batch):
    """Пробный прогон по сохранённому плану. (таблицы, планы, итог)."""
    tables, plans = load_batch(batch)

    return tables, plans, run(
        tables, plans, dry_run=True, decisions=batch.decisions
    )


def apply_batch(batch, tables, plans):
    """Настоящая загрузка. Возвращает итог run(); сохранено, если failed нет.

    BatchGone — загрузку уже применили или отменили.
    """
    with transaction.atomic():
        locked = ImportBatch.objects.select_for_update().filter(
            pk=batch.pk, status=IMPORT_PREVIEW
        ).first()

        if locked is None:
            raise BatchGone

        with import_journal.recording() as recorder:
            outcome = run(
                tables, plans, dry_run=False, decisions=locked.decisions
            )

        locked.plan = plans

        if outcome["failed"] or outcome["pending"]:
            locked.save(update_fields=["plan"])

            return outcome

        recorder.save(locked)
        locked.status = IMPORT_APPLIED
        locked.applied_at = timezone.now()
        locked.payload = []
        locked.summary = summary_of(outcome, recorder)
        locked.save()

    return outcome


def summary_of(outcome, recorder):
    tables = []

    for report in outcome["results"]:
        if report:
            tables.append({
                "name": report.get("name", ""),
                "kind": report.get("kind", ""),
                "title": report.get("title", ""),
                "created": report.get("created", 0),
                "updated": report.get("updated", 0),
                "unchanged": report.get("unchanged", 0),
            })

    return {
        "tables": tables,
        "created": outcome["created"],
        "updated": outcome["updated"],
        "unchanged": outcome["unchanged"],
        "records": recorder.counts(),
    }


def summary_text(summary):
    if not summary:
        return ""

    return (
        f"добавлено {summary.get('created', 0)}, "
        f"обновлено {summary.get('updated', 0)}, "
        f"без изменений {summary.get('unchanged', 0)}"
    )


def last_applied():
    """Последняя применённая и не откаченная загрузка (её можно откатить)."""
    return ImportBatch.objects.filter(status=IMPORT_APPLIED).order_by(
        "-batch_id"
    ).first()


def rollback_batch(batch, user, dry_run=False):
    """Откат загрузки; только последней из применённых.

    Возвращает итог import_journal.rollback; RollbackError — нельзя.
    """
    with transaction.atomic():
        locked = ImportBatch.objects.select_for_update().filter(
            pk=batch.pk
        ).first()

        if locked is None or locked.status != IMPORT_APPLIED:
            raise import_journal.RollbackError(
                "эта загрузка не применена или уже откачена"
            )

        newer = ImportBatch.objects.filter(
            status=IMPORT_APPLIED, batch_id__gt=locked.pk
        ).order_by("batch_id").first()

        if newer is not None:
            raise import_journal.RollbackError(
                f"сначала откатите более позднюю загрузку №{newer.pk}: "
                f"откатывать можно только по порядку, с последней"
            )

        result = import_journal.rollback(locked, dry_run=dry_run)

        if not dry_run:
            locked.status = IMPORT_ROLLED_BACK
            locked.rolled_back_at = timezone.now()
            locked.rolled_back_by = (user.get_username() if user else "")[:150]
            locked.rollback_note = import_journal.deleted_text(
                result["deleted"]
            )
            locked.save()

    return result


def journal_rows():
    """Последние загрузки для страницы журнала."""
    last = last_applied()
    rows = []

    for batch in ImportBatch.objects.exclude(
        status=IMPORT_PREVIEW, created_at__lt=timezone.now() - timedelta(
            days=PREVIEW_DAYS
        )
    )[:JOURNAL_ROWS]:
        rows.append({
            "batch": batch,
            "text": summary_text(batch.summary),
            "can_rollback": last is not None and last.pk == batch.pk,
        })

    return rows
