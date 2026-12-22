"""Журнал студента: карточки предметов и страница предмета (раунд 67)."""

from datetime import date

from django.test import SimpleTestCase
from django.urls import reverse

from schedule.context import zone_of
from schedule.models import GRADING_CREDIT, Day, Semester, Weekday

from .models import MARK_ABSENT, MARK_ILL, MARK_PASS, GradeType
from .student_journal import (
    ALL_MONTHS,
    SCOPE_ALL,
    SCOPE_OWN,
    current_semester,
    month_choices,
    view_scope,
)
from .tests import AFTER, LESSON, StudentDiaryBase, make_pair, today_is

START = date(2026, 9, 1)
END = date(2026, 12, 25)
MONDAYS = 16  # понедельники с 7 сентября по 21 декабря
PASSED = 8  # из них до 26 октября включительно


def code(value):
    return GradeType.objects.get(code=value)


class JournalCase(StudentDiaryBase):
    def setUp(self):
        Semester.objects.create(
            semester_number=1, start_date=START, end_date=END
        )

    def add_slot(self, number, pair=None):
        Day.objects.create(
            group=self.group, pair=pair or self.pair, pair_number=number,
            weekday=Weekday.objects.get(pk=1),
        )

    def open(self, user, name, kwargs=None, query="", today=AFTER):
        self.client.force_login(user)

        with today_is(today):
            return self.client.get(reverse(name, kwargs=kwargs) + query)

    def cards(self, user=None):
        response = self.open(user or self.anna, "my_journal")

        return response.context["cards"]

    def pair_page(self, query="", user=None, pair=None):
        return self.open(
            user or self.anna, "my_pair",
            {"pair_id": (pair or self.pair).pk}, query,
        )


class SemesterChoiceTests(JournalCase):
    def test_semester_with_today_wins(self):
        other = Semester.objects.create(
            semester_number=2, start_date=date(2027, 2, 1),
            end_date=date(2027, 6, 1),
        )

        self.assertEqual(current_semester(AFTER).start_date, START)
        self.assertEqual(current_semester(date(2027, 3, 1)), other)

    def test_between_semesters_takes_the_last_finished_one(self):
        Semester.objects.create(
            semester_number=2, start_date=date(2027, 2, 1),
            end_date=date(2027, 6, 1),
        )

        self.assertEqual(current_semester(date(2027, 1, 10)).semester_number, 1)

    def test_before_all_takes_the_first_upcoming_and_none_means_none(self):
        self.assertEqual(current_semester(date(2026, 1, 1)).semester_number, 1)
        self.assertIsNone(current_semester(AFTER, []))


class MonthChoiceTests(SimpleTestCase):
    LESSONS = (
        {"day": date(2026, 9, 7)},
        {"day": date(2026, 9, 14)},
        {"day": date(2026, 10, 5)},
        {"day": date(2026, 12, 7)},
    )

    def test_default_is_the_month_of_today(self):
        chosen, months, prev, nxt = month_choices(
            self.LESSONS, date(2026, 10, 20), ""
        )

        self.assertEqual(chosen, "2026-10")
        self.assertEqual(prev, "2026-09")
        self.assertEqual(nxt, "2026-12")
        self.assertEqual([m["count"] for m in months], [2, 1, 1])

    def test_today_outside_lessons_takes_the_last_past_month(self):
        self.assertEqual(
            month_choices(self.LESSONS, date(2026, 11, 20), "")[0], "2026-10"
        )

    def test_before_the_first_lesson_takes_the_first_month(self):
        self.assertEqual(
            month_choices(self.LESSONS, date(2026, 8, 1), "")[0], "2026-09"
        )

    def test_requested_month_and_garbage(self):
        self.assertEqual(
            month_choices(self.LESSONS, date(2026, 10, 20), "2026-12")[0],
            "2026-12",
        )
        self.assertEqual(
            month_choices(self.LESSONS, date(2026, 10, 20), "ерунда")[0],
            "2026-10",
        )
        self.assertEqual(
            month_choices(self.LESSONS, date(2026, 10, 20), "2027-01")[0],
            "2026-10",
        )

    def test_all_months_has_no_arrows(self):
        chosen, _, prev, nxt = month_choices(
            self.LESSONS, date(2026, 10, 20), ALL_MONTHS
        )

        self.assertEqual((chosen, prev, nxt), (ALL_MONTHS, None, None))

    def test_no_lessons_gives_all_months(self):
        self.assertEqual(month_choices([], date(2026, 10, 1), "")[0], ALL_MONTHS)


class AccessTests(JournalCase):
    def test_login_required(self):
        response = self.client.get(reverse("my_journal"))

        self.assertRedirects(
            response, f"{reverse('login')}?next={reverse('my_journal')}"
        )

    def test_scopes(self):
        self.assertEqual(view_scope(self.anna, self.anna), SCOPE_ALL)
        self.assertEqual(view_scope(self.admin, self.anna), SCOPE_ALL)
        self.assertEqual(view_scope(self.teacher_user, self.anna), SCOPE_OWN)
        self.assertIsNone(view_scope(self.other_user, self.anna))
        self.assertIsNone(view_scope(self.boris, self.anna))
        self.assertIsNone(view_scope(self.stranger, self.anna))

    def test_curator_sees_everything(self):
        self.group.group_curator = self.other_teacher
        self.group.save()

        self.assertEqual(view_scope(self.other_user, self.anna), SCOPE_ALL)

    def test_student_cannot_open_a_classmate(self):
        response = self.open(
            self.boris, "student_journal", {"user_id": self.anna.pk}
        )

        self.assertEqual(response.status_code, 403)

    def test_teacher_of_another_group_cannot_open(self):
        response = self.open(
            self.other_user, "student_journal", {"user_id": self.anna.pk}
        )

        self.assertEqual(response.status_code, 403)

    def test_admin_and_teacher_open_a_student(self):
        for user in (self.admin, self.teacher_user):
            with self.subTest(user=user.username):
                response = self.open(
                    user, "student_journal", {"user_id": self.anna.pk}
                )

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "Яблокова")

    def test_not_a_student_is_404(self):
        response = self.open(
            self.admin, "student_journal", {"user_id": self.teacher_user.pk}
        )

        self.assertEqual(response.status_code, 404)

    def test_own_page_of_a_non_student_goes_to_the_diary(self):
        response = self.open(self.admin, "my_journal")

        self.assertRedirects(
            response, reverse("diary_home"), fetch_redirect_response=False
        )

    def test_pair_page_of_a_classmate_is_forbidden(self):
        response = self.open(
            self.boris, "student_pair",
            {"user_id": self.anna.pk, "pair_id": self.pair.pk},
        )

        self.assertEqual(response.status_code, 403)

    def test_teacher_sees_only_his_own_subjects(self):
        physics = make_pair(self.group, self.other_teacher, "Физика")
        self.add_slot(2, physics)
        kwargs = {"user_id": self.anna.pk}

        mine = self.open(self.teacher_user, "student_journal", kwargs)
        theirs = self.open(self.other_user, "student_journal", kwargs)
        admin = self.open(self.admin, "student_journal", kwargs)

        self.assertEqual([c["name"] for c in mine.context["cards"]], ["Математика"])
        self.assertEqual([c["name"] for c in theirs.context["cards"]], ["Физика"])
        self.assertEqual(len(admin.context["cards"]), 2)
        self.assertContains(mine, "только ваши предметы")

    def test_teacher_cannot_open_somebody_elses_subject(self):
        physics = make_pair(self.group, self.other_teacher, "Физика")
        self.add_slot(2, physics)

        response = self.open(
            self.teacher_user, "student_pair",
            {"user_id": self.anna.pk, "pair_id": physics.pk},
        )

        self.assertEqual(response.status_code, 404)


class CardTests(JournalCase):
    def test_card_has_subject_teacher_and_progress(self):
        card = self.cards()[0]

        self.assertEqual(card["name"], "Математика")
        self.assertEqual(card["teacher"], "Иванов И. И.")
        self.assertEqual(card["result"]["held"], MONDAYS)
        self.assertEqual(card["result"]["passed"], PASSED)
        self.assertIsNone(card["result"]["average"])
        self.assertEqual(card["url"], reverse(
            "my_pair", kwargs={"pair_id": self.pair.pk}
        ))

    def test_cards_are_alphabetical(self):
        self.add_slot(2, make_pair(self.group, self.teacher, "Английский"))
        self.add_slot(3, make_pair(self.group, self.teacher, "физика"))

        self.assertEqual(
            [c["name"] for c in self.cards()],
            ["Английский", "Математика", "физика"],
        )

    def test_average_is_weighted_like_in_the_diary(self):
        self.add_slot(2)
        self.mark(student=self.anna, score=80, grade_type=code("regular"))
        self.mark(student=self.anna, score=60, pair_number=2,
                  grade_type=code("exam"))

        result = self.cards()[0]["result"]

        self.assertEqual(result["average"], 65.7)
        self.assertEqual(result["final"], 66)
        self.assertIn("Контрольная", result["missing"])

    def test_page_shows_the_star_for_an_incomplete_formula(self):
        self.mark(student=self.anna, score=80, grade_type=code("exam"))

        response = self.open(self.anna, "my_journal")

        self.assertContains(response, "student-incomplete")
        self.assertContains(response, "Нет оценок по типам:")
        self.assertContains(response, "Математика")

    def test_absent_and_ill_are_counted_not_averaged(self):
        self.add_slot(2)
        self.mark(student=self.anna, kind=MARK_ABSENT, score=None)
        self.mark(student=self.anna, kind=MARK_ILL, score=None, pair_number=2)

        result = self.cards()[0]["result"]

        self.assertEqual((result["absent"], result["ill"]), (1, 1))
        self.assertIsNone(result["average"])

    def test_only_own_marks_count(self):
        self.mark(student=self.boris, score=95)

        self.assertIsNone(self.cards()[0]["result"]["average"])

    def test_cancelled_lesson_is_not_counted(self):
        self.mark(student=self.anna, score=90)
        self.change("CANCEL")

        result = self.cards()[0]["result"]

        self.assertEqual(result["held"], MONDAYS - 1)
        self.assertIsNone(result["average"])

    def test_credit_subject_shows_the_credit_not_the_average(self):
        self.pair.grading = GRADING_CREDIT
        self.pair.save()
        self.mark(student=self.anna, kind=MARK_PASS, score=None)

        response = self.open(self.anna, "my_journal")
        card = response.context["cards"][0]

        self.assertTrue(card["credit"])
        self.assertEqual(card["result"]["credit"], MARK_PASS)
        self.assertContains(response, "Зачтено")
        self.assertContains(response, "Зачётный предмет")

    def test_credit_without_a_mark_says_so(self):
        self.pair.grading = GRADING_CREDIT
        self.pair.save()

        self.assertContains(
            self.open(self.anna, "my_journal"), "Зачёта пока нет"
        )

    def test_substitute_teacher_is_listed(self):
        self.change("REPLACE", new_teacher=self.other_teacher)

        card = self.cards()[0]

        self.assertEqual(
            card["substitutes"], [(self.other_teacher.pk, "Петров П. П.")]
        )

    def test_only_the_current_semester(self):
        Semester.objects.create(
            semester_number=2, start_date=date(2027, 2, 1),
            end_date=date(2027, 6, 1),
        )

        with_today = self.open(self.anna, "my_journal", today=date(2027, 3, 1))

        # Понедельники с 1 февраля по 31 мая
        self.assertEqual(with_today.context["cards"][0]["result"]["held"], 18)
        self.assertContains(with_today, "2 семестр")

    def test_no_semesters_and_no_group_have_hints(self):
        Semester.objects.all().delete()

        self.assertContains(
            self.open(self.anna, "my_journal"), "Семестры не заданы"
        )
        self.assertContains(
            self.open(self.stranger, "my_journal"), "Семестры не заданы"
        )

    def test_student_without_a_group(self):
        self.anna.profile.group = None
        self.anna.profile.save()

        self.assertContains(
            self.open(self.anna, "my_journal"), "не состоите в группе"
        )

    def test_admin_sees_a_students_cards_with_his_name(self):
        response = self.open(
            self.admin, "student_journal", {"user_id": self.anna.pk}
        )

        self.assertContains(response, "Яблокова")
        self.assertContains(
            response,
            reverse("student_pair", kwargs={
                "user_id": self.anna.pk, "pair_id": self.pair.pk,
            }),
        )


class PairPageTests(JournalCase):
    def test_default_month_is_the_current_one(self):
        columns = self.pair_page().context["columns"]

        self.assertEqual(
            [c["date_label"] for c in columns],
            ["05.10", "12.10", "19.10", "26.10"],
        )

    def test_marks_land_under_their_dates(self):
        self.mark(student=self.anna, score=85)
        self.mark(student=self.anna, kind=MARK_ABSENT, score=None,
                  lesson_date=date(2026, 10, 12))

        marks = {
            c["date_label"]: c["mark"]
            for c in self.pair_page().context["columns"]
        }

        self.assertEqual(marks["19.10"]["text"], "85")
        self.assertEqual(marks["12.10"]["text"], "Н")
        self.assertIsNone(marks["05.10"])

    def test_type_strip_has_the_type_colour_only_for_typed_marks(self):
        self.add_slot(2)
        self.mark(student=self.anna, score=70, grade_type=code("exam"))
        self.mark(student=self.anna, kind=MARK_ABSENT, score=None,
                  pair_number=2)

        response = self.pair_page()
        columns = response.context["columns"]

        typed = next(c for c in columns if c["date_label"] == "19.10")
        # Два занятия в день: колонок по дате две, у «Н» цвета нет
        self.assertIn("--type-base", typed["mark"]["style"])
        self.assertIn("Экзамен", typed["mark"]["title"])
        self.assertContains(response, 'class="sj-strip" style="--type-base')

        absent = [c for c in columns if c["mark"] and c["mark"]["kind"] == "absent"]

        self.assertEqual(absent[0]["mark"]["style"], "")

    def test_two_lessons_a_day_show_the_pair_number(self):
        self.add_slot(2)

        columns = self.pair_page().context["columns"]

        self.assertEqual(len(columns), 8)
        self.assertTrue(all(c["show_number"] for c in columns))

    def test_single_lesson_a_day_hides_the_number(self):
        self.assertFalse(
            any(c["show_number"] for c in self.pair_page().context["columns"])
        )

    def test_arrows_lead_to_the_neighbour_months(self):
        context = self.pair_page().context

        self.assertEqual(context["previous"], "2026-09")
        self.assertEqual(context["following"], "2026-11")
        self.assertTrue(context["previous_url"].endswith("?month=2026-09"))

        september = self.pair_page("?month=2026-09").context

        self.assertIsNone(september["previous"])
        self.assertEqual(september["previous_url"], "")

    def test_future_months_are_available_and_marked(self):
        columns = self.pair_page("?month=2026-11").context["columns"]

        self.assertEqual(len(columns), 5)
        self.assertTrue(all(c["is_future"] for c in columns))

    def test_today_is_marked(self):
        today = [
            c for c in self.pair_page().context["columns"] if c["is_today"]
        ]

        self.assertEqual([c["date_label"] for c in today], ["26.10"])

    def test_whole_semester_has_month_headers(self):
        context = self.pair_page("?month=all").context

        self.assertEqual(len(context["columns"]), MONDAYS)
        self.assertEqual(
            [(s["label"], s["count"]) for s in context["spans"]],
            [("Сентябрь 2026", 4), ("Октябрь 2026", 4),
             ("Ноябрь 2026", 5), ("Декабрь 2026", 3)],
        )
        self.assertIsNone(context["previous"])

    def test_single_month_has_no_month_headers(self):
        self.assertEqual(self.pair_page().context["spans"], [])

    def test_unknown_month_falls_back_to_the_current_one(self):
        for query in ("?month=хлам", "?month=2030-01", "?month="):
            with self.subTest(query=query):
                self.assertEqual(
                    self.pair_page(query).context["chosen"], "2026-10"
                )

    def test_summary_covers_the_whole_semester_not_the_month(self):
        self.mark(student=self.anna, score=90, lesson_date=date(2026, 9, 7))
        self.mark(student=self.anna, score=70)

        result = self.pair_page("?month=2026-11").context["result"]

        self.assertEqual(result["average"], 80.0)
        self.assertEqual(result["scores"], 2)

    def test_cancelled_lesson_has_no_column(self):
        self.change("CANCEL")

        labels = [
            c["date_label"] for c in self.pair_page().context["columns"]
        ]

        self.assertNotIn("19.10", labels)

    def test_description_teacher_and_credit_are_shown(self):
        self.pair.description = "Алгебра и начала анализа"
        self.pair.grading = GRADING_CREDIT
        self.pair.save()
        self.mark(student=self.anna, kind=MARK_PASS, score=None)

        response = self.pair_page()

        self.assertContains(response, "Алгебра и начала анализа")
        self.assertContains(response, "Иванов")
        self.assertContains(response, "зачётный предмет")
        self.assertContains(response, ">З</td>")
        self.assertEqual(response.context["result"]["credit"], MARK_PASS)

    def test_unknown_or_foreign_subject_is_404(self):
        other_group = self.stranger.profile.group
        foreign = make_pair(other_group, self.teacher, "Чужая")

        self.assertEqual(self.pair_page(pair=foreign).status_code, 404)
        self.assertEqual(
            self.open(self.anna, "my_pair", {"pair_id": 999999}).status_code,
            404,
        )

    def test_pair_page_links_back_to_the_journal(self):
        self.assertContains(self.pair_page(), reverse("my_journal"))

    def test_marks_of_other_semesters_are_not_shown(self):
        self.mark(student=self.anna, score=60, lesson_date=date(2026, 8, 24))

        self.assertIsNone(self.pair_page().context["result"]["average"])


class NavigationTests(JournalCase):
    def test_student_menu_has_the_journal_link(self):
        response = self.open(self.anna, "diary_home")

        self.assertContains(response, f'href="{reverse("my_journal")}"')

    def test_staff_menu_has_no_student_journal_link(self):
        for user in (self.admin, self.teacher_user):
            with self.subTest(user=user.username):
                response = self.open(user, "diary_home")

                self.assertNotContains(
                    response, f'href="{reverse("my_journal")}"'
                )

    def test_pages_belong_to_the_diary_zone(self):
        for name in ("my_journal", "my_pair", "student_journal", "student_pair"):
            with self.subTest(name=name):
                self.assertEqual(zone_of(name)[0], "diary")

    def test_back_goes_up_one_level(self):
        pair = self.pair_page()
        journal = self.open(self.anna, "my_journal")

        self.assertEqual(pair.context["nav_back_url"], reverse("my_journal"))
        self.assertEqual(journal.context["nav_back_url"], reverse("diary_home"))

    def test_student_card_links_to_the_journal(self):
        response = self.open(
            self.admin, "student_card", {"user_id": self.anna.pk}
        )

        self.assertContains(
            response, reverse("student_journal", kwargs={"user_id": self.anna.pk})
        )

    def test_group_table_links_to_the_student_journal(self):
        self.client.force_login(self.admin)

        with today_is(LESSON):
            response = self.client.get(
                reverse("diary_group", kwargs={"group_id": self.group.pk})
            )

        self.assertContains(response, "diary-student-journal")
