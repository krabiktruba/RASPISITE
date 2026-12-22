"""Плавающий поиск в остальных полях и правило замены (раунд 64)."""

from pathlib import Path

from django.urls import reverse

from .models import ScheduleChange, Teacher, TeacherTag
from .picker import parse_params
from .tests import MONDAY, ChangeTestCase, fake_today, make_teacher

STATIC = Path(__file__).parent / "static"


class ReplaceRuleParamsTests(ChangeTestCase):
    def test_replace_for_is_only_a_number_and_only_for_teachers(self):
        self.assertEqual(
            parse_params("teachers", {"replace_for": "5"}), {"replace_for": 5}
        )
        self.assertEqual(parse_params("teachers", {"replace_for": "5 or 1"}), {})
        self.assertEqual(parse_params("teachers", {"replace_for": ""}), {})
        self.assertEqual(parse_params("groups", {"replace_for": "5"}), {})
        self.assertEqual(parse_params("students", {"replace_for": "5"}), {})
        self.assertEqual(
            parse_params("students", {"group": "3", "replace_for": "5"}),
            {"group": 3},
        )


class ReplaceRuleSearchTests(ChangeTestCase):
    def setUp(self):
        super().setUp()
        self.high = TeacherTag.objects.create(
            tag_name="Высшая", tag_color="#00aa55"
        )
        self.other = TeacherTag.objects.create(
            tag_name="Практик", tag_color="#aa5500"
        )
        self.teacher3 = make_teacher("Сидоров С. С.", "teachersidorov@gmail.com")
        self.teacher4 = make_teacher("Кузнецов К. К.", "teacherkuznetsov@gmail.com")

    def tag(self, teacher, tag):
        Teacher.objects.filter(pk=teacher.pk).update(teacher_tag=tag)

    def found(self, **extra):
        response = self.client.get(
            reverse("pick"), {"source": "teachers", "q": "", **extra}
        )

        self.assertEqual(response.status_code, 200)

        return {item["text"]: item["hint"] for item in response.json()["items"]}

    def test_without_the_rule_everybody_is_listed(self):
        names = set(self.found())

        self.assertEqual(
            names,
            {self.teacher.teacher_name, self.teacher2.teacher_name,
             self.teacher3.teacher_name, self.teacher4.teacher_name},
        )

    def test_same_tag_only_and_not_the_original(self):
        self.tag(self.teacher, self.high)
        self.tag(self.teacher2, self.high)
        self.tag(self.teacher3, self.other)

        found = self.found(replace_for=self.teacher.pk)

        self.assertEqual(set(found), {self.teacher2.teacher_name})
        self.assertEqual(found[self.teacher2.teacher_name], "Высшая")

    def test_untagged_original_can_be_replaced_by_anybody(self):
        self.tag(self.teacher2, self.high)

        found = self.found(replace_for=self.teacher.pk)

        self.assertNotIn(self.teacher.teacher_name, found)
        self.assertEqual(
            set(found),
            {self.teacher2.teacher_name, self.teacher3.teacher_name,
             self.teacher4.teacher_name},
        )
        self.assertEqual(found[self.teacher2.teacher_name], "Высшая")
        self.assertEqual(found[self.teacher3.teacher_name], "")

    def test_tagged_original_is_not_replaced_by_untagged(self):
        self.tag(self.teacher, self.high)

        self.assertEqual(self.found(replace_for=self.teacher.pk), {})

    def test_text_query_works_inside_the_rule(self):
        self.tag(self.teacher, self.high)
        self.tag(self.teacher2, self.high)
        self.tag(self.teacher4, self.high)

        response = self.client.get(
            reverse("pick"),
            {"source": "teachers", "q": "петр",
             "replace_for": self.teacher.pk},
        )

        self.assertEqual(
            [item["text"] for item in response.json()["items"]],
            [self.teacher2.teacher_name],
        )

    def test_junk_in_the_rule_means_no_rule_not_an_error(self):
        response = self.client.get(
            reverse("pick"),
            {"source": "teachers", "q": "", "replace_for": "1; drop"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["items"]), 4)

    def test_unknown_teacher_in_the_rule_gives_all_others(self):
        self.assertEqual(len(self.found(replace_for=99999)), 4)

    def test_search_agrees_with_the_server_check(self):
        """Что предложил поиск — то и пройдёт проверку при сохранении."""
        self.tag(self.teacher, self.high)
        self.tag(self.teacher2, self.high)
        self.tag(self.teacher3, self.other)

        offered = set(self.found(replace_for=self.teacher.pk))

        self.assertEqual(offered, {self.teacher2.teacher_name})

        self.post("replace", new_teacher=self.teacher3.pk,
                  new_pair_name="Математика")
        self.assertFalse(ScheduleChange.objects.exists())


class PlacesMarkupTests(ChangeTestCase):
    def test_replace_form_carries_the_rule_and_no_recents(self):
        response = self.open_form("replace")
        html = response.content.decode()

        self.assertEqual(
            response.context["edit_form"]["original_teacher_id"],
            self.teacher.pk,
        )
        self.assertIn('data-pick="teachers"', html)
        self.assertIn(f'data-pick-query="replace_for={self.teacher.pk}"', html)
        self.assertIn('data-pick-recent="off"', html)
        self.assertIn('name="new_teacher"', html)

    def test_move_form_has_no_teacher_picker(self):
        response = self.open_form("move")

        self.assertNotContains(response, 'data-pick="teachers"')
        self.assertIsNone(
            response.context["edit_form"]["original_teacher_id"]
        )

    def test_bulk_form_fields(self):
        response = self.client.get(reverse("bulk_changes"))
        html = response.content.decode()

        self.assertEqual(response.status_code, 200)
        self.assertIn('id="bulk-group" name="group" required data-pick="groups"', html)
        self.assertIn('id="bulk-old" name="old_teacher" required data-pick="teachers"', html)
        self.assertIn('data-pick-from="replace_for=#bulk-old"', html)
        # первый список правила не имеет: «кого заменяем» — любой
        self.assertEqual(html.count('data-pick-from="replace_for='), 1)

    def test_changes_list_and_calendar_group_selects(self):
        with fake_today(MONDAY):
            changes = self.client.get(reverse("changes_list"))
            calendar = self.client.get(reverse("calendar"))

        self.assertContains(
            changes, 'id="chg-group" name="group" data-pick="groups"'
        )
        self.assertContains(
            calendar, 'id="calendar-group" name="group" data-pick="groups"'
        )

    def test_native_selects_are_kept(self):
        response = self.open_form("replace")

        self.assertContains(response, "— тот же преподаватель —")
        self.assertContains(response, f'value="{self.teacher2.pk}"')


class PickerScriptTests(ChangeTestCase):
    """Скрипт без браузера: проверяем, что нужные места в нём есть."""

    def source(self):
        return (STATIC / "picker.js").read_text(encoding="utf-8")

    def test_fixed_query_and_recent_switch(self):
        text = self.source()

        self.assertIn("data-pick-query", text)
        self.assertIn('data-pick-recent', text)
        self.assertIn("recentOff(", text)

    def test_recent_is_neither_read_nor_written_when_off(self):
        text = self.source()

        self.assertIn("!recentOff(select)", text)
        self.assertIn("recentOff(current.select)", text)
