"""Перевод групп на следующий курс — «элеватор» (раунд 81)."""

from django.urls import reverse

from schedule import elevator
from schedule.context import BACK_PARENTS, zone_of
from schedule.models import (
    TRANSITION_APPLIED,
    TRANSITION_ROLLED_BACK,
    ActionLog,
    Course,
    Day,
    Group,
    GroupTransition,
)

from .tests import LessonBase, make_student


class ElevatorBase(LessonBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        for number in (2, 3, 4):
            Course.objects.get_or_create(course_id=number)

        cls.g = {}

        for name in ("ПО-107", "ПО-108", "ПО-207", "ПО-307", "ПО-407"):
            cls.g[name] = Group.objects.create(
                group_tag=cls.faculty,
                group_name=name, group_course_id=int(name[3]),
                shift=cls.group.shift,
            )

        cls.po107_student = make_student("kim", "Ким", "Ким", cls.g["ПО-107"])
        Day.objects.create(
            group=cls.g["ПО-107"], pair=cls.pair, pair_number=2,
            weekday_id=2,
        )

    def login(self):
        self.client.force_login(self.admin)

    def url(self):
        return reverse("elevator_home")

    def plan(self, **choices):
        return elevator.build_plan({str(k): v for k, v in choices.items()})

    def apply(self, choices=None, **extra):
        """Нажатие «Выполнить переход» после просмотра плана."""
        choices = choices or {}
        plan = elevator.build_plan(choices)
        data = {"action": "apply", "seen": plan["signature"], "confirm": "1"}
        data.update({f"act_{pk}": value for pk, value in choices.items()})
        data.update(extra)
        self.login()

        return self.client.post(self.url(), data)

    def names(self):
        return {g.group_id: g.group_name for g in Group.objects.all()}

    def resolve_graduates(self):
        return {self.g["ПО-407"].pk: "graduate"}

    def second_run(self):
        """Второй переход после первого: двое остаются, чтобы не было
        совпадений названий (выпуск в тот же год дал бы одинаковые имена)."""
        return {self.g["ПО-107"].pk: "stay", self.g["ПО-207"].pk: "stay"}


class AccessTests(ElevatorBase):
    def test_only_staff(self):
        self.assertEqual(self.client.get(self.url()).status_code, 302)
        self.client.force_login(self.teacher_user)
        self.assertEqual(self.client.get(self.url()).status_code, 403)
        self.client.force_login(self.anna)
        self.assertEqual(self.client.get(self.url()).status_code, 403)

    def test_a_teacher_cannot_apply(self):
        plan = elevator.build_plan(self.resolve_graduates())
        self.client.force_login(self.teacher_user)
        response = self.client.post(self.url(), {
            "action": "apply", "seen": plan["signature"], "confirm": "1",
        })

        self.assertEqual(response.status_code, 403)
        self.assertEqual(GroupTransition.objects.count(), 0)

    def test_back_and_zone_and_workshop_link(self):
        for name in ("elevator_home", "elevator_undo"):
            self.assertIn(name, BACK_PARENTS)

        self.assertEqual(zone_of("elevator_home")[0], "admin")
        self.login()
        self.assertContains(self.client.get(reverse("workshop")), self.url())


class PlanTests(ElevatorBase):
    def entries(self, plan):
        return {e["old_name"]: e for e in plan["entries"]}

    def test_default_plan(self):
        entries = self.entries(self.plan())

        self.assertEqual(entries["ПО-107"]["new_name"], "ПО-207")
        self.assertEqual(entries["ПО-107"]["new_course"], 2)
        self.assertEqual(entries["ПО-108"]["new_name"], "ПО-208")
        self.assertEqual(entries["ПО-207"]["new_name"], "ПО-307")
        self.assertEqual(entries["ПО-307"]["new_name"], "ПО-407")

    def test_last_course_stays_and_odd_names_are_left_alone(self):
        entries = self.entries(self.plan())

        self.assertEqual(entries["ПО-407"]["action"], "stay")
        self.assertEqual(entries["ПО-407"]["kind"], "last")
        self.assertEqual(entries["А-01"]["kind"], "odd")
        self.assertEqual(entries["А-01"]["action"], "stay")
        self.assertEqual(entries["Б-02"]["kind"], "odd")

    def test_a_name_that_disagrees_with_the_course_is_odd(self):
        Group.objects.create(
            group_tag=self.faculty,
            group_name="ИС-205", group_course_id=3, shift=self.group.shift,
        )

        self.assertEqual(self.entries(self.plan())["ИС-205"]["kind"], "odd")

    def test_the_graduating_group_blocks_the_arrival_of_the_third_year(self):
        plan = self.plan()

        self.assertTrue(any("ПО-407" in text for text in plan["problems"]))
        self.assertIn("Выпустить", " ".join(plan["problems"]))

    def test_graduating_the_last_course_frees_the_code(self):
        plan = elevator.build_plan(self.resolve_graduates(), year=2027)
        entries = self.entries(plan)

        self.assertEqual(plan["problems"], [])
        self.assertEqual(entries["ПО-407"]["new_name"], "ПО-407 (вып. 2027)")
        self.assertEqual(entries["ПО-407"]["new_course"], 4)
        self.assertEqual(plan["graduates"], 1)

    def test_keeping_a_group_back_that_collides(self):
        plan = elevator.build_plan(
            {**self.resolve_graduates(), str(self.g["ПО-207"].pk): "stay"}
        )

        self.assertTrue(any("ПО-107" in text for text in plan["problems"]))

    def test_keeping_both_back_is_fine(self):
        plan = elevator.build_plan({
            **self.resolve_graduates(),
            str(self.g["ПО-207"].pk): "stay", str(self.g["ПО-107"].pk): "stay",
            str(self.g["ПО-108"].pk): "stay",
        })

        self.assertEqual(plan["problems"], [])
        self.assertEqual(plan["movers"], 1)  # ПО-307 → ПО-407

    def test_a_missing_next_course_makes_the_group_last(self):
        Group.objects.filter(group_course_id=4).delete()
        Course.objects.filter(course_id=4).delete()
        entries = self.entries(self.plan())

        self.assertEqual(entries["ПО-307"]["kind"], "last")

    def test_signature_changes_with_the_choice(self):
        one = self.plan()["signature"]
        other = self.plan(**{str(self.g["ПО-108"].pk): "stay"})["signature"]

        self.assertNotEqual(one, other)


class PageTests(ElevatorBase):
    def test_page_shows_old_and_new_names_and_the_conflict(self):
        self.login()
        page = self.client.get(self.url())

        self.assertContains(page, "ПЕРЕВОД ГРУПП")
        self.assertContains(page, "ПО-207")
        self.assertContains(page, "Есть конфликты")
        self.assertContains(page, "Выпустить")
        self.assertContains(page, "название не по образцу")
        self.assertContains(page, "disabled")

    def test_page_after_choosing_graduate_can_be_applied(self):
        self.login()
        page = self.client.post(self.url(), {
            "action": "recheck", f"act_{self.g['ПО-407'].pk}": "graduate",
        })

        self.assertContains(page, "Будет переведено групп: 4, выпущено: 1")
        self.assertContains(page, 'name="confirm"')
        self.assertNotContains(page, "Есть конфликты")

    def test_the_enter_key_does_not_apply(self):
        self.login()
        html = self.client.get(self.url()).content.decode()

        self.assertLess(html.index("import-default"), html.index('value="apply"'))


class ApplyTests(ElevatorBase):
    def test_apply_renames_and_moves_up_and_keeps_everything_else(self):
        response = self.apply(self.resolve_graduates())

        self.assertRedirects(response, self.url(), fetch_redirect_response=False)
        names = {g.pk: (g.group_name, g.group_course_id) for g in Group.objects.all()}

        self.assertEqual(names[self.g["ПО-107"].pk], ("ПО-207", 2))
        self.assertEqual(names[self.g["ПО-108"].pk], ("ПО-208", 2))
        self.assertEqual(names[self.g["ПО-207"].pk], ("ПО-307", 3))
        self.assertEqual(names[self.g["ПО-307"].pk], ("ПО-407", 4))
        self.assertEqual(names[self.g["ПО-407"].pk][1], 4)
        self.assertIn("вып.", names[self.g["ПО-407"].pk][0])
        self.assertEqual(names[self.group.pk], ("А-01", 1))

        # Студенты и расписание остались у тех же групп
        self.po107_student.profile.refresh_from_db()
        self.assertEqual(self.po107_student.profile.group_id, self.g["ПО-107"].pk)
        self.assertTrue(
            Day.objects.filter(group=self.g["ПО-107"], pair_number=2).exists()
        )

    def test_the_transition_is_journaled_and_logged(self):
        self.apply(self.resolve_graduates())
        transition = GroupTransition.objects.get()

        self.assertEqual(transition.status, TRANSITION_APPLIED)
        self.assertEqual(len(transition.items), 5)
        self.assertEqual(transition.user_name, "boss")
        self.assertTrue(
            ActionLog.objects.filter(
                summary__contains=f"Переход групп на следующий курс №{transition.pk}"
            ).exists()
        )

        self.login()
        page = self.client.get(self.url())

        self.assertContains(page, "переведено групп: 4, выпущено: 1")
        self.assertContains(page, reverse("elevator_undo", args=[transition.pk]))

    def test_without_the_confirmation_nothing_changes(self):
        before = self.names()
        response = self.apply(self.resolve_graduates(), confirm="")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "галочку подтверждения")
        self.assertEqual(self.names(), before)
        self.assertEqual(GroupTransition.objects.count(), 0)

    def test_a_changed_list_must_be_looked_at_again(self):
        before = self.names()
        response = self.apply(self.resolve_graduates(), seen="0123456789abcdef")

        self.assertContains(response, "Список изменился")
        self.assertEqual(self.names(), before)

    def test_conflicts_block_the_transition(self):
        before = self.names()
        response = self.apply({})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.names(), before)
        self.assertEqual(GroupTransition.objects.count(), 0)

    def test_a_second_run_soon_after_needs_the_second_tick(self):
        self.apply(self.resolve_graduates())
        names = self.names()
        # теперь выпускная группа «ПО-407 (вып.)» не по образцу, ПО-407 — новая
        response = self.apply({})

        self.assertContains(response, "уже выполнялся недавно")
        self.assertEqual(self.names(), names)

        self.apply(self.second_run(), again="1")
        self.assertEqual(GroupTransition.objects.count(), 2)

    def test_a_group_changed_meanwhile_stops_the_transition(self):
        plan = elevator.build_plan(self.resolve_graduates())
        Group.objects.filter(pk=self.g["ПО-107"].pk).update(group_name="ПО-109")

        with self.assertRaises(elevator.ElevatorError):
            elevator.apply_plan(plan, self.admin)

        self.assertEqual(GroupTransition.objects.count(), 0)
        # и ничего не переименовалось наполовину
        self.assertEqual(Group.objects.get(pk=self.g["ПО-207"].pk).group_name, "ПО-207")

    def test_group_changes_appear_in_the_action_log(self):
        self.apply(self.resolve_graduates())

        self.assertTrue(
            ActionLog.objects.filter(summary__contains="ПО-207").exists()
        )


class UndoTests(ElevatorBase):
    def done(self):
        self.apply(self.resolve_graduates())

        return GroupTransition.objects.get()

    def undo_url(self, transition):
        return reverse("elevator_undo", args=[transition.pk])

    def test_the_page_shows_what_will_come_back(self):
        transition = self.done()
        self.login()
        page = self.client.get(self.undo_url(transition))

        self.assertContains(page, "ПО-107")
        self.assertContains(page, "Отменить переход")
        self.assertEqual(Group.objects.get(pk=self.g["ПО-107"].pk).group_name, "ПО-207")

    def test_undo_restores_names_and_courses(self):
        transition = self.done()
        response = self.client.post(self.undo_url(transition), {"confirm": "1"})

        self.assertRedirects(response, self.url(), fetch_redirect_response=False)

        for name, group in self.g.items():
            group.refresh_from_db()
            self.assertEqual((group.group_name, group.group_course_id), (name, int(name[3])))

        transition.refresh_from_db()
        self.assertEqual(transition.status, TRANSITION_ROLLED_BACK)
        self.assertEqual(transition.rolled_back_by, "boss")

    def test_undo_needs_the_confirmation(self):
        transition = self.done()
        response = self.client.post(self.undo_url(transition), {})

        self.assertContains(response, "галочку подтверждения")
        self.assertEqual(Group.objects.get(pk=self.g["ПО-107"].pk).group_name, "ПО-207")

    def test_a_group_renamed_by_hand_is_not_touched(self):
        transition = self.done()
        Group.objects.filter(pk=self.g["ПО-108"].pk).update(group_name="ПО-299")
        self.client.post(self.undo_url(transition), {"confirm": "1"})

        self.assertEqual(Group.objects.get(pk=self.g["ПО-108"].pk).group_name, "ПО-299")
        self.assertEqual(Group.objects.get(pk=self.g["ПО-107"].pk).group_name, "ПО-107")
        transition.refresh_from_db()
        self.assertIn("ПО-299", transition.rollback_note)

    def test_only_the_last_transition_can_be_undone(self):
        first = self.done()
        self.apply(self.second_run(), again="1")
        self.assertEqual(GroupTransition.objects.count(), 2)
        self.login()
        page = self.client.get(self.undo_url(first))

        self.assertContains(page, "Отменить нельзя")

    def test_a_second_undo_is_refused(self):
        transition = self.done()
        self.client.post(self.undo_url(transition), {"confirm": "1"})

        self.assertContains(self.client.get(self.undo_url(transition)), "Отменить нельзя")

    def test_unknown_transition_is_404(self):
        self.login()

        self.assertEqual(self.client.get(reverse("elevator_undo", args=[999])).status_code, 404)

    def test_undo_is_logged(self):
        transition = self.done()
        self.client.post(self.undo_url(transition), {"confirm": "1"})

        self.assertTrue(
            ActionLog.objects.filter(summary__contains="Отмена перехода групп").exists()
        )
