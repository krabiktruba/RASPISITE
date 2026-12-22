"""Справочник предприятий практики (раунд 77). Ведёт администратор."""

from collections import Counter

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse

from ..models import (
    PRACTICE_ADDRESS_MAX,
    PRACTICE_BOSS_MAX,
    PRACTICE_COMPANY_MAX,
    PRACTICE_POST_MAX,
    PracticeAssignment,
    PracticeCompany,
)
from ..practice import clean_text
from .common import staff_required

FIELDS = (
    ("name", "Название", PRACTICE_COMPANY_MAX),
    ("address", "Адрес", PRACTICE_ADDRESS_MAX),
    ("boss", "Руководитель", PRACTICE_BOSS_MAX),
    ("boss_post", "Должность", PRACTICE_POST_MAX),
)


def company_values(post, prefix=""):
    """Очищенные значения формы и ошибки: ({поле: текст}, [ошибки])."""
    values = {}
    errors = []

    for field, label, limit in FIELDS:
        text = clean_text(post.get(f"{prefix}{field}"))

        if len(text) > limit:
            errors.append(f"{label}: не длиннее {limit} знаков.")

        values[field] = text

    if not values["name"]:
        errors.append("Название предприятия обязательно.")

    return values, errors


def save_company(values, company=None):
    """Создаёт или правит предприятие. Возвращает (предприятие, ошибки)."""
    clash = PracticeCompany.objects.filter(name__iexact=values["name"])

    if company is not None:
        clash = clash.exclude(pk=company.pk)

    if clash.exists():
        return None, ["Такое предприятие уже есть в справочнике."]

    if company is None:
        company = PracticeCompany(**values)
    else:
        for field, value in values.items():
            setattr(company, field, value)

    try:
        with transaction.atomic():
            company.save()
    except IntegrityError:
        return None, ["Такое предприятие уже есть в справочнике."]

    return company, []


def usage():
    """{название в нижнем регистре: у скольких студентов записано}."""
    return Counter(
        name.casefold() for name in PracticeAssignment.objects.exclude(
            company=""
        ).values_list("company", flat=True)
    )


@staff_required
def practice_companies(request):
    """Список предприятий: добавить, поправить, удалить."""
    url = reverse("practice_companies")

    if request.method == "POST":
        action = request.POST.get("action")
        target = None
        raw = request.POST.get("company", "")

        if raw.isdigit():
            target = PracticeCompany.objects.filter(pk=int(raw)).first()

        if action == "delete" and target is not None:
            target.delete()
            messages.success(request, f"Удалено из справочника: {target.name}.")

            return redirect(url)

        if action in ("add", "save"):
            if action == "save" and target is None:
                messages.error(request, "Предприятие не найдено.")

                return redirect(url)

            values, errors = company_values(request.POST)

            if not errors:
                _company, errors = save_company(
                    values, target if action == "save" else None
                )

            if errors:
                for text in errors:
                    messages.error(request, text)
            else:
                messages.success(
                    request,
                    "Предприятие добавлено." if action == "add"
                    else "Сохранено. Уже внесённые практики не менялись.",
                )

        return redirect(url)

    used = usage()
    rows = [
        {"company": company, "used": used.get(company.name.casefold(), 0)}
        for company in PracticeCompany.objects.all()
    ]

    return render(request, "practice_companies.html", {
        "rows": rows,
        "limits": {field: limit for field, _label, limit in FIELDS},
    })
