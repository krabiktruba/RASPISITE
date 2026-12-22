"""Законченные и закрытые предметы (раунд 68)."""

from datetime import date

from django.urls import reverse

from schedule.models import GRADING_CREDIT, Semester

from .closing import (
    close_subject,
    closed_ranges,
    finished_subjects,
    is_locked,
    reopen_subject,
)
from .models import MARK_FAIL, MARK_PASS, SubjectClosure
from .tests import GroupBase, today_is

START = date(2026, 9, 1)
END = date(2026, 12, 25)
DONE = date(2027, 1, 10)  # семестр уже кончился


class ClosingCase(GroupBase):
    def setUp(self):
        self.semester = Semester.objects.create(
            semester_number=1, start_date=START, end_date=END
        )

    def grade_everyone(self, students=None):
        for student in students or (self.anna, self.boris, self.vera):
            self.mark(student=student, score=80)

    def items(self, user, today=DONE):
        blocks = finished_subjects(user, today)

        return [item for block in blocks for item in block["items"]]

    def close(self, user=None, today=DONE):
        return close_subject(
            user or self.teacher_user, today, self.pair.pk, self.group.pk,
            self.semester.pk,
        )

    def page(self, user, today=DONE):
        self.client.force_login(user)

        with today_is(today):
            return self.client.get(reverse("diary_finished"))

    def post(self, user, data, today=DONE):
        self.client.force_login(user)

        with today_is(today):
            return self.client.post(reverse("diary_finished"), data)


class FinishedListTests(ClosingCase):
    def test_nothing_is_finished_while_the_semester_runs(self):
        self.grade_everyone()

        self.assertEqual(finished_subjects(self.admin, date(2026, 11, 1)), [])

    def test_subject_appears_after_the_semester_end(self):
        self.grade_everyone()

        (item,) = self.items(self.admin)

        self.assertEqual(item["pair"], self.pair)
        self.assertEqual(item["group"], self.group)
        self.assertEqual(item["total"], 3)
        self.assertEqual(item["missing"], [])
        self.assertTrue(item["can_close"])
        self.assertIsNone(item["closure"])

    def test_end_day_itself_is_still_running(self):
        self.grade_everyone()

        self.assertEqual(finished_subjects(self.admin, END), [])
        self.assertEqual(len(self.items(self.admin, date(2026, 12, 26))), 1)

    def test_students_without_a_result_block_closing(self):
        self.mark(student=self.anna, score=80)

        (item,) = self.items(self.admin)

        self.assertFalse(item["can_close"])
        self.assertEqual(item["missing"], ["Борисов Борис", "Ветрова Вера"])

    def test_absent_alone_is_not_a_result(self):
        self.grade_everyone((self.anna, self.boris))
        self.mark(student=self.vera, kind="absent", score=None)

        (item,) = self.items(self.admin)

        self.assertEqual(item["missing"], ["Ветрова Вера"])

    def test_credit_subject_needs_a_credit_mark(self):
        self.pair.grading = GRADING_CREDIT
        self.pair.save()
        self.mark(student=self.anna, kind=MARK_PASS, score=None)
        self.mark(student=self.boris, kind=MARK_FAIL, score=None)
        self.mark(student=self.vera, kind="absent", score=None)

        (item,) = self.items(self.admin)

        self.assertEqual(item["missing"], ["Ветрова Вера"])

    def test_teacher_sees_only_his_subjects(self):
        self.grade_everyone()

        self.assertEqual(len(self.items(self.teacher_user)), 1)
        self.assertEqual(self.items(self.other_user), [])

    def test_classmates_of_another_group_do_not_count(self):
        self.grade_everyone()
        self.mark(student=self.stranger, score=70)

        groups = {item["group"].group_name for item in self.items(self.admin)}

        self.assertEqual(groups, {"А-01", "Б-02"})

    def test_group_comes_from_the_students_profile(self):
        self.mark(student=self.stranger, score=70)

        (item,) = [
            i for i in self.items(self.admin) if i["group"].group_name == "Б-02"
        ]

        self.assertEqual(item["total"], 1)
        self.assertTrue(item["can_close"])


class CloseAndReopenTests(ClosingCase):
    def test_teacher_closes_a_ready_subject(self):
        self.grade_everyone()

        done, text = self.close()

        self.assertTrue(done)
        self.assertIn("Математика", text)

        closure = SubjectClosure.objects.get()

        self.assertEqual(closure.closed_by, self.teacher_user)
        self.assertEqual(closure.semester, self.semester)
        self.assertEqual(self.items(self.admin)[0]["closure"], closure)

    def test_not_ready_subject_is_not_closed(self):
        self.mark(student=self.anna, score=80)

        done, _ = self.close()

        self.assertFalse(done)
        self.assertFalse(SubjectClosure.objects.exists())

    def test_closing_twice_is_refused(self):
        self.grade_everyone()
        self.close()

        done, text = self.close()

        self.assertFalse(done)
        self.assertEqual(text, "Предмет уже закрыт.")
        self.assertEqual(SubjectClosure.objects.count(), 1)

    def test_foreign_teacher_cannot_close(self):
        self.grade_everyone()

        done, _ = self.close(self.other_user)

        self.assertFalse(done)

    def test_running_semester_cannot_be_closed(self):
        self.grade_everyone()

        done, _ = self.close(today=date(2026, 11, 1))

        self.assertFalse(done)

    def test_only_admin_reopens(self):
        self.grade_everyone()
        self.close()
        closure = SubjectClosure.objects.get()

        done, _ = reopen_subject(self.teacher_user, closure.pk)

        self.assertFalse(done)
        self.assertTrue(SubjectClosure.objects.exists())

        done, text = reopen_subject(self.admin, closure.pk)

        self.assertTrue(done)
        self.assertIn("Открыто заново", text)
        self.assertFalse(SubjectClosure.objects.exists())

    def test_reopening_a_missing_closure(self):
        self.assertFalse(reopen_subject(self.admin, 12345)[0])

    def test_admin_closes_too(self):
        self.grade_everyone()

        self.assertTrue(self.close(self.admin)[0])


class LockTests(ClosingCase):
    def test_is_locked_checks_pair_and_dates(self):
        ranges = [(7, START, END)]

        self.assertTrue(is_locked(ranges, 7, date(2026, 10, 19)))
        self.assertTrue(is_locked(ranges, 7, START))
        self.assertTrue(is_locked(ranges, 7, END))
        self.assertFalse(is_locked(ranges, 8, date(2026, 10, 19)))
        self.assertFalse(is_locked(ranges, 7, date(2027, 2, 1)))
        self.assertFalse(is_locked([], 7, date(2026, 10, 19)))

    def test_open_subject_is_editable_after_the_semester(self):
        response = self.open_group(self.teacher_user, today=DONE)

        self.assertTrue(response.context["can_edit"])

    def test_closed_subject_is_not_editable_for_anybody(self):
        self.grade_everyone()
        self.close()

        for user in (self.teacher_user, self.admin):
            with self.subTest(user=user.username):
                response = self.open_group(user, today=DONE)

                self.assertFalse(response.context["can_edit"])
                self.assertContains(response, "diary-locked")

    def test_saving_into_a_closed_subject_is_refused(self):
        self.grade_everyone()
        self.close()

        response = self.save(
            self.teacher_user, {self.anna: "99"}, today=DONE
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.marks()[self.anna.pk].score, 80)

    def test_reopened_subject_is_editable_again(self):
        self.grade_everyone()
        self.close()
        reopen_subject(self.admin, SubjectClosure.objects.get().pk)

        response = self.save(
            self.teacher_user, {self.anna: "99"}, today=DONE
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.marks()[self.anna.pk].score, 99)

    def test_other_groups_are_not_locked(self):
        self.grade_everyone()
        self.close()

        self.assertEqual(len(closed_ranges(self.group.pk)), 1)
        self.assertEqual(closed_ranges(self.stranger.profile.group_id), [])


class FinishedPageTests(ClosingCase):
    def test_student_has_no_page(self):
        self.assertEqual(self.page(self.anna).status_code, 403)

    def test_login_required(self):
        response = self.client.get(reverse("diary_finished"))

        self.assertEqual(response.status_code, 302)

    def test_page_lists_ready_and_waiting_subjects(self):
        self.mark(student=self.anna, score=80)

        waiting = self.page(self.teacher_user)

        self.assertContains(waiting, "Нет итога: Борисов Борис, Ветрова Вера")
        self.assertNotContains(waiting, 'value="close"')

        self.mark(student=self.boris, score=80)
        self.mark(student=self.vera, score=80)

        ready = self.page(self.teacher_user)

        self.assertContains(ready, 'value="close"')
        self.assertContains(ready, "Итоги есть у всех (3)")

    def test_empty_page_hint(self):
        self.assertContains(self.page(self.admin), "Законченных предметов пока нет")

    def test_post_closes_and_redirects(self):
        self.grade_everyone()

        response = self.post(self.teacher_user, {
            "action": "close", "pair": self.pair.pk,
            "group": self.group.pk, "semester": self.semester.pk,
        })

        self.assertRedirects(
            response, reverse("diary_finished"), fetch_redirect_response=False
        )
        self.assertTrue(SubjectClosure.objects.exists())
        self.assertContains(self.page(self.teacher_user), "Закрыт ")

    def test_teacher_cannot_reopen_through_the_page(self):
        self.grade_everyone()
        self.close()

        self.post(self.teacher_user, {
            "action": "reopen", "closure": SubjectClosure.objects.get().pk,
        })

        self.assertTrue(SubjectClosure.objects.exists())

    def test_admin_reopens_through_the_page(self):
        self.grade_everyone()
        self.close()

        page = self.page(self.admin)

        self.assertContains(page, "Открыть заново")

        self.post(self.admin, {
            "action": "reopen", "closure": SubjectClosure.objects.get().pk,
        })

        self.assertFalse(SubjectClosure.objects.exists())

    def test_garbage_post_does_nothing(self):
        for data in ({}, {"action": "boom"}, {"action": "close", "pair": "x"}):
            with self.subTest(data=data):
                response = self.post(self.admin, data)

                self.assertEqual(response.status_code, 302)
                self.assertFalse(SubjectClosure.objects.exists())

    def test_staff_menu_has_the_link_students_do_not(self):
        link = f'href="{reverse("diary_finished")}"'
        self.client.force_login(self.teacher_user)

        with today_is(DONE):
            teacher = self.client.get(reverse("diary_home"))

        self.assertContains(teacher, link)

        self.client.force_login(self.anna)

        with today_is(DONE):
            student = self.client.get(reverse("diary_home"))

        self.assertNotContains(student, link)
