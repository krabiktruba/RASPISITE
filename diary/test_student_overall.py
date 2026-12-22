"""Общий журнал студента и итоги по семестрам/курсам (раунд 68)."""

from datetime import date

from django.test import SimpleTestCase
from django.urls import reverse

from schedule.models import GRADING_CREDIT, Day, Semester, Weekday

from .models import MARK_ABSENT, MARK_FAIL, MARK_PASS, GradeType
from .student_overall import course_of, semester_results
from .test_student_journal import JournalCase
from .tests import AFTER, make_pair

SPRING = (date(2027, 2, 1), date(2027, 6, 1))
THIRD = (date(2027, 9, 1), date(2027, 12, 24))


def code(value):
    return GradeType.objects.get(code=value)


class CourseTests(SimpleTestCase):
    def test_course_of_semester(self):
        self.assertEqual(
            [course_of(n) for n in range(1, 9)], [1, 1, 2, 2, 3, 3, 4, 4]
        )


class ResultsCase(JournalCase):
    def physics(self):
        return make_pair(self.group, self.teacher, "Физика")

    def spring(self):
        return Semester.objects.create(
            semester_number=2, start_date=SPRING[0], end_date=SPRING[1]
        )

    def results(self, user=None):
        return semester_results(user or self.anna)


class SemesterResultsTests(ResultsCase):
    def test_no_marks_no_results(self):
        self.assertEqual(self.results(), {"courses": [], "average": None})

    def test_subject_finals_and_semester_average(self):
        physics = self.physics()
        self.mark(student=self.anna, score=80)
        self.mark(student=self.anna, score=60, pair=physics)

        (course,) = self.results()["courses"]
        (item,) = course["semesters"]

        self.assertEqual(course["number"], 1)
        self.assertEqual(
            [(s["name"], s["final"]) for s in item["subjects"]],
            [("Математика", 80), ("Физика", 60)],
        )
        self.assertEqual(item["average"], 70.0)
        self.assertEqual(course["average"], 70.0)
        self.assertEqual(self.results()["average"], 70.0)

    def test_final_uses_the_weights(self):
        self.mark(student=self.anna, score=80, grade_type=code("regular"))
        self.mark(student=self.anna, score=60, pair_number=2,
                  grade_type=code("exam"))

        subject = self.results()["courses"][0]["semesters"][0]["subjects"][0]

        self.assertEqual(subject["final"], 66)
        self.assertEqual(subject["average"], 65.7)

    def test_average_is_rounded_half_up(self):
        physics = self.physics()
        self.mark(student=self.anna, score=85)
        self.mark(student=self.anna, score=86, pair=physics)

        self.assertEqual(self.results()["average"], 85.5)

    def test_course_is_the_mean_of_its_semesters(self):
        self.spring()
        self.mark(student=self.anna, score=80)
        self.mark(student=self.anna, score=100, lesson_date=SPRING[0])

        (course,) = self.results()["courses"]

        self.assertEqual(
            [s["average"] for s in course["semesters"]], [80.0, 100.0]
        )
        self.assertEqual(course["average"], 90.0)
        self.assertEqual(self.results()["average"], 90.0)

    def test_second_course_is_separate_and_all_time_covers_everything(self):
        self.spring()
        Semester.objects.create(
            semester_number=3, start_date=THIRD[0], end_date=THIRD[1]
        )
        self.mark(student=self.anna, score=60)
        self.mark(student=self.anna, score=80, lesson_date=SPRING[0])
        self.mark(student=self.anna, score=100, lesson_date=THIRD[0])

        result = self.results()

        self.assertEqual([c["number"] for c in result["courses"]], [1, 2])
        self.assertEqual([c["average"] for c in result["courses"]], [70.0, 100.0])
        self.assertEqual(result["average"], 80.0)

    def test_credit_subjects_are_shown_but_not_averaged(self):
        zachet = self.physics()
        zachet.grading = GRADING_CREDIT
        zachet.save()
        self.mark(student=self.anna, score=80)
        self.mark(student=self.anna, kind=MARK_FAIL, score=None, pair=zachet)
        self.mark(student=self.anna, kind=MARK_PASS, score=None, pair=zachet,
                  lesson_date=date(2026, 11, 2))

        item = self.results()["courses"][0]["semesters"][0]
        credit = next(s for s in item["subjects"] if s["credit"])

        self.assertEqual(credit["credit_word"], "зачтено")
        self.assertIsNone(credit["final"])
        self.assertEqual(item["average"], 80.0)

    def test_only_absences_give_a_subject_without_a_number(self):
        self.mark(student=self.anna, kind=MARK_ABSENT, score=None)

        item = self.results()["courses"][0]["semesters"][0]

        self.assertIsNone(item["subjects"][0]["final"])
        self.assertIsNone(item["average"])

    def test_marks_outside_any_semester_are_ignored(self):
        self.mark(student=self.anna, score=80, lesson_date=date(2026, 8, 3))

        self.assertEqual(self.results(), {"courses": [], "average": None})

    def test_other_students_marks_are_not_mixed_in(self):
        self.mark(student=self.boris, score=10)
        self.mark(student=self.anna, score=90)

        self.assertEqual(self.results()["average"], 90.0)


class OverallPageTests(ResultsCase):
    def page(self, query="", user=None, today=AFTER):
        return self.open(user or self.anna, "my_all", query=query, today=today)

    def with_physics_on_tuesday(self):
        physics = self.physics()
        Day.objects.create(
            group=self.group, pair=physics, pair_number=1,
            weekday=Weekday.objects.get(pk=2),
        )

        return physics

    def test_rows_are_subjects_and_columns_are_dates(self):
        self.with_physics_on_tuesday()

        context = self.page().context

        self.assertEqual(
            [row["name"] for row in context["rows"]], ["Математика", "Физика"]
        )
        self.assertEqual(
            [c["date_label"] for c in context["columns"]],
            ["05.10", "06.10", "12.10", "13.10", "19.10", "20.10", "26.10",
             "27.10"],
        )

    def test_cells_show_marks_and_empty_days(self):
        self.with_physics_on_tuesday()
        self.mark(student=self.anna, score=85)

        context = self.page().context
        math = context["rows"][0]["cells"]
        labels = [c["date_label"] for c in context["columns"]]

        self.assertEqual(math[labels.index("19.10")]["text"], "85")
        self.assertTrue(math[labels.index("19.10")]["has_lesson"])
        self.assertFalse(math[labels.index("20.10")]["has_lesson"])
        self.assertEqual(math[labels.index("12.10")]["text"], "")

    def test_two_lessons_in_a_day_are_joined(self):
        self.add_slot(2)
        self.mark(student=self.anna, score=85)
        self.mark(student=self.anna, score=90, pair_number=2)

        cells = self.page().context["rows"][0]["cells"]
        text = [c["text"] for c in cells if c["text"]]

        self.assertEqual(text, ["85 90"])

    def test_typed_mark_has_the_type_colour(self):
        self.mark(student=self.anna, score=70, grade_type=code("exam"))

        response = self.page()
        cell = next(
            c for c in response.context["rows"][0]["cells"] if c["text"]
        )

        self.assertIn("--type-base", cell["mark"]["style"])
        self.assertContains(response, "is-typed")

    def test_totals_are_on_the_right(self):
        self.mark(student=self.anna, score=80, grade_type=code("regular"))
        self.mark(student=self.anna, score=60, pair_number=2,
                  grade_type=code("exam"))

        response = self.page()
        result = response.context["rows"][0]["result"]

        self.assertEqual((result["average"], result["final"]), (65.7, 66))
        self.assertContains(response, "Средний")
        self.assertContains(response, "student-incomplete")

    def test_credit_row_shows_the_credit(self):
        self.pair.grading = GRADING_CREDIT
        self.pair.save()
        self.mark(student=self.anna, kind=MARK_PASS, score=None)

        response = self.page()

        self.assertContains(response, 'colspan="2">Зачтено')

    def test_months_and_all_semester(self):
        context = self.page().context

        self.assertEqual(context["chosen"], "2026-10")
        self.assertEqual(context["previous"], "2026-09")
        self.assertEqual(context["spans"], [])

        every = self.page("?month=all").context

        self.assertEqual(len(every["columns"]), 16)
        self.assertEqual(len(every["spans"]), 4)

    def test_future_columns_are_marked(self):
        columns = self.page("?month=2026-11").context["columns"]

        self.assertTrue(all(c["is_future"] for c in columns))

    def test_cancelled_lesson_has_no_column(self):
        self.change("CANCEL")

        labels = [c["date_label"] for c in self.page().context["columns"]]

        self.assertNotIn("19.10", labels)

    def test_history_block_is_on_the_page(self):
        self.mark(student=self.anna, score=80)

        response = self.page()

        self.assertContains(response, "Итоги по семестрам")
        self.assertContains(response, "Средний за семестр")
        self.assertContains(response, "Средний за 1 курс")
        self.assertContains(response, "Средний за всё время")
        self.assertEqual(response.context["history"]["average"], 80.0)

    def test_history_hint_without_marks(self):
        self.assertContains(self.page(), "Оценок пока нет, поэтому и итогов нет")

    def test_history_survives_without_a_group(self):
        self.mark(student=self.anna, score=80)
        self.anna.profile.group = None
        self.anna.profile.save()

        response = self.page()

        self.assertContains(response, "не состоите в группе")
        self.assertContains(response, "Средний за всё время")

    def test_no_semesters_hint(self):
        Semester.objects.all().delete()

        self.assertContains(self.page(), "Семестры не заданы")


class OverallAccessTests(ResultsCase):
    def test_login_required(self):
        self.assertEqual(self.client.get(reverse("my_all")).status_code, 302)

    def test_admin_opens_a_students_page(self):
        response = self.open(
            self.admin, "student_all", {"user_id": self.anna.pk}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Яблокова")
        self.assertContains(
            response,
            reverse("student_pair", kwargs={
                "user_id": self.anna.pk, "pair_id": self.pair.pk,
            }),
        )

    def test_curator_opens_it(self):
        self.group.group_curator = self.other_teacher
        self.group.save()

        response = self.open(
            self.other_user, "student_all", {"user_id": self.anna.pk}
        )

        self.assertEqual(response.status_code, 200)

    def test_subject_teacher_who_is_not_a_curator_is_refused(self):
        response = self.open(
            self.teacher_user, "student_all", {"user_id": self.anna.pk}
        )

        self.assertEqual(response.status_code, 403)

    def test_classmate_and_stranger_are_refused(self):
        for user in (self.boris, self.stranger, self.other_user):
            with self.subTest(user=user.username):
                response = self.open(
                    user, "student_all", {"user_id": self.anna.pk}
                )

                self.assertEqual(response.status_code, 403)

    def test_not_a_student_goes_to_the_diary(self):
        response = self.open(self.admin, "my_all")

        self.assertRedirects(
            response, reverse("diary_home"), fetch_redirect_response=False
        )

    def test_button_on_the_cards_page(self):
        student = self.open(self.anna, "my_journal")
        teacher = self.open(
            self.teacher_user, "student_journal", {"user_id": self.anna.pk}
        )

        self.assertContains(student, reverse("my_all"))
        self.assertNotContains(
            teacher, reverse("student_all", kwargs={"user_id": self.anna.pk})
        )

    def test_back_goes_to_the_cards(self):
        response = self.open(self.anna, "my_all")

        self.assertEqual(response.context["nav_back_url"], reverse("my_journal"))
        self.assertEqual(response.context["nav_zone"], "diary")
