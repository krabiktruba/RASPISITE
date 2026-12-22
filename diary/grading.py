"""Расчёт оценок по типам и весам (раунд 66).

Правило (твой ответ C12.3 про 25% и 50%): вес принадлежит ТИПУ оценки. Оценки
одного типа усредняются, среднее типа умножается на долю типа:

    значение = Σ(вес типа × среднее по типу) / Σ(веса тех типов, по которым
                                                   есть оценки)

Если по какому-то типу оценок ещё нет (экзамен не сдавали), доли остальных
пересчитываются до 100% — иначе до экзамена у всех «итоговая» была бы
заведомо мала. Насколько расчёт полон, видно по `covered` (сумма долей типов с
оценками) и по `missing` (названия типов с весом, по которым оценок нет).

Оценки типов с весом 0 (курсовой) в среднее не входят. Оценка без типа
(старые записи) считается «обычной». «Н», «Б», «З», «НЗ» в баллах не
участвуют.

Округление: значение показывается с одной цифрой после запятой, итоговая
оценка — целая; везде «от .5 вверх» (3,5 → 4, 78,25 → 78,3), а не
«банковское» округление Python. Правило одно, оно здесь: ROUND_MODE.

Корзина (buckets) — словарь {id типа: [сумма баллов, число оценок]}; её удобно
складывать по студентам, группам и предметам.
"""

from decimal import ROUND_HALF_UP, Decimal

from .grade_types import EXAM, REGULAR, RETAKE, default_type
from .models import CREDIT_KINDS, MARK_FAIL, MARK_PASS, TYPE_SCORE, GradeType

ROUND_MODE = ROUND_HALF_UP


def round_half_up(value, digits=0):
    """Округление «от .5 вверх»: число с digits знаками (int при digits=0)."""
    if value is None:
        return None

    exponent = Decimal(1).scaleb(-digits)
    rounded = Decimal(str(value)).quantize(exponent, rounding=ROUND_MODE)

    return int(rounded) if digits == 0 else float(rounded)


def final_grade(value):
    """Итоговая оценка: целое число баллов или None, если считать нечего."""
    return round_half_up(value, 0)


class Scale:
    """Веса типов на момент расчёта (один запрос к таблице типов).

    Создаётся один раз на страницу и передаётся во все расчёты: так цифры на
    странице согласованы и запросов не прибавляется.
    """

    def __init__(self, types=None):
        types = list(GradeType.objects.all()) if types is None else list(types)
        regular = next((t for t in types if t.code == REGULAR), None)

        if regular is None:
            regular = default_type()
            types.append(regular)

        self.regular = regular.pk
        self.names = {t.pk: t.name for t in types}
        self.exam_id = next((t.pk for t in types if t.code == EXAM), None)
        self.retake_id = next((t.pk for t in types if t.code == RETAKE), None)
        # В среднее входят только типы с баллами и ненулевым весом;
        # пересдача отдельной доли не имеет: она заменяет экзамен
        self.weights = {
            t.pk: t.weight for t in types
            if t.behavior == TYPE_SCORE and t.weight > 0
            and t.code != RETAKE
        }

    def key(self, type_id):
        """Тип оценки для корзины: без типа — «обычная»."""
        return self.regular if type_id is None else type_id

    def add(self, buckets, type_id, score):
        bucket = buckets.setdefault(self.key(type_id), [0, 0])
        bucket[0] += score
        bucket[1] += 1

    def type_average(self, buckets, type_id):
        """Среднее по типу или None. У экзамена — лучшее из экзамена и
        пересдачи (твой ответ C6.5: «берётся наилучшая»)."""
        total, count = buckets.get(type_id, (0, 0))
        result = total / count if count else None

        if type_id == self.exam_id and self.retake_id is not None:
            second_total, second_count = buckets.get(self.retake_id, (0, 0))

            if second_count:
                second = second_total / second_count
                result = second if result is None else max(result, second)

        return result

    def value(self, buckets):
        """(значение, covered): взвешенное среднее и сумма долей типов с оценками.

        (None, 0), если ни по одному типу с весом оценок нет.
        """
        weighted = covered = 0

        for type_id, weight in self.weights.items():
            average = self.type_average(buckets, type_id)

            if average is not None:
                weighted += weight * average
                covered += weight

        if not covered:
            return None, 0

        return weighted / covered, covered

    def average(self, buckets):
        """Только значение (см. value)."""
        return self.value(buckets)[0]

    def missing(self, buckets):
        """Названия типов с весом, по которым оценок ещё нет (по весу)."""
        return [
            self.names[type_id]
            for type_id, _weight in sorted(
                self.weights.items(), key=lambda item: (-item[1], item[0])
            )
            if self.type_average(buckets, type_id) is None
        ]


def merge(target, source):
    """Добавляет корзину source в target (на месте), возвращает target."""
    for type_id, (total, count) in source.items():
        bucket = target.setdefault(type_id, [0, 0])
        bucket[0] += total
        bucket[1] += count

    return target


def count_of(buckets):
    """Сколько всего оценок в корзине."""
    return sum(count for _total, count in buckets.values())


def sum_of(buckets):
    """Сумма всех баллов в корзине."""
    return sum(total for total, _count in buckets.values())


def credit_state(marks):
    """Итог зачётного предмета по записям (вид, дата, номер пары).

    Берётся последняя отметка «З» или «НЗ» по дате и номеру пары: пересдача
    после незачёта даёт «зачтено». Возвращает MARK_PASS, MARK_FAIL или None,
    если зачёта ещё не было.
    """
    last = None

    for kind, day, number in marks:
        if kind in CREDIT_KINDS and (
            last is None or (day, number) >= (last[1], last[2])
        ):
            last = (kind, day, number)

    return last[0] if last else None


CREDIT_WORDS = {MARK_PASS: "зачтено", MARK_FAIL: "не зачтено"}
