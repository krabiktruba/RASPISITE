"""Фильтры шаблонов: пятибалльная оценка по баллам 0–100 (раунд 78).

    {% load scale %}
    {{ report.score|five_point }}   -> 5
    {{ report.score|five_word }}    -> отлично
"""

from django import template

from .. import score_scale

register = template.Library()


@register.filter
def five_point(score):
    mark = score_scale.five_point(score)

    return "" if mark is None else mark


@register.filter
def five_word(score):
    return score_scale.five_word(score)
