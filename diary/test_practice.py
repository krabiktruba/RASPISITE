"""Практика: данные, правила, страницы (раунд 75)."""

from datetime import date

from django.contrib.messages import get_messages
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase
from django.urls import reverse

from schedule.context import zone_of
from schedule.models import (
    NOTE_KIND_CHOICES,
    NOTE_PRACTICE,
    PERIOD_HIDES,
    PERIOD_NONE,
    Calendar,
    Notification,
    Period,
    Practice,
    PracticeAssignment,
)
from schedule.practice import (
    assignment_rows,
    check_practice,
    clean_text,
    group_students,
    notify_assignments,
    save_assignments,
    state_of,
    uncovered_days,
    visible_practices,
    visible_rows,
)

from .tests import LessonBase, today_is

TODAY = date(2026, 10, 12)
START = date(2026, 11, 2)   # понедельник
END = date(2026, 11, 13)    # пятница второй недели


class PracticeBase(LessonBase):
    def practice(self, **kw):
        values = {
            "group": self.group, "name": "Производственная практика",
            "start_date": START, "end_date": END,
            "supervisor": self.teacher,
        }
        values.update(kw)

        return Practice.objects.create(**values)

    def period(self, start=START, end=END, effect=PERIOD_HIDES, groups=None):
        period = Period.objects.create(
            name="Практика", start_date=start, end_date=end, effect=effect,
            for_all_groups=groups is None,
        )

        if groups:
            period.groups.set(groups)

        return period

    def assign(self, practice, student, **kw):
        return PracticeAssignment.objects.create(
            practice=practice, student=student, **kw
        )


class TextTests(SimpleTestCase):
    def test_clean_text(self):
        self.assertEqual(clean_text("  ООО   «Ромашка» \n"), "ООО «Ромашка»")
        self.assertEqual(clean_text(None), "")


class ModelTests(PracticeBase):
    def test_defaults_and_str(self):
        practice = self.practice()

        self.assertEqual(practice.note, "")
        self.assertIn("Производственная практика", str(practice))

    def test_end_before_start_is_refused_by_the_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.practice(start_date=END, end_date=START)

    def test_a_student_once_per_practice(self):
        practice = self.practice()
        self.assign(practice, self.anna)

        with self.assertRaises(IntegrityError), transaction.atomic():
            self.assign(practice, self.anna)

    def test_personal_dates_order(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.assign(
                self.practice(), self.anna, start_date=END, end_date=START
            )

    def test_one_personal_date_is_fine(self):
        self.assign(self.practice(), self.anna, start_date=START)

    def test_effective_values(self):
        practice = self.practice()
        plain = self.assign(practice, self.anna)

        self.assertEqual(plain.effective_supervisor, self.teacher)
        self.assertEqual(plain.effective_start, START)
        self.assertEqual(plain.effective_end, END)

        own = self.assign(
            practice, self.boris, supervisor=self.other_teacher,
            start_date=date(2026, 11, 3), end_date=date(2026, 11, 10),
        )

        self.assertEqual(own.effective_supervisor, self.other_teacher)
        self.assertEqual(own.effective_start, date(2026, 11, 3))
        self.assertEqual(own.effective_end, date(2026, 11, 10))

    def test_deleting_the_group_removes_everything(self):
        self.assign(self.practice(), self.anna)
        self.group.delete()

        self.assertFalse(Practice.objects.exists())
        self.assertFalse(PracticeAssignment.objects.exists())

    def test_deleting_a_teacher_keeps_the_practice(self):
        practice = self.practice(supervisor=self.other_teacher)
        self.other_teacher.delete()
        practice.refresh_from_db()

        self.assertIsNone(practice.supervisor)

    def test_the_notification_kind(self):
        self.assertIn(NOTE_PRACTICE, [value for value, _ in NOTE_KIND_CHOICES])
        Notification.objects.create(
            user=self.anna, kind=NOTE_PRACTICE, title="x"
        )

    def test_ordering(self):
        late = self.practice(
            name="Поздняя", start_date=date(2026, 12, 1), end_date=date(2026, 12, 5)
        )
        early = self.practice()

        self.assertEqual(list(Practice.objects.all()), [late, early])


class CheckTests(PracticeBase):
    def check(self, **kw):
        values = {
            "group": self.group, "name": "Практика", "start": START, "end": END,
        }
        values.update(kw)

        return check_practice(
            values["group"], values["name"], values["start"], values["end"],
            exclude=values.get("exclude"),
        )

    def test_good(self):
        self.period()

        self.assertEqual(self.check(), ([], []))

    def test_name(self):
        self.period()

        self.assertTrue(self.check(name="")[0])
        self.assertTrue(self.check(name="я" * 121)[0])
        self.assertEqual(self.check(name="я" * 120)[0], [])

    def test_dates(self):
        self.assertTrue(self.check(start=None)[0])
        self.assertTrue(self.check(end=None)[0])
        self.assertTrue(self.check(start=END, end=START)[0])
        self.assertTrue(self.check(end=date(2028, 1, 1))[0])

    def test_overlap_is_an_error_with_the_name(self):
        self.practice(name="Учебная практика")
        errors, _ = self.check(start=date(2026, 11, 10), end=date(2026, 11, 20))

        self.assertEqual(len(errors), 1)
        self.assertIn("Учебная практика", errors[0])

    def test_touching_border_counts_as_overlap(self):
        self.practice()

        self.assertTrue(self.check(start=END, end=date(2026, 11, 20))[0])
        self.assertEqual(
            self.check(start=date(2026, 11, 14), end=date(2026, 11, 20))[0], []
        )

    def test_other_groups_do_not_clash(self):
        self.practice(group=self.other_group())

        self.assertEqual(self.check()[0], [])

    def test_editing_does_not_clash_with_itself(self):
        practice = self.practice()

        self.assertEqual(self.check(exclude=practice.pk)[0], [])

    def other_group(self):
        from schedule.models import Group

        return Group.objects.create(
            group_tag=self.faculty,
            group_name="В-03", group_course=self.group.group_course,
            shift=self.group.shift,
        )

    def test_warning_without_a_period(self):
        errors, warnings = self.check()

        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        # Шесть учебных дней недели (с субботой) × 2 недели без воскресенья
        self.assertIn("11 дн.", warnings[0])
        self.assertIn("02.11.2026", warnings[0])

    def test_a_period_removes_the_warning(self):
        self.period()

        self.assertEqual(self.check()[1], [])

    def test_a_partial_period_counts_the_rest(self):
        self.period(end=date(2026, 11, 6))

        # Остались суббота 7 ноября и пять дней второй недели
        self.assertIn("6 дн.", self.check()[1][0])

    def test_a_period_of_another_group_does_not_help(self):
        self.period(groups=[self.other_group()])

        self.assertTrue(self.check()[1])

    def test_a_period_of_this_group_helps(self):
        self.period(groups=[self.group])

        self.assertEqual(self.check()[1], [])

    def test_a_colour_only_period_does_not_hide(self):
        self.period(effect=PERIOD_NONE)

        self.assertTrue(self.check()[1])

    def test_sundays_and_holidays_are_not_counted(self):
        Calendar.objects.create(date=date(2026, 11, 4), weekday=3, is_holiday=True)
        days = uncovered_days(self.group, START, date(2026, 11, 8))

        self.assertEqual(
            days,
            [date(2026, 11, 2), date(2026, 11, 3), date(2026, 11, 5),
             date(2026, 11, 6), date(2026, 11, 7)],
        )

    def test_a_reversed_range_has_no_days(self):
        self.assertEqual(uncovered_days(self.group, END, START), [])


class RowTests(PracticeBase):
    def test_all_students_by_alphabet(self):
        rows = assignment_rows(self.practice())

        self.assertEqual(
            [row["id"] for row in rows],
            [self.boris.pk, self.vera.pk, self.anna.pk],
        )
        self.assertFalse(any(row["filled"] for row in rows))

    def test_group_students(self):
        names = [name for _user, name in group_students(self.group)]

        self.assertIn("Борисов", names[0])

    def test_a_row_with_data(self):
        practice = self.practice()
        self.assign(
            practice, self.anna, company="ООО «Ромашка»", address="ул. Мира, 1",
            boss="Сидоров С. С.", boss_post="директор",
        )
        row = {r["id"]: r for r in assignment_rows(practice)}[self.anna.pk]

        self.assertTrue(row["filled"])
        self.assertEqual(row["company"], "ООО «Ромашка»")
        self.assertEqual(row["boss_post"], "директор")
        self.assertEqual(row["supervisor"], self.teacher)
        self.assertFalse(row["supervisor_own"])
        self.assertEqual(row["start_date"], START)

    def test_a_personal_supervisor_and_dates(self):
        practice = self.practice()
        self.assign(
            practice, self.anna, supervisor=self.other_teacher,
            start_date=date(2026, 11, 5), end_date=date(2026, 11, 9),
        )
        row = {r["id"]: r for r in assignment_rows(practice)}[self.anna.pk]

        self.assertEqual(row["supervisor"], self.other_teacher)
        self.assertTrue(row["supervisor_own"])
        self.assertEqual(row["teacher_id"], self.other_teacher.pk)
        self.assertEqual(row["start"], "2026-11-05")
        self.assertEqual(row["end_date"], date(2026, 11, 9))

    def test_a_student_who_left_the_group_goes_last(self):
        practice = self.practice()
        self.assign(practice, self.stranger, company="ПАО «Завод»")
        rows = assignment_rows(practice)

        self.assertEqual(rows[-1]["id"], self.stranger.pk)
        self.assertTrue(rows[-1]["outside"])
        self.assertFalse(any(row["outside"] for row in rows[:-1]))

    def test_no_supervisor_at_all(self):
        practice = self.practice(supervisor=None)
        row = assignment_rows(practice)[0]

        self.assertIsNone(row["supervisor"])
        self.assertIsNone(row["supervisor_id"])


class SaveTests(PracticeBase):
    def save(self, practice, **fields):
        return save_assignments(practice, fields)

    def test_creating(self):
        practice = self.practice()
        changed, errors, notices = self.save(practice, **{
            f"company_{self.anna.pk}": "  ООО   «Ромашка» ",
            f"address_{self.anna.pk}": "ул. Мира, 1",
            f"boss_{self.anna.pk}": "Сидоров С. С.",
            f"boss_post_{self.anna.pk}": "директор",
            f"teacher_{self.anna.pk}": str(self.other_teacher.pk),
            f"start_{self.anna.pk}": "2026-11-03",
            f"end_{self.anna.pk}": "2026-11-12",
            f"note_{self.anna.pk}": "с зачёткой",
        })
        item = PracticeAssignment.objects.get()

        self.assertEqual((changed, errors), (1, []))
        self.assertEqual(len(notices), 1)
        self.assertEqual(item.student, self.anna)
        self.assertEqual(item.company, "ООО «Ромашка»")
        self.assertEqual(item.supervisor, self.other_teacher)
        self.assertEqual(item.start_date, date(2026, 11, 3))
        self.assertEqual(item.end_date, date(2026, 11, 12))
        self.assertEqual(item.note, "с зачёткой")

    def test_updating(self):
        practice = self.practice()
        self.assign(practice, self.anna, company="Старое")

        self.assertEqual(
            self.save(practice, **{f"company_{self.anna.pk}": "Новое"})[:2],
            (1, []),
        )
        self.assertEqual(PracticeAssignment.objects.get().company, "Новое")

    def test_the_same_data_changes_nothing(self):
        practice = self.practice()
        self.assign(practice, self.anna, company="ООО")

        self.assertEqual(
            self.save(practice, **{f"company_{self.anna.pk}": "ООО"}),
            (0, [], []),
        )

    def test_an_empty_row_deletes_the_record(self):
        practice = self.practice()
        self.assign(practice, self.anna, company="ООО", boss="Сидоров")

        self.assertEqual(
            self.save(practice, **{
                f"company_{self.anna.pk}": "", f"boss_{self.anna.pk}": "",
            })[:2],
            (1, []),
        )
        self.assertFalse(PracticeAssignment.objects.exists())

    def test_an_empty_row_without_a_record_creates_nothing(self):
        practice = self.practice()

        self.assertEqual(
            self.save(practice, **{f"company_{self.anna.pk}": ""}), (0, [], [])
        )
        self.assertFalse(PracticeAssignment.objects.exists())

    def test_a_row_not_in_the_form_is_untouched(self):
        practice = self.practice()
        self.assign(practice, self.boris, company="ООО")
        self.save(practice, **{f"company_{self.anna.pk}": "ПАО"})

        self.assertEqual(
            PracticeAssignment.objects.get(student=self.boris).company, "ООО"
        )

    def test_a_personal_supervisor_alone_is_a_record(self):
        practice = self.practice()
        self.save(practice, **{
            f"company_{self.anna.pk}": "",
            f"teacher_{self.anna.pk}": str(self.other_teacher.pk),
        })

        self.assertEqual(
            PracticeAssignment.objects.get().supervisor, self.other_teacher
        )

    def test_errors_save_nothing(self):
        practice = self.practice()

        for field, value in (
            ("company", "я" * 201), ("address", "я" * 201),
            ("boss", "я" * 151), ("boss_post", "я" * 101), ("note", "я" * 301),
            ("teacher", "99999"), ("teacher", "abc"),
            ("start", "не дата"), ("end", "2026-13-40"),
            ("start", "2026-10-31"), ("end", "2026-11-14"),
        ):
            with self.subTest(field=field, value=value):
                changed, errors, notices = self.save(practice, **{
                    f"company_{self.boris.pk}": "ООО",
                    f"company_{self.anna.pk}": "ПАО",
                    f"{field}_{self.anna.pk}": value,
                })

                self.assertEqual(changed, 0)
                self.assertEqual(notices, [])
                self.assertEqual(len(errors), 1)
                self.assertIn("Яблокова", errors[0])
                self.assertFalse(PracticeAssignment.objects.exists())

    def test_the_end_before_the_start(self):
        practice = self.practice()
        errors = self.save(practice, **{
            f"company_{self.anna.pk}": "ООО",
            f"start_{self.anna.pk}": "2026-11-10",
            f"end_{self.anna.pk}": "2026-11-05",
        })[1]

        self.assertTrue(any("Конец раньше начала" in text for text in errors))

    def test_personal_dates_on_the_borders_are_fine(self):
        practice = self.practice()

        self.assertEqual(
            self.save(practice, **{
                f"company_{self.anna.pk}": "ООО",
                f"start_{self.anna.pk}": START.isoformat(),
                f"end_{self.anna.pk}": END.isoformat(),
            })[:2],
            (1, []),
        )

    def test_the_student_of_another_group_is_ignored(self):
        practice = self.practice()

        self.assertEqual(
            self.save(practice, **{f"company_{self.stranger.pk}": "ООО"}),
            (0, [], []),
        )


class NotifyTests(PracticeBase):
    def run_save(self, practice, **fields):
        changed, errors, notices = save_assignments(practice, fields)

        self.assertEqual(errors, [])

        return notify_assignments(practice, notices)

    def test_the_student_and_the_teacher_are_told(self):
        practice = self.practice()
        sent = self.run_save(practice, **{
            f"company_{self.anna.pk}": "ООО «Ромашка»",
        })
        student = Notification.objects.get(user=self.anna)
        teacher = Notification.objects.get(user=self.teacher_user)

        self.assertEqual(sent, 2)
        self.assertEqual(student.kind, NOTE_PRACTICE)
        self.assertIn("ООО «Ромашка»", student.text)
        self.assertIn("02.11.2026", student.text)
        self.assertIn("Яблокова", teacher.text)
        self.assertTrue(student.url.endswith(f"/practice/{practice.pk}/"))

    def test_a_personal_supervisor_is_told_instead_of_the_default_one(self):
        practice = self.practice()
        self.run_save(practice, **{
            f"company_{self.anna.pk}": "ООО",
            f"teacher_{self.anna.pk}": str(self.other_teacher.pk),
        })

        self.assertTrue(Notification.objects.filter(user=self.other_user).exists())
        self.assertFalse(Notification.objects.filter(user=self.teacher_user).exists())

    def test_nothing_is_repeated_when_only_the_note_changes(self):
        practice = self.practice()
        self.run_save(practice, **{f"company_{self.anna.pk}": "ООО"})
        before = Notification.objects.count()
        sent = self.run_save(practice, **{
            f"company_{self.anna.pk}": "ООО", f"note_{self.anna.pk}": "x",
        })

        self.assertEqual(sent, 0)
        self.assertEqual(Notification.objects.count(), before)

    def test_a_new_company_is_told_again(self):
        practice = self.practice()
        self.run_save(practice, **{f"company_{self.anna.pk}": "ООО"})
        self.run_save(practice, **{f"company_{self.anna.pk}": "ПАО"})

        self.assertEqual(
            Notification.objects.filter(user=self.anna, text__contains="ПАО").count(),
            1,
        )

    def test_a_new_supervisor_is_told(self):
        practice = self.practice()
        self.run_save(practice, **{f"company_{self.anna.pk}": "ООО"})
        self.run_save(practice, **{
            f"company_{self.anna.pk}": "ООО",
            f"teacher_{self.anna.pk}": str(self.other_teacher.pk),
        })

        self.assertEqual(
            Notification.objects.filter(user=self.other_user).count(), 1
        )

    def test_no_supervisor_no_teacher_message(self):
        practice = self.practice(supervisor=None)
        sent = self.run_save(practice, **{f"company_{self.anna.pk}": "ООО"})

        self.assertEqual(sent, 1)


class VisibilityTests(PracticeBase):
    def setUp(self):
        self.practice_obj = self.practice()

    def test_admin_sees_all(self):
        self.assertEqual(list(visible_practices(self.admin)), [self.practice_obj])

    def test_the_supervisor_sees_the_practice(self):
        self.assertEqual(
            list(visible_practices(self.teacher_user)), [self.practice_obj]
        )

    def test_a_teacher_with_one_student_sees_the_practice(self):
        self.assign(self.practice_obj, self.anna, supervisor=self.other_teacher)

        self.assertEqual(
            list(visible_practices(self.other_user)), [self.practice_obj]
        )

    def test_an_unrelated_teacher_sees_nothing(self):
        self.assertEqual(list(visible_practices(self.other_user)), [])

    def test_students_see_their_group_only(self):
        self.assertEqual(list(visible_practices(self.anna)), [self.practice_obj])
        self.assertEqual(list(visible_practices(self.stranger)), [])

    def test_no_duplicates_for_a_teacher_with_many_students(self):
        for student in (self.anna, self.boris):
            self.assign(self.practice_obj, student, supervisor=self.other_teacher)

        self.assertEqual(len(visible_practices(self.other_user)), 1)

    def test_rows(self):
        self.assign(self.practice_obj, self.anna, supervisor=self.other_teacher)
        rows = assignment_rows(self.practice_obj)

        self.assertEqual(len(visible_rows(self.admin, rows)), 3)
        self.assertEqual(
            [r["id"] for r in visible_rows(self.other_user, rows)], [self.anna.pk]
        )
        self.assertEqual(
            {r["id"] for r in visible_rows(self.teacher_user, rows)},
            {self.boris.pk, self.vera.pk},
        )
        self.assertEqual(
            [r["id"] for r in visible_rows(self.boris, rows)], [self.boris.pk]
        )

    def test_state(self):
        self.assertEqual(state_of(self.practice_obj, date(2026, 10, 1)), "soon")
        self.assertEqual(state_of(self.practice_obj, START), "now")
        self.assertEqual(state_of(self.practice_obj, END), "now")
        self.assertEqual(state_of(self.practice_obj, date(2026, 11, 14)), "past")


class PagesBase(PracticeBase):
    def get(self, url, user=None):
        if user is not None:
            self.client.force_login(user)

        with today_is(TODAY):
            return self.client.get(url)

    def post(self, url, data, user=None):
        self.client.force_login(user or self.admin)

        with today_is(TODAY):
            return self.client.post(url, data)

    def texts(self, response):
        return [str(item) for item in get_messages(response.wsgi_request)]


class HomeTests(PagesBase):
    def test_guest_is_sent_to_login(self):
        self.assertEqual(self.client.get(reverse("practice_home")).status_code, 302)

    def test_sections_and_counts(self):
        soon = self.practice()
        done = self.practice(
            name="Учебная", start_date=date(2026, 9, 7), end_date=date(2026, 9, 18)
        )
        self.assign(soon, self.anna, company="ООО")
        self.assign(soon, self.boris)
        response = self.get(reverse("practice_home"), self.admin)
        sections = {s["key"]: s["items"] for s in response.context["sections"]}

        self.assertEqual(response.status_code, 200)
        self.assertEqual([i["practice"] for i in sections["soon"]], [soon])
        self.assertEqual([i["practice"] for i in sections["past"]], [done])
        self.assertEqual(sections["now"], [])
        self.assertEqual(sections["soon"][0]["filled"], 1)
        self.assertEqual(sections["soon"][0]["students"], 3)
        self.assertContains(response, "1 из 3")
        self.assertContains(response, "Предстоит")

    def test_a_current_practice(self):
        self.practice(start_date=date(2026, 10, 5), end_date=date(2026, 10, 16))
        response = self.get(reverse("practice_home"), self.admin)
        sections = {s["key"]: s["items"] for s in response.context["sections"]}

        self.assertEqual(len(sections["now"]), 1)
        self.assertContains(response, "Идёт сейчас")

    def test_the_empty_page(self):
        response = self.get(reverse("practice_home"), self.admin)

        self.assertContains(response, "Практик пока нет")
        self.assertContains(response, reverse("practice_new"))

    def test_a_student_sees_the_group_and_no_admin_buttons(self):
        self.practice()
        response = self.get(reverse("practice_home"), self.anna)

        self.assertContains(response, "Производственная практика")
        self.assertNotContains(response, reverse("practice_new"))
        self.assertNotContains(response, "Предприятия</th>")

    def test_a_stranger_sees_none(self):
        self.practice()
        response = self.get(reverse("practice_home"), self.stranger)

        self.assertEqual(response.context["total"], 0)
        self.assertContains(response, "нет практики")

    def test_the_menu_link_and_zone(self):
        response = self.get(reverse("practice_home"), self.anna)

        self.assertContains(response, f'href="{reverse("practice_home")}"')
        self.assertEqual(zone_of("practice_home"), ("common", "Общее"))
        self.assertEqual(zone_of("practice_detail"), ("common", "Общее"))
        self.assertEqual(zone_of("practice_new"), ("common", "Общее"))
        self.assertEqual(zone_of("practice_edit"), ("common", "Общее"))


class FormTests(PagesBase):
    def data(self, **kw):
        values = {
            "group": self.group.pk, "name": "Производственная практика",
            "start_date": "2026-11-02", "end_date": "2026-11-13",
            "supervisor": self.teacher.pk, "note": "",
        }
        values.update(kw)

        return values

    def test_only_staff(self):
        for user in (self.teacher_user, self.anna):
            self.assertEqual(self.get(reverse("practice_new"), user).status_code, 403)
            self.assertEqual(
                self.post(reverse("practice_new"), self.data(), user).status_code, 403
            )

        self.assertFalse(Practice.objects.exists())

    def test_the_empty_form(self):
        response = self.get(reverse("practice_new"), self.admin)

        self.assertContains(response, "НОВАЯ ПРАКТИКА")
        self.assertContains(response, "А-01")

    def test_creating(self):
        self.period()
        response = self.post(reverse("practice_new"), self.data(note="  важно "))
        practice = Practice.objects.get()

        self.assertRedirects(
            response, reverse("practice_detail", kwargs={"practice_id": practice.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(practice.group, self.group)
        self.assertEqual(practice.supervisor, self.teacher)
        self.assertEqual(practice.note, "важно")
        self.assertIn("Практика сохранена.", self.texts(response))

    def test_the_warning_is_shown_but_the_practice_is_saved(self):
        response = self.post(reverse("practice_new"), self.data())

        self.assertEqual(Practice.objects.count(), 1)
        self.assertTrue(any("Пары бледные" in text for text in self.texts(response)))

    def test_errors_keep_the_form(self):
        response = self.post(
            reverse("practice_new"), self.data(name="", start_date="2026-11-20")
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Практика не сохранена")
        self.assertContains(response, 'value="2026-11-20"')
        self.assertFalse(Practice.objects.exists())

    def test_a_group_is_required(self):
        for value in ("", "9999", "abc"):
            response = self.post(reverse("practice_new"), self.data(group=value))

            self.assertEqual(response.status_code, 200)

        self.assertFalse(Practice.objects.exists())

    def test_an_unknown_supervisor_is_refused(self):
        response = self.post(reverse("practice_new"), self.data(supervisor="9999"))

        self.assertContains(response, "неизвестный преподаватель")
        self.assertFalse(Practice.objects.exists())

    def test_no_supervisor_is_fine(self):
        self.post(reverse("practice_new"), self.data(supervisor=""))

        self.assertIsNone(Practice.objects.get().supervisor)

    def test_an_overlap_is_refused(self):
        self.practice()
        response = self.post(reverse("practice_new"), self.data())

        self.assertContains(response, "Пересекается")
        self.assertEqual(Practice.objects.count(), 1)

    def test_a_long_note_is_refused(self):
        response = self.post(reverse("practice_new"), self.data(note="я" * 301))

        self.assertContains(response, "Примечание")
        self.assertFalse(Practice.objects.exists())

    def test_editing(self):
        practice = self.practice()
        url = reverse("practice_edit", kwargs={"practice_id": practice.pk})

        self.assertContains(self.get(url, self.admin), "ПРАВКА ПРАКТИКИ")

        response = self.post(url, self.data(name="Новая", group=9999))
        practice.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(practice.name, "Новая")
        self.assertEqual(practice.group, self.group)  # группа не меняется

    def test_editing_dates_under_personal_dates_is_refused(self):
        practice = self.practice()
        self.assign(
            practice, self.anna, start_date=date(2026, 11, 3),
            end_date=date(2026, 11, 12),
        )
        url = reverse("practice_edit", kwargs={"practice_id": practice.pk})
        response = self.post(url, self.data(end_date="2026-11-10"))

        self.assertContains(response, "Личные даты вне новых дат")
        self.assertContains(response, "Яблокова")

        practice.refresh_from_db()

        self.assertEqual(practice.end_date, END)

    def test_deleting(self):
        practice = self.practice()
        self.assign(practice, self.anna, company="ООО")
        response = self.post(
            reverse("practice_edit", kwargs={"practice_id": practice.pk}),
            {"action": "delete"},
        )

        self.assertRedirects(
            response, reverse("practice_home"), fetch_redirect_response=False
        )
        self.assertFalse(Practice.objects.exists())
        self.assertFalse(PracticeAssignment.objects.exists())

    def test_a_missing_practice_is_404(self):
        self.assertEqual(
            self.get(
                reverse("practice_edit", kwargs={"practice_id": 9999}), self.admin
            ).status_code,
            404,
        )


class DetailTests(PagesBase):
    def setUp(self):
        self.p = self.practice()
        self.url = reverse("practice_detail", kwargs={"practice_id": self.p.pk})

    def test_guest_is_sent_to_login(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_the_admin_sees_the_editable_table(self):
        response = self.get(self.url, self.admin)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "ПРОИЗВОДСТВЕННАЯ ПРАКТИКА")
        self.assertContains(response, f'name="company_{self.anna.pk}"')
        self.assertContains(response, f'name="teacher_{self.anna.pk}"')
        self.assertEqual(response.context["without_company"], 3)
        self.assertContains(response, "Править практику")
        self.assertContains(response, "Пары бледные")  # нет периода
        self.assertEqual(response.context["uncovered"], 11)

    def test_no_warning_with_a_period(self):
        self.period()
        response = self.get(self.url, self.admin)

        self.assertEqual(response.context["uncovered"], 0)
        self.assertNotContains(response, "Пары бледные")

    def test_saving(self):
        response = self.post(self.url, {
            f"company_{self.anna.pk}": "ООО «Ромашка»",
            f"boss_{self.anna.pk}": "Сидоров С. С.",
        })

        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(PracticeAssignment.objects.get().company, "ООО «Ромашка»")
        self.assertIn("Сохранено: 1.", self.texts(response))
        self.assertTrue(Notification.objects.filter(user=self.anna).exists())

    def test_nothing_changed(self):
        response = self.post(self.url, {f"company_{self.anna.pk}": ""})

        self.assertIn("Изменений нет.", self.texts(response))

    def test_errors_are_reported_and_nothing_is_saved(self):
        response = self.post(self.url, {
            f"company_{self.anna.pk}": "ООО", f"start_{self.anna.pk}": "2026-10-01",
        })

        self.assertFalse(PracticeAssignment.objects.exists())
        self.assertTrue(any("Яблокова" in text for text in self.texts(response)))

    def test_only_the_admin_saves(self):
        for user in (self.teacher_user, self.anna):
            response = self.post(self.url, {f"company_{self.anna.pk}": "ООО"}, user)

            self.assertEqual(response.status_code, 403)

        self.assertFalse(PracticeAssignment.objects.exists())

    def test_the_supervisor_sees_a_read_only_table(self):
        self.assign(self.p, self.anna, company="ООО «Ромашка»", boss="Сидоров С. С.")
        response = self.get(self.url, self.teacher_user)

        self.assertContains(response, "ООО «Ромашка»")
        self.assertContains(response, "Сидоров С. С.")
        self.assertNotContains(response, f'name="company_{self.anna.pk}"')
        self.assertNotContains(response, "Править практику")
        self.assertEqual(len(response.context["rows"]), 3)

    def test_a_teacher_with_one_student_sees_only_that_row(self):
        self.assign(self.p, self.anna, supervisor=self.other_teacher, company="ООО")
        response = self.get(self.url, self.other_user)

        self.assertEqual([r["id"] for r in response.context["rows"]], [self.anna.pk])

    def test_a_student_sees_only_the_own_row(self):
        self.assign(self.p, self.anna, company="ООО «Ромашка»")
        self.assign(self.p, self.boris, company="ПАО «Завод»")
        response = self.get(self.url, self.anna)

        self.assertContains(response, "ООО «Ромашка»")
        self.assertNotContains(response, "ПАО «Завод»")
        self.assertContains(response, "Моя практика")

    def test_a_student_without_a_company_is_told_so(self):
        self.assertContains(self.get(self.url, self.anna), "ещё не назначено")

    def test_invisible_practices_are_404(self):
        self.assertEqual(self.get(self.url, self.stranger).status_code, 404)
        self.assertEqual(self.get(self.url, self.other_user).status_code, 404)
        self.assertEqual(
            self.get(
                reverse("practice_detail", kwargs={"practice_id": 9999}), self.admin
            ).status_code,
            404,
        )

    def test_a_student_who_left_is_marked(self):
        self.assign(self.p, self.stranger, company="ПАО")
        response = self.get(self.url, self.admin)

        self.assertContains(response, "уже не в группе")
