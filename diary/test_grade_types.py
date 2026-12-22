"""Типы оценок и «Конструктор → Оценки» (раунд 65)."""

import re
from datetime import date

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from schedule.models import ActionLog, Course, Group, GroupTag, Shift, Teacher
from schedule.tests import PASSWORD, BaseTestCase

from .grade_types import (
    INITIAL_TYPES,
    REGULAR,
    clean_type_form,
    default_type,
    delete_blocker,
    ensure_initial_types,
    formula_preview,
    hide_blocker,
    mark_marker,
    options_for,
    tone_style,
    type_hint,
)
from .models import (
    MARK_ABSENT,
    MARK_SCORE,
    TYPE_COMPUTED,
    TYPE_CREDIT,
    TYPE_SCORE,
    GradeType,
    Mark,
)
from .tests import AFTER, LESSON, WEEK, GroupBase, make_pair, today_is

HEX = re.compile(r"^#[0-9a-f]{6}$")


def code(value):
    return GradeType.objects.get(code=value)


class InitialTypesTests(TestCase):
    def test_all_starting_types_exist_with_the_agreed_names(self):
        self.assertEqual(
            list(
                GradeType.objects.exclude(code="")
                .order_by("position").values_list("code", flat=True)
            ),
            [item["code"] for item in INITIAL_TYPES],
        )
        self.assertEqual(
            {item["code"] for item in INITIAL_TYPES},
            {"regular", "test", "lab", "selfwork", "coursework",
             "exam", "credit", "final"},
        )

    def test_weights_of_score_types_make_a_hundred(self):
        total = sum(
            item["weight"] for item in INITIAL_TYPES
            if item["behavior"] == TYPE_SCORE
        )

        self.assertEqual(total, 100)
        self.assertEqual(
            sum(code(item["code"]).weight for item in INITIAL_TYPES
                if item["behavior"] == TYPE_SCORE),
            100,
        )

    def test_credit_and_final_do_not_carry_a_weight(self):
        self.assertEqual(code("credit").behavior, TYPE_CREDIT)
        self.assertEqual(code("final").behavior, TYPE_COMPUTED)
        self.assertEqual(code("credit").weight, 0)
        self.assertEqual(code("final").weight, 0)

    def test_colors_are_valid_hex(self):
        for item in INITIAL_TYPES:
            self.assertRegex(item["color"], HEX)

    def test_ensure_is_idempotent_and_restores_missing(self):
        self.assertEqual(ensure_initial_types(), 0)

        code("exam").delete()

        self.assertEqual(ensure_initial_types(), 1)
        self.assertEqual(code("exam").weight, 50)
        self.assertEqual(GradeType.objects.count(), len(INITIAL_TYPES))

    def test_ensure_does_not_crash_on_a_taken_name(self):
        code("exam").delete()
        GradeType.objects.create(name="Экзамен")

        ensure_initial_types()

        self.assertEqual(code("exam").name, "Экзамен (стартовый)")

    def test_default_type_is_regular_and_heals(self):
        self.assertEqual(default_type().code, REGULAR)

        GradeType.objects.filter(code=REGULAR).delete()

        self.assertEqual(default_type().code, REGULAR)

    def test_renamed_starting_type_is_still_found_by_code(self):
        GradeType.objects.filter(code="exam").update(name="Экзамен ЕГЭ")

        self.assertEqual(ensure_initial_types(), 0)
        self.assertEqual(code("exam").name, "Экзамен ЕГЭ")


class TypeFormTests(TestCase):
    def good(self, **extra):
        data = {"name": "Диктант", "description": "", "color": "#ff0000",
                "weight": "5"}
        data.update(extra)

        return clean_type_form(data)

    def test_good_values(self):
        values, errors = self.good()

        self.assertEqual(errors, {})
        self.assertEqual(values["name"], "Диктант")
        self.assertEqual(values["weight"], 5)
        self.assertRegex(values["color"], HEX)

    def test_color_is_brought_to_the_site_palette(self):
        values, _ = self.good(color="#FF0000")

        self.assertNotEqual(values["color"], "#ff0000")
        self.assertRegex(values["color"], HEX)

    def test_bad_color(self):
        _, errors = self.good(color="red")

        self.assertIn("color", errors)

    def test_name_is_required_trimmed_and_limited(self):
        self.assertIn("name", self.good(name="   ")[1])
        self.assertEqual(self.good(name="  Два   слова ")[0]["name"],
                         "Два слова")
        self.assertIn("name", self.good(name="я" * 61)[1])
        self.assertNotIn("name", self.good(name="я" * 60)[1])

    def test_name_must_be_unique_in_any_case(self):
        self.assertIn("name", self.good(name="контрольная")[1])
        self.assertIn("name", self.good(name="КОНТРОЛЬНАЯ")[1])

    def test_own_name_is_not_a_duplicate_when_editing(self):
        own = code("test")

        _, errors = clean_type_form(
            {"name": "Контрольная", "color": "#ff0000", "weight": "10"}, own
        )

        self.assertEqual(errors, {})

    def test_weight_rules(self):
        self.assertEqual(self.good(weight="")[0]["weight"], 0)
        self.assertEqual(self.good(weight=" 50 % ")[0]["weight"], 50)
        self.assertEqual(self.good(weight="100")[0]["weight"], 100)

        for junk in ("101", "-5", "abc", "1.5", "1,5", "٣"):
            self.assertIn("weight", self.good(weight=junk)[1], junk)

    def test_description_is_limited(self):
        self.assertIn("description", self.good(description="я" * 201)[1])
        self.assertEqual(
            self.good(description=" а   б ")[0]["description"], "а б"
        )


class BlockerTests(GroupBase):
    def test_starting_types_cannot_be_deleted(self):
        self.assertIn("Стартовый", delete_blocker(code("exam")))

    def test_custom_type_with_marks_cannot_be_deleted(self):
        custom = GradeType.objects.create(name="Диктант")
        self.mark(student=self.anna, grade_type=custom)

        self.assertIn("1", delete_blocker(custom))

    def test_free_custom_type_can_be_deleted(self):
        self.assertEqual(
            delete_blocker(GradeType.objects.create(name="Диктант")), ""
        )

    def test_only_regular_cannot_be_hidden(self):
        self.assertTrue(hide_blocker(code(REGULAR)))
        self.assertEqual(hide_blocker(code("exam")), "")


class FormulaPreviewTests(SimpleTestCase):
    def item(self, name, weight, behavior=TYPE_SCORE, hidden=False):
        return GradeType(
            name=name, weight=weight, behavior=behavior, is_hidden=hidden,
            color="#3b9be0",
        )

    def test_sum_and_text(self):
        preview = formula_preview(
            [self.item("Обычная", 50), self.item("Экзамен", 50)]
        )

        self.assertEqual(preview["total"], 100)
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["text"], "Обычная 50% + Экзамен 50%")

    def test_wrong_sum_is_reported(self):
        preview = formula_preview(
            [self.item("Обычная", 20), self.item("Экзамен", 50)]
        )

        self.assertEqual(preview["total"], 70)
        self.assertFalse(preview["ok"])

    def test_zero_credit_and_computed_are_left_out(self):
        preview = formula_preview([
            self.item("Курсовой", 0),
            self.item("Зачёт", 30, TYPE_CREDIT),
            self.item("Итоговая", 30, TYPE_COMPUTED),
            self.item("Экзамен", 100),
        ])

        self.assertEqual([part["name"] for part in preview["parts"]],
                         ["Экзамен"])

    def test_hidden_type_with_weight_still_counts_and_is_marked(self):
        preview = formula_preview([self.item("Старая", 40, hidden=True)])

        self.assertEqual(preview["total"], 40)
        self.assertTrue(preview["parts"][0]["hidden"])

    def test_empty(self):
        preview = formula_preview([])

        self.assertEqual(preview["total"], 0)
        self.assertFalse(preview["ok"])


class StyleHelpersTests(SimpleTestCase):
    def test_tone_style_has_three_tones(self):
        text = tone_style(GradeType(color="#3b9be0"))

        for name in ("--type-base", "--type-soft", "--type-ink"):
            self.assertIn(name, text)

        self.assertEqual(len(re.findall(r"#[0-9a-f]{6}", text)), 3)

    def test_broken_color_does_not_break_the_page(self):
        text = tone_style(GradeType(color="javascript:alert(1)"))

        self.assertNotIn("javascript", text)
        self.assertEqual(len(re.findall(r"#[0-9a-f]{6}", text)), 3)
        self.assertEqual(tone_style(None).count("#"), 3)

    def test_hint(self):
        item = GradeType(name="Экзамен", description="Один за семестр",
                         weight=50)

        self.assertEqual(type_hint(item),
                         "Экзамен\nОдин за семестр\nВес: 50%")
        self.assertEqual(type_hint(GradeType(name="Курсовой", weight=0)),
                         "Курсовой")
        self.assertEqual(type_hint(None), "")

    def test_options_hide_hidden_credit_and_computed(self):
        types = [
            GradeType(type_id=1, name="А", behavior=TYPE_SCORE),
            GradeType(type_id=2, name="Б", behavior=TYPE_SCORE,
                      is_hidden=True),
            GradeType(type_id=3, name="В", behavior=TYPE_CREDIT),
            GradeType(type_id=4, name="Г", behavior=TYPE_COMPUTED),
        ]

        self.assertEqual([item.name for item in options_for(types)], ["А"])
        self.assertEqual(
            [item.name for item in options_for(types, keep=types[1])],
            ["А", "Б"],
        )


class ConstructorPageTests(GroupBase):
    URL = "constructor_grades"

    def open(self, user=None):
        if user is not None:
            self.client.force_login(user)

        return self.client.get(reverse(self.URL))

    def act(self, action, **data):
        self.client.force_login(self.admin)

        return self.client.post(
            reverse(self.URL), {"action": action, **data}
        )

    def test_only_admin(self):
        self.client.logout()

        self.assertEqual(self.client.get(reverse(self.URL)).status_code, 302)

        for user in (self.teacher_user, self.anna):
            self.assertEqual(self.open(user).status_code, 403, user)

        self.assertEqual(self.open(self.admin).status_code, 200)

    def test_post_is_admin_only_too(self):
        self.client.force_login(self.teacher_user)

        response = self.client.post(
            reverse(self.URL),
            {"action": "add", "name": "Диктант", "weight": "5",
             "color": "#ff0000"},
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(GradeType.objects.filter(name="Диктант").exists())

    def test_home_redirects_to_grades(self):
        self.client.force_login(self.admin)

        self.assertRedirects(
            self.client.get(reverse("constructor_home")),
            reverse(self.URL), fetch_redirect_response=False,
        )

    def test_page_lists_types_and_formula(self):
        response = self.open(self.admin)

        for item in INITIAL_TYPES:
            self.assertContains(response, item["name"])

        self.assertContains(response, "Сумма долей: 100%")
        self.assertContains(response, "Всё сходится")
        self.assertTemplateUsed(response, "diary/constructor_grades.html")
        self.assertEqual(response.context["nav_zone"], "admin")

    def test_page_heals_missing_starting_types(self):
        GradeType.objects.all().delete()

        self.assertContains(self.open(self.admin), "Экзамен")
        self.assertEqual(GradeType.objects.count(), len(INITIAL_TYPES))

    def test_menu_link_only_for_admin(self):
        url = reverse(self.URL)

        # Сам конструктор преподавателю закрыт (403), в меню ссылки нет
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("groups")), f'href="{url}"')

        self.client.force_login(self.teacher_user)
        self.assertNotContains(
            self.client.get(reverse("groups")), f'href="{url}"'
        )
        self.assertEqual(self.open(self.teacher_user).status_code, 403)

    def test_add_type(self):
        response = self.act(
            "add", name=" Диктант ", description="Короткий", weight="5",
            color="#ff0000",
        )

        self.assertRedirects(
            response, reverse(self.URL), fetch_redirect_response=False
        )

        item = GradeType.objects.get(name="Диктант")

        self.assertEqual(item.weight, 5)
        self.assertEqual(item.behavior, TYPE_SCORE)
        self.assertEqual(item.code, "")
        self.assertRegex(item.color, HEX)
        self.assertEqual(
            item.position,
            GradeType.objects.exclude(pk=item.pk).order_by("-position")
            .first().position + 1,
        )

    def test_add_ignores_a_forged_behavior_and_code(self):
        self.act("add", name="Хитрый", weight="1", color="#ff0000",
                 behavior="computed", code="exam")

        item = GradeType.objects.get(name="Хитрый")

        self.assertEqual((item.behavior, item.code), (TYPE_SCORE, ""))

    def test_add_with_errors_keeps_the_input_and_saves_nothing(self):
        count = GradeType.objects.count()

        response = self.act(
            "add", name="Контрольная", weight="500", color="#ff0000",
            description="Мой текст",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(GradeType.objects.count(), count)
        self.assertContains(response, "Тип с таким названием уже есть.")
        self.assertContains(response, "Вес не больше 100%.")
        self.assertContains(response, 'value="Мой текст"')
        self.assertContains(response, 'value="500"')

    def test_edit_type(self):
        item = code("test")

        response = self.act(
            "save", type_id=item.pk, name="Контрольная работа", weight="15",
            color="#00ff00", description="Новое",
        )

        self.assertEqual(response.status_code, 302)

        item.refresh_from_db()

        self.assertEqual(item.name, "Контрольная работа")
        self.assertEqual(item.weight, 15)
        self.assertEqual(item.description, "Новое")
        self.assertEqual(item.code, "test")

    def test_edit_error_shows_in_the_row_and_changes_nothing(self):
        item = code("test")

        response = self.act(
            "save", type_id=item.pk, name="", weight="abc", color="#00ff00"
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Введите название типа.")

        item.refresh_from_db()

        self.assertEqual((item.name, item.weight), ("Контрольная", 10))

    def test_weight_of_credit_and_computed_cannot_be_set(self):
        for value in ("credit", "final"):
            item = code(value)

            self.act("save", type_id=item.pk, name=item.name, weight="40",
                     color="#00ff00")
            item.refresh_from_db()

            self.assertEqual(item.weight, 0, value)

    def test_hide_and_show(self):
        item = code("test")

        self.act("toggle", type_id=item.pk)
        item.refresh_from_db()
        self.assertTrue(item.is_hidden)

        self.act("toggle", type_id=item.pk)
        item.refresh_from_db()
        self.assertFalse(item.is_hidden)

    def test_regular_cannot_be_hidden(self):
        response = self.act("toggle", type_id=code(REGULAR).pk)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(code(REGULAR).is_hidden)

    def test_delete_free_custom_type(self):
        item = GradeType.objects.create(name="Диктант")

        self.act("delete", type_id=item.pk)

        self.assertFalse(GradeType.objects.filter(pk=item.pk).exists())

    def test_delete_refused_for_starting_and_used_types(self):
        used = GradeType.objects.create(name="Диктант")
        self.mark(student=self.anna, grade_type=used)

        self.act("delete", type_id=code("exam").pk)
        self.act("delete", type_id=used.pk)

        self.assertTrue(GradeType.objects.filter(code="exam").exists())
        self.assertTrue(GradeType.objects.filter(pk=used.pk).exists())
        self.assertEqual(Mark.objects.get().grade_type_id, used.pk)

    def test_bad_requests_are_404(self):
        self.assertEqual(self.act("save", type_id="x").status_code, 404)
        self.assertEqual(self.act("save", type_id="999999").status_code, 404)
        self.assertEqual(self.act("save").status_code, 404)
        self.assertEqual(
            self.act("explode", type_id=code("test").pk).status_code, 404
        )

    def test_changes_are_written_to_the_action_log(self):
        self.act("add", name="Диктант", weight="5", color="#ff0000")

        row = ActionLog.objects.filter(area="diary").latest("pk")

        self.assertIn("Диктант", row.summary + str(row.changes))

    def test_hidden_type_is_shown_as_hidden_in_the_formula(self):
        GradeType.objects.filter(code="test").update(is_hidden=True)

        self.assertContains(self.open(self.admin), "(скрыт)")


class GroupTableTypeTests(GroupBase):
    """Тип столбца в таблице группы: выбор, сохранение, метка."""

    def column(self):
        return f"{self.pair.pk}_{LESSON.isoformat()}_1"

    def post(self, values, user=None, **types):
        self.client.force_login(user or self.teacher_user)
        data = {self.field(student): text for student, text in values.items()}
        data.update({f"{key}_{self.column()}": value
                     for key, value in types.items()})

        with today_is(AFTER):
            return self.client.post(self.url_group(query=WEEK), data)

    def by_student(self):
        return {mark.student_id: mark for mark in Mark.objects.all()}

    def test_page_offers_types_and_marks_the_current_one(self):
        response = self.open_group(self.teacher_user, today=AFTER)
        column = response.context["days"][0]["lessons"][0]

        self.assertEqual(column["type"].code, REGULAR)
        self.assertNotIn(
            "Зачёт", [item.name for item in column["type_options"]]
        )
        self.assertNotIn(
            "Итоговая за семестр",
            [item.name for item in column["type_options"]],
        )
        self.assertContains(response, f'name="t_{self.column()}"')
        self.assertContains(
            response,
            f'<input type="hidden" name="ot_{self.column()}" '
            f'value="{code(REGULAR).pk}">', html=True,
        )

    def test_column_type_is_the_most_common_one(self):
        test = code("test")

        self.mark(student=self.anna, grade_type=test)
        self.mark(student=self.boris, grade_type=test)
        self.mark(student=self.vera, grade_type=code("exam"))

        response = self.open_group(self.teacher_user, today=AFTER)

        self.assertEqual(
            response.context["days"][0]["lessons"][0]["type"], test
        )

    def test_not_editable_column_shows_only_a_bar(self):
        # «Сегодня» раньше занятия: оценки ставить ещё нельзя
        response = self.open_group(
            self.teacher_user, today=date(2026, 10, 12)
        )

        self.assertNotContains(response, 'name="t_')
        self.assertContains(response, "diary-type-bar")

    def test_marks_without_choice_get_the_column_type(self):
        self.post({self.anna: "85", self.boris: "н"})

        marks = self.by_student()

        self.assertEqual(marks[self.anna.pk].grade_type, code(REGULAR))
        self.assertIsNone(marks[self.boris.pk].grade_type)

    def test_chosen_type_goes_to_new_marks(self):
        test = code("test")

        self.post({self.anna: "85", self.boris: "70", self.vera: "Н"},
                  t=test.pk, ot=code(REGULAR).pk)

        marks = self.by_student()

        self.assertEqual(marks[self.anna.pk].grade_type, test)
        self.assertEqual(marks[self.boris.pk].grade_type, test)
        self.assertIsNone(marks[self.vera.pk].grade_type)

    def test_changing_only_the_type_retypes_the_existing_marks(self):
        self.mark(student=self.anna, grade_type=code(REGULAR))
        self.mark(student=self.boris, grade_type=code(REGULAR))
        self.mark(student=self.vera, kind=MARK_ABSENT, score=None)

        response = self.post({}, t=code("exam").pk, ot=code(REGULAR).pk)

        self.assertEqual(response.status_code, 302)

        marks = self.by_student()

        self.assertEqual(marks[self.anna.pk].grade_type, code("exam"))
        self.assertEqual(marks[self.boris.pk].grade_type, code("exam"))
        self.assertIsNone(marks[self.vera.pk].grade_type)
        self.assertEqual(marks[self.anna.pk].score, 85)

    def test_retype_is_counted_in_the_message(self):
        self.mark(student=self.anna, grade_type=code(REGULAR))

        response = self.post({}, t=code("exam").pk, ot=code(REGULAR).pk)
        response = self.client.get(response.url)

        self.assertContains(response, "Сохранено записей: 1.")

    def test_untouched_selector_does_not_override_a_newer_type(self):
        """Форму открыли до того, как кто-то поставил «Контрольную»."""
        self.mark(student=self.anna, grade_type=code("test"))

        self.post({self.boris: "70"}, t=code(REGULAR).pk, ot=code(REGULAR).pk)

        marks = self.by_student()

        self.assertEqual(marks[self.anna.pk].grade_type, code("test"))
        self.assertEqual(marks[self.boris.pk].grade_type, code("test"))

    def test_editing_a_value_keeps_the_own_type_of_the_mark(self):
        self.mark(student=self.anna, grade_type=code("test"))
        self.mark(student=self.boris, grade_type=code("test"))
        self.mark(student=self.vera, grade_type=code(REGULAR))

        self.post({self.vera: "90"})

        self.assertEqual(self.by_student()[self.vera.pk].grade_type,
                         code(REGULAR))

    def test_absent_clears_the_type_and_back_to_score_sets_it(self):
        self.mark(student=self.anna, grade_type=code("test"))

        self.post({self.anna: "Н"})
        self.assertIsNone(self.by_student()[self.anna.pk].grade_type)

        self.post({self.anna: "75"}, t=code("test").pk, ot=code("test").pk)
        self.assertEqual(self.by_student()[self.anna.pk].grade_type,
                         code(REGULAR))

    def test_hidden_type_is_refused(self):
        item = code("test")
        item.is_hidden = True
        item.save()

        response = self.post({self.anna: "85"}, t=item.pk, ot=code(REGULAR).pk)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Mark.objects.exists())
        self.assertContains(response, "выбран неверно")

    def test_credit_computed_and_junk_types_are_refused(self):
        for value in (code("credit").pk, code("final").pk, "x", "999999",
                      "-1"):
            response = self.post({self.anna: "85"}, t=value,
                                 ot=code(REGULAR).pk)

            self.assertEqual(response.status_code, 200, value)

        self.assertFalse(Mark.objects.exists())

    def test_hidden_current_type_stays_in_the_list_and_keeps_working(self):
        item = code("test")
        self.mark(student=self.anna, grade_type=item)
        item.is_hidden = True
        item.save()

        response = self.open_group(self.teacher_user, today=AFTER)
        column = response.context["days"][0]["lessons"][0]

        self.assertIn(item, column["type_options"])

        self.post({self.boris: "70"}, t=item.pk, ot=item.pk)

        self.assertEqual(self.by_student()[self.boris.pk].grade_type, item)

    def test_cell_errors_save_nothing_including_the_type(self):
        self.mark(student=self.anna, grade_type=code(REGULAR))

        response = self.post({self.boris: "abc"}, t=code("exam").pk,
                             ot=code(REGULAR).pk)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.by_student()[self.anna.pk].grade_type,
                         code(REGULAR))

    def test_type_change_is_logged_per_mark(self):
        self.mark(student=self.anna, grade_type=code(REGULAR))

        self.post({}, t=code("exam").pk, ot=code(REGULAR).pk)

        row = ActionLog.objects.filter(area="diary").latest("pk")

        self.assertEqual(row.changes[0]["f"], "Тип")
        self.assertEqual(row.changes[0]["o"], "Обычная")
        self.assertEqual(row.changes[0]["n"], "Экзамен")

    def test_admin_may_set_types_in_any_column(self):
        self.post({self.anna: "85"}, user=self.admin, t=code("exam").pk,
                  ot=code(REGULAR).pk)

        self.assertEqual(self.by_student()[self.anna.pk].grade_type,
                         code("exam"))


class MarkMarkerTests(GroupBase):
    def test_regular_absent_and_untyped_have_no_marker(self):
        regular = self.mark(student=self.anna, grade_type=code(REGULAR))
        absent = self.mark(student=self.boris, kind=MARK_ABSENT, score=None)
        untyped = self.mark(student=self.vera)

        for mark in (regular, absent, untyped, None):
            self.assertEqual(mark_marker(mark), ("", ""))

    def test_other_types_have_a_marker_and_hint(self):
        mark = self.mark(student=self.anna, grade_type=code("exam"))
        mark = Mark.objects.select_related("grade_type").get(pk=mark.pk)

        style, hint = mark_marker(mark)

        self.assertIn("--type-base", style)
        self.assertTrue(hint.startswith("Экзамен"))
        self.assertIn("Вес: 50%", hint)

    def test_journal_shows_a_dot_only_for_other_types(self):
        self.mark(student=self.anna, grade_type=code("exam"))
        self.mark(student=self.boris, grade_type=code(REGULAR))
        self.client.force_login(self.admin)

        with today_is(AFTER):
            response = self.client.get(
                reverse("diary_journal"),
                {"f": "1", "week": "1", "date": "2026-10-19",
                 "group": self.group.pk},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content.decode().count("mark-type-dot"), 1)

    def test_student_sees_the_type_and_its_weight(self):
        self.mark(student=self.anna, grade_type=code("exam"))
        self.client.force_login(self.anna)

        with today_is(AFTER):
            response = self.client.get(reverse("diary_home") + WEEK)

        self.assertContains(response, "mark-type-dot")
        self.assertContains(response, "Вес: 50%")

    def test_student_plain_mark_keeps_the_old_title(self):
        self.mark(student=self.anna, grade_type=code(REGULAR))
        self.client.force_login(self.anna)

        with today_is(AFTER):
            response = self.client.get(reverse("diary_home") + WEEK)

        self.assertNotContains(response, "mark-type-dot")
        self.assertContains(response, 'title="Оценка"')


class CsvTypeTests(BaseTestCase):
    """CSV типа не несёт: новая оценка «обычная», у стоящей тип остаётся."""

    DAY = date(2026, 10, 19)

    def setUp(self):
        self.client.force_login(self.admin)

    def upload(self, mark):
        content = (
            "Студент (логин);ФИО;Дата;Номер пары;Предмет;Преподаватель;"
            "Оценка;Поставил\r\n"
            f"student;;19.10.2026;1;Математика;Иванов И. И.;{mark};\r\n"
        )

        return self.client.post(reverse("workshop"), {
            "action": "import_csv", "kind": "diary", "mode": "overlay",
            "file": SimpleUploadedFile(
                "marks.csv", content.encode("utf-8-sig"),
                content_type="text/csv",
            ),
        })

    def test_new_score_is_regular_and_absent_has_no_type(self):
        self.upload("85")
        self.assertEqual(Mark.objects.get().grade_type, code(REGULAR))

        Mark.objects.all().delete()
        self.upload("Н")
        self.assertIsNone(Mark.objects.get().grade_type)

    def test_existing_type_survives_a_changed_value(self):
        Mark.objects.create(
            student=self.user, pair=self.pair, lesson_date=self.DAY,
            pair_number=1, kind=MARK_SCORE, score=70,
            grade_type=code("exam"),
        )

        self.upload("85")

        mark = Mark.objects.get()

        self.assertEqual(mark.score, 85)
        self.assertEqual(mark.grade_type, code("exam"))

    def test_marks_get_a_type_after_leaving_absent(self):
        Mark.objects.create(
            student=self.user, pair=self.pair, lesson_date=self.DAY,
            pair_number=1, kind=MARK_ABSENT, score=None,
        )

        self.upload("85")

        self.assertEqual(Mark.objects.get().grade_type, code(REGULAR))


class ModelRulesTests(TestCase):
    def test_code_is_unique_only_when_filled(self):
        GradeType.objects.create(name="Один")
        GradeType.objects.create(name="Два")

        with self.assertRaises(IntegrityError), transaction.atomic():
            GradeType.objects.create(name="Три", code="exam")

    def test_name_is_unique(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            GradeType.objects.create(name="Экзамен")

    def test_weight_is_limited_in_the_database(self):
        for bad in (-1, 101):
            with self.assertRaises(IntegrityError), transaction.atomic():
                GradeType.objects.create(name=f"Тип {bad}", weight=bad)

    def test_type_in_use_is_protected(self):
        item = GradeType.objects.create(name="Диктант")
        course = Course.objects.create(course_id=1)
        shift = Shift.objects.create(shift_id=1)
        faculty = GroupTag.objects.create(code="ТТ", tag_name="Тестовый")
        group = Group.objects.create(
            group_tag=faculty,
            group_name="А-01", group_course=course, shift=shift
        )
        teacher = Teacher.objects.create(teacher_name="Иванов И. И.")
        pair = make_pair(group, teacher, "Математика")
        student = get_user_model().objects.create_user(
            "student", password=PASSWORD
        )
        Mark.objects.create(
            student=student, pair=pair, lesson_date=LESSON, pair_number=1,
            kind=MARK_SCORE, score=80, grade_type=item,
        )

        with self.assertRaises(ProtectedError):
            item.delete()
