"""Теги шаблонов для ссылок по режиму «Расписание | Дневник» (см. links.py).

    {% load modelinks %}
    <a href="{% group_href group.pk %}">{{ group.group_name }}</a>
    <a href="{% teacher_href teacher.pk date_iso %}">…</a>
"""

from django import template

from .. import links

register = template.Library()


@register.simple_tag(takes_context=True)
def group_href(context, group_id, date_iso=""):
    """Адрес группы в текущем режиме: расписание или дневник."""
    return links.group_url(context["request"], group_id, date_iso or "")


@register.simple_tag(takes_context=True)
def teacher_href(context, teacher_id, date_iso=""):
    """Адрес преподавателя в текущем режиме."""
    return links.teacher_url(context["request"], teacher_id, date_iso or "")


@register.simple_tag
def student_href(user_id):
    return links.student_url(user_id)


@register.simple_tag(takes_context=True)
def link_mode(context):
    """Текущий режим ссылок: «schedule» или «diary»."""
    return links.page_mode(context["request"])
