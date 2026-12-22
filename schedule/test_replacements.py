"""Замена преподавателя: теги и подсказка «свободны сейчас» (раунд 55)."""

from datetime import date

from django.contrib.messages import constants as message_levels
from django.contrib.messages import get_messages
from django.urls import reverse

from . import replacements
from .changes import load_changes, teacher_conflict
from .models import Calendar, Day, Group, ScheduleChange, TeacherTag, Weekday
from .tests import (
    MONDAY,
    BaseTestCase,
    fake_today,
    make_pair,
    make_teacher,
)

TUESDAY = date(2026, 10, 20)


class ReplacementBase(BaseTestCase):
    """Иванов (математика, тег «Математика»), ещё трое с тегами и без."""

    def setUp(self):
        self.client.force_login(self.admin)
        today = fake_today(MONDAY)
        today.start()
        self.addCleanup(today.stop)

        self.math_tag = TeacherTag.objects.create(tag_name="Математика")
        self.sport_tag = TeacherTag.objects.create(tag_name="Спорт")

        self.teacher.teacher_tag = self.math_tag
        self.teacher.save()

        self.petrov = make_teacher("Петров П. П.", "petrov@gmail.com")
        self.sidorov = make_teacher("Сидоров С. С.", "sidorov@gmail.com")
        self.kuznetsov = make_teacher("Кузнецов К. К.", "kuznetsov@gmail.com")
        self.plain = make_teacher("Без Тега Б. Т.", "plain@gmail.com")

        for teacher, tag in (
            (self.petrov, self.math_tag),
            (self.sidorov, self.math_tag),
            (self.kuznetsov, self.sport_tag),
        ):
            teacher.teacher_tag = tag
            teacher.save()

        self.other = Group.objects.create(
            group_tag=self.faculty,
            group_name="Б-02", group_course=self.course, shift=self.shift
        )

    def add_day(self, group, pair, weekday, number):
        return Day.objects.create(
            group=group, pair=pair, pair_number=number,
            weekday=Weekday.objects.get(pk=weekday),
        )

    def calendar(self, day):
        return Calendar.objects.get_or_create(
            date=day, defaults={"weekday": day.isoweekday()}
        )[0]

    def change(self, group, pair, number, kind, **extra):
        return ScheduleChange.objects.create(
            calendar=self.calendar(MONDAY), group=group, pair=pair,
            old_pair_number=number, change_type=kind, **extra,
        )

    def post(self, teacher, number=1, group=None):
        return self.client.post(
            reverse("group_change", args=[(group or self.group).pk]),
            {"kind": "replace", "date": MONDAY.isoformat(),
             "number": number, "new_teacher": teacher.pk},
        )

    def errors(self, response):
        return [
            str(message) for message in get_messages(response.wsgi_request)
            if message.level == message_levels.ERROR
        ]

    def busy(self, skip=None):
        return replacements.busy_teachers(
            MONDAY, 1, load_changes(MONDAY, MONDAY), skip_change_id=skip
        )


class CandidateTests(ReplacementBase):
    def test_only_same_tag_can_replace(self):
        names = set(
            replacements.candidates_for(self.teacher.pk)
            .values_list("teacher_name", flat=True)
        )

        self.assertEqual(names, {"Петров П. П.", "Сидоров С. С."})

    def test_the_teacher_is_not_his_own_candidate(self):
        self.assertFalse(
            replacements.candidates_for(self.teacher.pk)
            .filter(pk=self.teacher.pk).exists()
        )

    def test_untagged_original_can_be_replaced_by_anyone(self):
        names = set(
            replacements.candidates_for(self.plain.pk)
            .values_list("teacher_name", flat=True)
        )

        self.assertEqual(
            names,
            {"Иванов И. И.", "Петров П. П.", "Сидоров С. С.",
             "Кузнецов К. К."},
        )

    def test_untagged_teacher_cannot_replace_a_tagged_one(self):
        self.assertFalse(
            replacements.can_replace(self.teacher.pk, self.plain.pk)
        )

    def test_teacher_without_account_is_never_offered(self):
        from .models import Teacher

        ghost = Teacher.objects.create(
            teacher_name="Без Аккаунта", teacher_tag=self.math_tag
        )

        self.assertFalse(
            replacements.candidates_for(self.teacher.pk)
            .filter(pk=ghost.pk).exists()
        )

    def test_tag_error_text(self):
        self.assertEqual(
            replacements.tag_error(self.teacher, self.petrov), ""
        )
        message = replacements.tag_error(self.teacher, self.kuznetsov)
        self.assertIn("«Математика»", message)
        self.assertIn("«Спорт»", message)
        self.assertIn(
            "тега нет", replacements.tag_error(self.teacher, self.plain)
        )
        self.assertEqual(
            replacements.tag_error(self.plain, self.kuznetsov), ""
        )


class SaveReplaceTests(ReplacementBase):
    def test_other_tag_is_refused(self):
        response = self.post(self.kuznetsov)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("с тем же тегом", self.errors(response)[0])

    def test_teacher_without_tag_is_refused(self):
        response = self.post(self.plain)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("с тем же тегом", self.errors(response)[0])

    def test_same_tag_is_saved(self):
        response = self.post(self.petrov)

        self.assertEqual(self.errors(response), [])
        change = ScheduleChange.objects.get()
        self.assertEqual(change.new_teacher, self.petrov)

    def test_busy_teacher_is_still_refused(self):
        self.add_day(self.other, make_pair(self.other, self.petrov, "Физика"),
                     1, 1)

        response = self.post(self.petrov)

        self.assertFalse(ScheduleChange.objects.exists())
        self.assertIn("в это время ведёт группу Б-02", self.errors(response)[0])

    def test_name_only_replace_needs_no_tag(self):
        response = self.client.post(
            reverse("group_change", args=[self.group.pk]),
            {"kind": "replace", "date": MONDAY.isoformat(), "number": 1,
             "new_pair_name": "Алгебра"},
        )

        self.assertEqual(self.errors(response), [])
        self.assertEqual(ScheduleChange.objects.get().new_pair_name, "Алгебра")

    def test_untagged_original_accepts_any_teacher(self):
        self.teacher.teacher_tag = None
        self.teacher.save()

        response = self.post(self.kuznetsov)

        self.assertEqual(self.errors(response), [])
        self.assertEqual(ScheduleChange.objects.count(), 1)


class BusyTests(ReplacementBase):
    """busy_teachers обязан давать тот же ответ, что и teacher_conflict."""

    def assert_same_as_conflict(self, skip=None):
        changes = load_changes(MONDAY, MONDAY)
        busy = replacements.busy_teachers(
            MONDAY, 1, changes, skip_change_id=skip
        )
        teachers = [self.teacher, self.petrov, self.sidorov,
                    self.kuznetsov, self.plain]
        expected = {
            teacher.pk for teacher in teachers
            if teacher_conflict(
                teacher.pk, MONDAY, 1, changes, skip_change_id=skip
            )
        }

        self.assertEqual(set(busy), expected)

        for group_name in busy.values():
            self.assertTrue(group_name)

        return busy

    def test_plain_schedule(self):
        busy = self.assert_same_as_conflict()

        self.assertEqual(busy, {self.teacher.pk: "А-01"})

    def test_second_group_makes_a_teacher_busy(self):
        self.add_day(self.other, make_pair(self.other, self.petrov, "Физика"),
                     1, 1)

        busy = self.assert_same_as_conflict()

        self.assertEqual(busy[self.petrov.pk], "Б-02")

    def test_other_pair_number_does_not_matter(self):
        self.add_day(self.other, make_pair(self.other, self.petrov, "Физика"),
                     1, 2)

        self.assertNotIn(self.petrov.pk, self.assert_same_as_conflict())

    def test_other_weekday_does_not_matter(self):
        self.add_day(self.other, make_pair(self.other, self.petrov, "Физика"),
                     2, 1)

        self.assertNotIn(self.petrov.pk, self.assert_same_as_conflict())

    def test_cancelled_lesson_frees_the_teacher(self):
        pair = make_pair(self.other, self.petrov, "Физика")
        self.add_day(self.other, pair, 1, 1)
        self.change(self.other, pair, 1, "CANCEL")

        self.assertNotIn(self.petrov.pk, self.assert_same_as_conflict())

    def test_moved_away_lesson_frees_the_teacher(self):
        pair = make_pair(self.other, self.petrov, "Физика")
        self.add_day(self.other, pair, 1, 1)
        self.change(
            self.other, pair, 1, "MOVE",
            new_calendar=self.calendar(TUESDAY), new_pair_number=3,
        )

        self.assertNotIn(self.petrov.pk, self.assert_same_as_conflict())

    def test_replaced_lesson_moves_the_busy_flag(self):
        pair = make_pair(self.other, self.petrov, "Физика")
        self.add_day(self.other, pair, 1, 1)
        self.change(self.other, pair, 1, "REPLACE", new_teacher=self.sidorov)

        busy = self.assert_same_as_conflict()

        self.assertNotIn(self.petrov.pk, busy)
        self.assertEqual(busy[self.sidorov.pk], "Б-02")

    def test_replace_without_teacher_keeps_the_original_busy(self):
        pair = make_pair(self.other, self.petrov, "Физика")
        self.add_day(self.other, pair, 1, 1)
        self.change(self.other, pair, 1, "REPLACE", new_pair_name="Новая")

        self.assertIn(self.petrov.pk, self.assert_same_as_conflict())

    def test_moved_in_lesson_makes_the_teacher_busy(self):
        pair = make_pair(self.other, self.kuznetsov, "Физра")
        self.add_day(self.other, pair, 2, 4)
        ScheduleChange.objects.create(
            calendar=self.calendar(TUESDAY), group=self.other, pair=pair,
            old_pair_number=4, new_calendar=self.calendar(MONDAY),
            new_pair_number=1, change_type="MOVE",
        )

        busy = self.assert_same_as_conflict()

        self.assertEqual(busy[self.kuznetsov.pk], "Б-02")

    def test_existing_change_of_the_slot_is_skipped(self):
        change = self.change(
            self.group, self.pair, 1, "REPLACE", new_teacher=self.petrov
        )

        self.assertIn(self.petrov.pk, self.assert_same_as_conflict())
        self.assertNotIn(
            self.petrov.pk, self.assert_same_as_conflict(skip=change.pk)
        )

    def test_legacy_replace_without_number_is_busy(self):
        pair = make_pair(self.other, self.petrov, "Физика")
        self.add_day(self.other, pair, 1, 1)
        self.change(self.other, pair, None, "REPLACE", new_teacher=self.sidorov)

        self.assertIn(self.sidorov.pk, self.assert_same_as_conflict())

    def test_few_queries_for_many_teachers(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        for index in range(6):
            teacher = make_teacher(f"Тест {index}", f"t{index}@gmail.com")
            group = Group.objects.create(
                group_tag=self.faculty,
                group_name=f"Г-{index}", group_course=self.course,
                shift=self.shift,
            )
            self.add_day(group, make_pair(group, teacher, "Пара"), 1, 1)

        changes = load_changes(MONDAY, MONDAY)

        with CaptureQueriesContext(connection) as queries:
            busy = replacements.busy_teachers(MONDAY, 1, changes)

        self.assertEqual(len(busy), 7)
        self.assertLessEqual(len(queries), 3)


class FreeTeachersTests(ReplacementBase):
    def test_split_into_free_and_busy(self):
        self.add_day(self.other, make_pair(self.other, self.petrov, "Физика"),
                     1, 1)

        free, taken = replacements.free_teachers(
            self.teacher.pk, MONDAY, 1, load_changes(MONDAY, MONDAY)
        )

        self.assertEqual([t.pk for t in free], [self.sidorov.pk])
        self.assertEqual(
            [(t.pk, name) for t, name in taken],
            [(self.petrov.pk, "Б-02")],
        )

    def test_everybody_free(self):
        free, taken = replacements.free_teachers(
            self.teacher.pk, MONDAY, 1, load_changes(MONDAY, MONDAY)
        )

        self.assertEqual(
            [t.teacher_name for t in free],
            ["Петров П. П.", "Сидоров С. С."],
        )
        self.assertEqual(taken, [])


class EndpointTests(ReplacementBase):
    def get(self, **params):
        params.setdefault("date", MONDAY.isoformat())
        params.setdefault("number", 1)

        return self.client.get(
            reverse("group_free_teachers", args=[self.group.pk]), params
        )

    def test_answer_structure(self):
        self.add_day(self.other, make_pair(self.other, self.petrov, "Физика"),
                     1, 1)

        response = self.get()
        data = response.json()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(data["tag"], "Математика")
        self.assertEqual(
            data["free"],
            [{"id": self.sidorov.pk, "name": "Сидоров С. С."}],
        )
        self.assertEqual(
            data["busy"],
            [{"id": self.petrov.pk, "name": "Петров П. П.", "group": "Б-02"}],
        )
        self.assertEqual(response["Cache-Control"], "no-store")

    def test_existing_replacement_of_the_slot_does_not_block_itself(self):
        self.change(self.group, self.pair, 1, "REPLACE",
                    new_teacher=self.petrov)

        data = self.get().json()

        self.assertIn(self.petrov.pk, [item["id"] for item in data["free"]])

    def test_without_tag_the_hint_is_empty(self):
        self.teacher.teacher_tag = None
        self.teacher.save()

        data = self.get().json()

        self.assertEqual(data["tag"], "")
        self.assertEqual(len(data["free"]) + len(data["busy"]), 4)

    def test_bad_parameters(self):
        self.assertEqual(self.get(date="не дата").status_code, 400)
        self.assertEqual(self.get(number=9).status_code, 400)
        self.assertEqual(self.get(number="x").status_code, 400)

    def test_slot_without_lesson(self):
        self.assertEqual(self.get(number=3).status_code, 404)

    def test_unknown_group(self):
        response = self.client.get(
            reverse("group_free_teachers", args=[9999]),
            {"date": MONDAY.isoformat(), "number": 1},
        )

        self.assertEqual(response.status_code, 404)

    def test_student_is_refused(self):
        self.client.force_login(self.user)

        self.assertEqual(self.get().status_code, 403)

    def test_anonymous_goes_to_login(self):
        self.client.logout()

        response = self.get()

        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)


class FormTests(ReplacementBase):
    def page(self, **extra):
        params = {
            "date": MONDAY.isoformat(), "edit": "1", "act": "replace",
            "slot": MONDAY.isoformat(), "number": 1,
        }
        params.update(extra)

        return self.client.get(
            reverse("group_schedule", args=[self.group.pk]), params
        )

    def test_select_has_only_same_tag_teachers(self):
        response = self.page()
        listed = {t.teacher_name for t in response.context["edit_form"]["teachers"]}

        self.assertEqual(listed, {"Петров П. П.", "Сидоров С. С."})
        self.assertNotContains(response, "Кузнецов К. К.")

    def test_form_shows_tag_and_free_button(self):
        response = self.page()

        self.assertContains(response, "Кто свободен сейчас")
        self.assertContains(response, "data-free-teachers")
        self.assertContains(response, "free_teachers.js")
        self.assertContains(response, "Математика")
        self.assertEqual(
            response.context["edit_form"]["tag"], self.math_tag
        )

    def test_form_for_untagged_teacher_says_any_will_do(self):
        self.teacher.teacher_tag = None
        self.teacher.save()

        response = self.page()

        self.assertContains(response, "подойдёт любой")
        self.assertIsNone(response.context["edit_form"]["tag"])

    def test_move_form_has_no_teacher_list(self):
        response = self.page(act="move")

        self.assertNotContains(response, "data-free-teachers")

    def test_replaced_slot_still_offers_candidates_of_the_original(self):
        self.change(self.group, self.pair, 1, "REPLACE",
                    new_teacher=self.petrov)

        response = self.page()
        listed = {t.teacher_name for t in response.context["edit_form"]["teachers"]}

        self.assertEqual(listed, {"Петров П. П.", "Сидоров С. С."})
