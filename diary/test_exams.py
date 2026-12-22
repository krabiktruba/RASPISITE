"""Экзаменационные события: модель, правила, режим в редакторе, плашки (раунд 72)."""

from datetime import date

from django.contrib.messages import get_messages
from django.db import IntegrityError, transaction
from django.test import SimpleTestCase
from django.urls import reverse

from schedule.actionlog import acting_as
from schedule.context import zone_of
from schedule.exams import (
    check_event,
    events_by_day,
    exam_days,
    plate,
    plates,
)
from schedule.models import (
    EXAM_CONSULT,
    EXAM_CREDIT,
    EXAM_DEFENSE,
    EXAM_EXAM,
    EXAM_KIND_CHOICES,
    EXAM_QUALIFYING,
    EXAM_RETAKE,
    NOTE_EXAM,
    PERIOD_SESSION,
    ActionLog,
    Calendar,
    Day,
    ExamEvent,
    Group,
    Notification,
    Period,
    Semester,
    Weekday,
)

from .lessons import teacher_day_lessons, week_lessons
from .tests import LESSON, LessonBase, make_pair, make_teacher_user, today_is
from .workload import week_stats

TODAY = date(2026, 10, 12)
EXAM_DAY = date(2026, 10, 20)      # вторник, внутри сессии
LAST_SESSION_DAY = date(2026, 10, 30)
OUTSIDE = date(2026, 11, 3)        # после сессии
SUNDAY = date(2026, 10, 25)


class KindTests(SimpleTestCase):
    def test_six_kinds(self):
        self.assertEqual(
            [value for value, _label in EXAM_KIND_CHOICES],
            [
                EXAM_EXAM, EXAM_CREDIT, EXAM_DEFENSE,
                EXAM_RETAKE, EXAM_CONSULT, EXAM_QUALIFYING,
            ],
        )

    def test_labels(self):
        labels = dict(EXAM_KIND_CHOICES)

        self.assertEqual(labels[EXAM_EXAM], "Экзамен")
        self.assertEqual(labels[EXAM_CREDIT], "Зачёт")
        self.assertEqual(labels[EXAM_DEFENSE], "Защита курсового")
        self.assertEqual(labels[EXAM_RETAKE], "Пересдача")
        self.assertEqual(labels[EXAM_CONSULT], "Консультация")
        self.assertEqual(labels[EXAM_QUALIFYING], "Квалификационный экзамен")

    def test_the_pages_are_in_the_schedule_zone(self):
        self.assertEqual(zone_of("group_exams"), ("schedule", "Расписание"))


class ExamBase(LessonBase):
    """Группа А-01 с Математикой по понедельникам, сессия 19–30 октября."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()

        cls.semester = Semester.objects.create(
            semester_number=1,
            start_date=date(2026, 9, 7),
            end_date=date(2026, 11, 27),
        )
        cls.session = Period.objects.create(
            name="Сессия", start_date=LESSON, end_date=LAST_SESSION_DAY,
            effect=PERIOD_SESSION,
        )
        cls.physics = make_pair(cls.group, cls.other_teacher, "Физика")

    def event(self, day=EXAM_DAY, kind=EXAM_EXAM, pair=None, group=None, **kw):
        return ExamEvent.objects.create(
            group=group or self.group, pair=pair or self.physics, kind=kind,
            date=day, **kw,
        )

    def check(self, day=EXAM_DAY, kind=EXAM_EXAM, pair=None, room="",
              examiner=None, exclude=None, group=None):
        return check_event(
            group or self.group, day, kind, pair or self.physics, room,
            examiner, TODAY, exclude,
        )

    def other_group(self, name="В-03"):
        return Group.objects.create(
            group_tag=self.faculty,
            group_name=name, group_course=self.group.group_course,
            shift=self.group.shift,
        )


class ModelTests(ExamBase):
    def test_defaults(self):
        item = self.event()

        self.assertEqual(item.kind, EXAM_EXAM)
        self.assertEqual((item.time_text, item.room, item.note), ("", "", ""))
        self.assertIsNone(item.examiner)

    def test_kind_label_and_str(self):
        item = self.event(kind=EXAM_CREDIT)

        self.assertEqual(item.kind_label, "Зачёт")
        self.assertIn("Зачёт", str(item))
        self.assertIn("Физика", str(item))

    def test_an_unknown_kind_is_refused_by_the_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.event(kind="party")

    def test_deleting_the_group_removes_its_events(self):
        self.event()
        self.group.delete()

        self.assertFalse(ExamEvent.objects.exists())

    def test_deleting_the_examiner_keeps_the_event(self):
        # у преподавателя нет своих пар: иначе удаление запрещено (PROTECT)
        _, examiner = make_teacher_user("Лишний Л. Л.", "extra@gmail.com")
        item = self.event(examiner=examiner)
        examiner.delete()
        item.refresh_from_db()

        self.assertIsNone(item.examiner)

    def test_changes_are_logged(self):
        with acting_as(self.admin):
            self.event(room="214")

        entry = ActionLog.objects.get()

        self.assertEqual(entry.action, "create")
        self.assertIn("Экзамен: Физика", entry.summary)
        self.assertIn("20.10.2026", entry.summary)


class ReadTests(ExamBase):
    def test_events_by_day(self):
        first = self.event()
        second = self.event(kind=EXAM_CONSULT)
        found = events_by_day([self.group.pk], LESSON, LAST_SESSION_DAY)

        self.assertEqual(found[(self.group.pk, EXAM_DAY)], [first, second])

    def test_only_the_asked_groups_and_dates(self):
        self.event()
        other = self.other_group()
        self.event(group=other)

        self.assertEqual(
            list(events_by_day([self.group.pk], LESSON, SUNDAY)),
            [(self.group.pk, EXAM_DAY)],
        )
        self.assertEqual(events_by_day([self.group.pk], LAST_SESSION_DAY, OUTSIDE), {})

    def test_exam_days(self):
        self.event()

        self.assertEqual(
            exam_days([self.group.pk], LESSON, LAST_SESSION_DAY),
            {(self.group.pk, EXAM_DAY)},
        )
        self.assertEqual(exam_days([], LESSON, LAST_SESSION_DAY), set())

    def test_plate(self):
        item = self.event(
            time_text="9:00", room="214", examiner=self.other_teacher,
            commission="Сидоров С. С.", note="с зачёткой",
        )
        data = plate(item)

        self.assertEqual(data["title"], "Экзамен")
        self.assertEqual(data["subject"], "Физика")
        self.assertEqual(data["time"], "9:00")
        self.assertEqual(data["room"], "214")
        self.assertEqual(data["examiner"], "Петров П. П.")
        self.assertEqual(data["commission"], "Сидоров С. С.")
        self.assertEqual(plates([item]), [data])

    def test_plate_without_examiner(self):
        self.assertEqual(plate(self.event())["examiner"], "")


class CheckEventTests(ExamBase):
    def test_a_good_event(self):
        self.assertEqual(self.check(), ([], []))

    def test_the_past_is_refused(self):
        errors, _ = check_event(
            self.group, EXAM_DAY, EXAM_EXAM, self.physics, "", None,
            date(2026, 10, 25),
        )

        self.assertTrue(any("прошедшие" in text for text in errors))

    def test_today_is_allowed(self):
        errors, _ = check_event(
            self.group, EXAM_DAY, EXAM_EXAM, self.physics, "", None, EXAM_DAY
        )

        self.assertEqual(errors, [])

    def test_sunday_is_refused(self):
        errors, _ = self.check(day=SUNDAY)

        self.assertIn("В воскресенье событий не бывает.", errors)

    def test_a_holiday_is_refused_with_its_name(self):
        Calendar.objects.create(
            date=EXAM_DAY, weekday=2, is_holiday=True,
            holiday_name="День колледжа",
        )
        errors, _ = self.check()

        self.assertTrue(any("праздничный" in text for text in errors))
        self.assertTrue(any("День колледжа" in text for text in errors))

    def test_outside_the_session_is_refused(self):
        errors, _ = self.check(day=OUTSIDE)

        self.assertTrue(any("период «Сессия»" in text for text in errors))

    def test_the_last_day_of_the_session_is_inside(self):
        self.assertEqual(self.check(day=LAST_SESSION_DAY)[0], [])

    def test_a_session_of_another_group_does_not_count(self):
        self.session.for_all_groups = False
        self.session.save()
        self.session.groups.add(self.other_group())

        self.assertTrue(self.check()[0])

    def test_a_session_of_this_group_counts(self):
        self.session.for_all_groups = False
        self.session.save()
        self.session.groups.add(self.group)

        self.assertEqual(self.check()[0], [])

    def test_only_the_session_effect_opens_the_door(self):
        self.session.effect = "hides"
        self.session.save()

        self.assertTrue(self.check()[0])

    def test_a_subject_of_another_group_is_refused(self):
        stranger_pair = make_pair(
            self.other_group(), self.teacher, "Химия"
        )
        errors, _ = self.check(pair=stranger_pair)

        self.assertTrue(any("не привязан" in text for text in errors))

    def test_a_second_exam_in_a_day_is_refused(self):
        self.event()
        errors, _ = self.check(kind=EXAM_CREDIT, pair=self.pair)

        self.assertTrue(any("уже есть «Экзамен»" in text for text in errors))

    def test_a_consultation_may_join_an_exam(self):
        self.event()

        self.assertEqual(self.check(kind=EXAM_CONSULT)[0], [])

    def test_an_exam_may_join_a_consultation(self):
        self.event(kind=EXAM_CONSULT)

        self.assertEqual(self.check(kind=EXAM_EXAM, pair=self.pair)[0], [])

    def test_two_consultations_may_share_a_day(self):
        self.event(kind=EXAM_CONSULT)

        self.assertEqual(self.check(kind=EXAM_CONSULT)[0], [])

    def test_other_days_do_not_matter(self):
        self.event(day=date(2026, 10, 21))

        self.assertEqual(self.check()[0], [])

    def test_a_retake_is_an_event_like_any_other(self):
        self.event(kind=EXAM_RETAKE)

        self.assertTrue(self.check(kind=EXAM_EXAM, pair=self.pair)[0])

    def test_the_event_being_edited_does_not_clash_with_itself(self):
        item = self.event(room="214")

        self.assertEqual(
            self.check(room="214", exclude=item.pk)[0], []
        )

    def test_the_room_is_taken_by_another_group(self):
        other = self.other_group()
        self.event(group=other, room="214")
        errors, _ = self.check(room="214")

        self.assertTrue(any("Аудитория 214" in text for text in errors))
        self.assertTrue(any("В-03" in text for text in errors))

    def test_the_room_check_ignores_case_and_spaces(self):
        self.event(group=self.other_group(), room="Спортзал")
        errors, _ = self.check(room="  спортзал ")

        self.assertTrue(errors)

    def test_a_free_room_is_fine(self):
        self.event(group=self.other_group(), room="214")

        self.assertEqual(self.check(room="215")[0], [])

    def test_the_same_room_on_another_day_is_fine(self):
        self.event(group=self.other_group(), room="214", day=date(2026, 10, 21))

        self.assertEqual(self.check(room="214")[0], [])

    def test_a_blank_room_never_clashes(self):
        self.event(group=self.other_group())

        self.assertEqual(self.check(room="")[0], [])

    def test_a_too_long_room_is_refused(self):
        errors, _ = self.check(room="1" * 40)

        self.assertTrue(errors)

    def test_a_busy_examiner_is_only_a_warning(self):
        self.event(group=self.other_group(), examiner=self.other_teacher)
        errors, warnings = self.check(examiner=self.other_teacher)

        self.assertEqual(errors, [])
        self.assertTrue(any("уже занят" in text for text in warnings))

    def test_the_same_group_does_not_busy_the_examiner(self):
        self.event(kind=EXAM_CONSULT, examiner=self.other_teacher)

        self.assertEqual(
            self.check(examiner=self.other_teacher)[1], []
        )

    def test_regular_lessons_of_the_examiner_warn(self):
        other = self.other_group()
        extra = make_pair(other, self.other_teacher, "Химия")
        Day.objects.create(
            group=other, pair=extra, pair_number=2,
            weekday=Weekday.objects.get(pk=2),
        )
        _errors, warnings = self.check(examiner=self.other_teacher)

        self.assertEqual(len(warnings), 1)
        self.assertIn("Петров П. П.", warnings[0])
        self.assertIn("В-03", warnings[0])

    def test_regular_lessons_in_the_room_warn(self):
        other = self.other_group()
        extra = make_pair(other, self.teacher, "Химия")
        Day.objects.create(
            group=other, pair=extra, pair_number=2, room="214",
            weekday=Weekday.objects.get(pk=2),
        )
        _errors, warnings = self.check(room="214")

        self.assertTrue(any("В аудитории 214" in text for text in warnings))

    def test_own_group_lessons_never_warn(self):
        Day.objects.create(
            group=self.group, pair=self.physics, pair_number=2, room="214",
            weekday=Weekday.objects.get(pk=2),
        )

        self.assertEqual(
            self.check(room="214", examiner=self.other_teacher)[1], []
        )

    def test_several_problems_are_all_reported(self):
        self.event()
        errors, _ = self.check(day=SUNDAY, kind=EXAM_CREDIT, pair=self.pair)

        self.assertGreaterEqual(len(errors), 1)
        errors, _ = check_event(
            self.group, OUTSIDE, EXAM_EXAM, self.physics, "", None,
            date(2026, 12, 1),
        )

        self.assertEqual(len(errors), 2)


class RegularLessonsTests(ExamBase):
    """В день события у группы нет обычных занятий — нигде."""

    def test_week_lessons_lose_the_day(self):
        before = dict(week_lessons(self.group.pk, LESSON))

        self.assertEqual(len(before[LESSON]), 1)

        self.event(day=LESSON, pair=self.physics)
        after = dict(week_lessons(self.group.pk, LESSON))

        self.assertEqual(after[LESSON], [])

    def test_other_days_stay(self):
        self.event(day=EXAM_DAY)

        self.assertEqual(
            len(dict(week_lessons(self.group.pk, LESSON))[LESSON]), 1
        )

    def test_a_teacher_has_no_lessons_that_day(self):
        self.assertEqual(len(teacher_day_lessons(self.teacher.pk, LESSON)), 1)

        self.event(day=LESSON)

        self.assertEqual(teacher_day_lessons(self.teacher.pk, LESSON), [])

    def test_other_groups_of_the_teacher_keep_theirs(self):
        other = self.other_group()
        Day.objects.create(
            group=other, pair=self.pair, pair_number=2,
            weekday=Weekday.objects.get(pk=1),
        )
        self.event(day=LESSON)
        lessons = teacher_day_lessons(self.teacher.pk, LESSON)

        self.assertEqual([item["group"] for item in lessons], [other])

    def test_the_workload_drops_the_day(self):
        self.assertEqual(week_stats(LESSON)[self.teacher.pk].pairs, 1)

        self.event(day=LESSON)

        self.assertNotIn(self.teacher.pk, week_stats(LESSON))

    def test_the_semester_plan_loses_one_pair(self):
        from .hours_calc import planned_pairs

        before = planned_pairs(self.group, self.semester)[self.pair.pk]
        self.event(day=LESSON)

        self.assertEqual(
            planned_pairs(self.group, self.semester)[self.pair.pk], before - 1
        )


class ScheduleDisplayTests(ExamBase):
    def week(self, query="?date=2026-10-19"):
        self.client.force_login(self.admin)
        url = reverse("group_schedule", kwargs={"group_id": self.group.pk})

        with today_is(TODAY):
            return self.client.get(url + query)

    def test_the_plate_replaces_the_lessons(self):
        self.event(
            day=LESSON, time_text="9:00", room="214",
            commission="Сидоров С. С.", pair=self.physics,
        )
        response = self.week()
        day = response.context["schedule_days"][0]

        self.assertEqual(day["pairs"], [])
        self.assertEqual(len(day["exam_plates"]), 1)
        self.assertContains(response, "exam-plate")
        self.assertContains(response, "Сидоров С. С.")
        self.assertContains(response, "9:00")
        self.assertNotContains(response, "Математика")

    def test_the_title_follows_the_kind(self):
        self.event(day=LESSON, kind=EXAM_DEFENSE)

        self.assertContains(self.week(), "Защита курсового")

    def test_a_day_without_events_is_unchanged(self):
        response = self.week()

        self.assertEqual(response.context["schedule_days"][0]["exam_plates"], [])
        self.assertContains(response, "Математика")
        self.assertNotContains(response, "exam-plate")

    def test_two_events_make_two_plates(self):
        self.event(day=LESSON)
        self.event(day=LESSON, kind=EXAM_CONSULT)

        self.assertEqual(
            len(self.week().context["schedule_days"][0]["exam_plates"]), 2
        )

    def test_a_saturday_exam_is_not_a_day_off(self):
        saturday = date(2026, 10, 24)
        self.event(day=saturday)
        response = self.week()
        day = response.context["schedule_days"][5]

        self.assertFalse(day["free_saturday"])
        self.assertFalse(day["working_saturday"])
        self.assertEqual(len(day["exam_plates"]), 1)

    def test_the_overview_page_shows_the_plate_too(self):
        self.event(day=LESSON)
        self.client.force_login(self.admin)

        with today_is(TODAY):
            response = self.client.get(reverse("groups") + "?date=2026-10-19")

        item = response.context["schedule_groups"][0]

        self.assertEqual(item["pairs"], [])
        self.assertEqual(len(item["exam_plates"]), 1)
        self.assertContains(response, "exam-plate")

    def test_the_teacher_page_loses_the_lesson(self):
        self.client.force_login(self.admin)
        url = reverse("teachers") + f"?teacher={self.teacher.pk}&date=2026-10-19"

        with today_is(TODAY):
            self.assertContains(self.client.get(url), "Математика")

        self.event(day=LESSON)

        with today_is(TODAY):
            self.assertNotContains(self.client.get(url), "Математика")

    def test_the_calendar_marks_exam_days_of_the_chosen_group(self):
        self.event(day=EXAM_DAY)
        self.client.force_login(self.admin)
        response = self.client.get(
            reverse("calendar") + f"?year=2026&month=10&group={self.group.pk}"
        )

        self.assertContains(response, "has-exam")
        self.assertContains(response, "Экзамен: Физика")
        self.assertTrue(response.context["has_exams"])

    def test_the_calendar_without_a_group_has_no_marks(self):
        self.event(day=EXAM_DAY)
        self.client.force_login(self.admin)
        response = self.client.get(reverse("calendar") + "?year=2026&month=10&group=")

        self.assertNotContains(response, "has-exam")

    def test_the_editor_has_the_mode_switch(self):
        self.client.force_login(self.admin)
        response = self.client.get(
            reverse("group_edit", kwargs={"group_id": self.group.pk})
        )

        self.assertContains(
            response, reverse("group_exams", kwargs={"group_id": self.group.pk})
        )


class ExamPageTests(ExamBase):
    @property
    def url(self):
        return reverse("group_exams", kwargs={"group_id": self.group.pk})

    def open(self, user=None, query=""):
        self.client.force_login(user or self.admin)

        with today_is(TODAY):
            return self.client.get(self.url + query)

    def post(self, **data):
        self.client.force_login(self.admin)
        values = {
            "date": EXAM_DAY.isoformat(), "kind": EXAM_EXAM,
            "pair": self.physics.pk,
        }
        values.update(data)

        with today_is(TODAY):
            return self.client.post(self.url, values)

    def texts(self, response):
        return [str(item) for item in get_messages(response.wsgi_request)]

    # доступ

    def test_teacher_student_and_guest_are_refused(self):
        self.assertEqual(self.open(self.teacher_user).status_code, 403)
        self.assertEqual(self.open(self.anna).status_code, 403)

        self.client.logout()

        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_a_teacher_cannot_post(self):
        self.client.force_login(self.teacher_user)
        response = self.client.post(self.url, {
            "date": EXAM_DAY.isoformat(), "kind": EXAM_EXAM,
            "pair": self.physics.pk,
        })

        self.assertEqual(response.status_code, 403)
        self.assertFalse(ExamEvent.objects.exists())

    def test_an_unknown_group_is_404(self):
        self.client.force_login(self.admin)

        self.assertEqual(
            self.client.get(reverse("group_exams", kwargs={"group_id": 9999})).status_code,
            404,
        )

    # календарь

    def test_the_month_opens_with_the_calendar(self):
        response = self.open(query="?month=2026-10")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["month_label"], "Октябрь 2026")
        self.assertTrue(response.context["has_session"])

    def test_session_days_can_be_picked_and_others_cannot(self):
        response = self.open(query="?month=2026-10")
        cells = {
            cell["iso"]: cell
            for row in response.context["calendar_rows"] for cell in row
        }

        self.assertTrue(cells["2026-10-20"]["pickable"])
        self.assertTrue(cells["2026-10-20"]["session"])
        self.assertFalse(cells["2026-10-12"]["pickable"])
        self.assertFalse(cells["2026-10-25"]["pickable"])
        self.assertTrue(cells["2026-10-25"]["sunday"])

    def test_a_holiday_cannot_be_picked(self):
        Calendar.objects.create(date=EXAM_DAY, weekday=2, is_holiday=True)
        response = self.open(query="?month=2026-10")
        cells = {
            cell["iso"]: cell
            for row in response.context["calendar_rows"] for cell in row
        }

        self.assertFalse(cells["2026-10-20"]["pickable"])
        self.assertTrue(cells["2026-10-20"]["holiday"])

    def test_past_session_days_cannot_be_picked(self):
        response = self.open(query="?month=2026-10")
        cells = {
            cell["iso"]: cell
            for row in response.context["calendar_rows"] for cell in row
        }

        self.assertTrue(cells["2026-10-19"]["pickable"])

        self.session.start_date = date(2026, 10, 1)
        self.session.save()

        response = self.open(query="?month=2026-10")
        cells = {
            cell["iso"]: cell
            for row in response.context["calendar_rows"] for cell in row
        }

        self.assertFalse(cells["2026-10-05"]["pickable"])

    def test_a_day_with_an_event_can_be_opened_even_when_past(self):
        self.event(day=date(2026, 10, 7))
        response = self.open(query="?month=2026-10")
        cells = {
            cell["iso"]: cell
            for row in response.context["calendar_rows"] for cell in row
        }

        self.assertTrue(cells["2026-10-07"]["pickable"])
        self.assertEqual(cells["2026-10-07"]["count"], 1)

    def test_a_month_without_a_session_says_so(self):
        response = self.open(query="?month=2026-12")

        self.assertFalse(response.context["has_session"])
        self.assertContains(response, "нет периода «Сессия»")

    def test_junk_month_falls_back_to_the_current_one(self):
        for value in ("junk", "2026-13", "20-10", "1999-01", "2026-1x"):
            with self.subTest(value=value):
                response = self.open(query=f"?month={value}")

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["month_label"], "Октябрь 2026")

    def test_month_links(self):
        response = self.open(query="?month=2026-10")

        self.assertIn("month=2026-09", response.context["prev_url"])
        self.assertIn("month=2026-11", response.context["next_url"])

    def test_january_wraps_the_year(self):
        response = self.open(query="?month=2027-01")

        self.assertIn("month=2026-12", response.context["prev_url"])

    # форма

    def test_no_day_no_form(self):
        self.assertContains(self.open(query="?month=2026-10"), "Сначала выбери день")

    def test_the_form_for_a_chosen_day(self):
        response = self.open(query="?month=2026-10&date=2026-10-20")

        self.assertContains(response, "Новое событие: 20.10.2026")
        self.assertContains(response, 'name="kind"')
        self.assertContains(response, "Физика")

    def test_the_events_of_the_day_are_shown(self):
        self.event(time_text="10:30")
        response = self.open(query="?month=2026-10&date=2026-10-20")

        self.assertEqual(len(response.context["selected_events"]), 1)
        self.assertContains(response, "10:30")

    # сохранение

    def test_creating_an_event(self):
        response = self.post(
            time_text="9:00", room="214", commission="Сидоров С. С.",
            note="с зачёткой",
        )
        item = ExamEvent.objects.get()

        self.assertEqual(response.status_code, 302)
        self.assertIn("date=2026-10-20", response.url)
        self.assertEqual(
            (item.group, item.pair, item.kind, item.date),
            (self.group, self.physics, EXAM_EXAM, EXAM_DAY),
        )
        self.assertEqual(
            (item.time_text, item.room, item.commission, item.note),
            ("9:00", "214", "Сидоров С. С.", "с зачёткой"),
        )
        self.assertIn("Событие сохранено.", self.texts(response))

    def test_the_examiner_defaults_to_the_teacher_of_the_subject(self):
        self.post()

        self.assertEqual(ExamEvent.objects.get().examiner, self.other_teacher)

    def test_another_examiner_can_be_chosen(self):
        self.post(examiner=self.teacher.pk)

        self.assertEqual(ExamEvent.objects.get().examiner, self.teacher)

    def test_unknown_examiner_is_refused(self):
        response = self.post(examiner=99999)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "неизвестный экзаменатор")
        self.assertFalse(ExamEvent.objects.exists())

    def test_text_is_tidied(self):
        self.post(time_text="  9:00   утра ", room="  214 ")
        item = ExamEvent.objects.get()

        self.assertEqual((item.time_text, item.room), ("9:00 утра", "214"))

    def test_conflicts_refuse_and_keep_the_form(self):
        self.event(day=EXAM_DAY, kind=EXAM_EXAM, pair=self.pair)
        response = self.post(kind=EXAM_CREDIT, time_text="11:00")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Событие не сохранено")
        self.assertContains(response, "уже есть «Экзамен»")
        self.assertContains(response, 'value="11:00"')
        self.assertEqual(ExamEvent.objects.count(), 1)

    def test_outside_the_session_is_refused(self):
        response = self.post(date=OUTSIDE.isoformat())

        self.assertContains(response, "период «Сессия»")
        self.assertFalse(ExamEvent.objects.exists())

    def test_a_missing_day_kind_or_subject_is_refused(self):
        for field in ("date", "kind", "pair"):
            with self.subTest(field=field):
                response = self.post(**{field: ""})

                self.assertEqual(response.status_code, 200)

        self.assertFalse(ExamEvent.objects.exists())

    def test_an_unknown_kind_is_refused(self):
        self.assertEqual(self.post(kind="party").status_code, 200)
        self.assertFalse(ExamEvent.objects.exists())

    def test_a_subject_of_another_group_is_refused(self):
        other_pair = make_pair(self.other_group(), self.teacher, "Химия")
        response = self.post(pair=other_pair.pk)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(ExamEvent.objects.exists())

    def test_too_long_texts_are_refused(self):
        response = self.post(time_text="9" * 41)

        self.assertContains(response, "Время: не длиннее 40")
        self.assertFalse(ExamEvent.objects.exists())

    def test_warnings_are_shown_but_the_event_is_saved(self):
        other = self.other_group()
        self.event(group=other, examiner=self.other_teacher)
        response = self.post()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(ExamEvent.objects.filter(group=self.group).count(), 1)
        self.assertTrue(any(
            text.startswith("Предупреждение.") and "уже занят" in text
            for text in self.texts(response)
        ))

    def test_a_consultation_can_be_added_to_an_exam_day(self):
        self.event()
        self.post(kind=EXAM_CONSULT)

        self.assertEqual(ExamEvent.objects.count(), 2)

    # правка и удаление

    def test_editing_opens_the_form_with_the_values(self):
        item = self.event(time_text="9:00", room="214", note="важно")
        response = self.open(query=f"?month=2026-10&edit={item.pk}")

        self.assertContains(response, "Правка события")
        self.assertContains(response, 'value="9:00"')
        self.assertContains(response, 'value="214"')
        self.assertContains(response, f'name="event_id" value="{item.pk}"')

    def test_updating_an_event(self):
        item = self.event(room="214")
        response = self.post(
            event_id=item.pk, kind=EXAM_CREDIT, room="214", time_text="13:00",
        )
        item.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual((item.kind, item.time_text), (EXAM_CREDIT, "13:00"))
        self.assertEqual(ExamEvent.objects.count(), 1)

    def test_the_event_of_another_group_cannot_be_edited(self):
        item = self.event(group=self.other_group())
        self.client.force_login(self.admin)

        with today_is(TODAY):
            response = self.client.post(self.url, {
                "event_id": item.pk, "date": EXAM_DAY.isoformat(),
                "kind": EXAM_EXAM, "pair": self.physics.pk,
            })

        self.assertEqual(response.status_code, 404)

    def test_deleting(self):
        item = self.event()
        response = self.post(action="delete", event_id=item.pk)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ExamEvent.objects.exists())
        self.assertIn("Событие удалено.", self.texts(response))

    def test_the_event_of_another_group_cannot_be_deleted(self):
        item = self.event(group=self.other_group())
        response = self.post(action="delete", event_id=item.pk)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(ExamEvent.objects.count(), 1)

    def test_deleting_a_missing_event_is_404(self):
        self.assertEqual(
            self.post(action="delete", event_id=99999).status_code, 404
        )

    def test_the_list_shows_the_month_events(self):
        self.event(room="214")
        self.event(day=OUTSIDE)
        response = self.open(query="?month=2026-10")

        self.assertEqual(len(response.context["events"]), 1)
        self.assertContains(response, "События месяца")

    # уведомления

    def test_students_and_teachers_are_notified_about_a_new_event(self):
        self.post(time_text="9:00", room="214")

        for user in (self.anna, self.other_user):
            note = Notification.objects.get(user=user)

            self.assertEqual(note.kind, NOTE_EXAM)
            self.assertTrue(note.title.startswith("Новое: Экзамен"))
            self.assertIn("20.10.2026", note.text)
            self.assertIn("ауд. 214", note.text)

    def test_students_of_other_groups_are_not_notified(self):
        self.post()

        self.assertFalse(Notification.objects.filter(user=self.stranger).exists())

    def test_deleting_notifies_about_the_cancellation(self):
        item = self.event()
        self.post(action="delete", event_id=item.pk)
        note = Notification.objects.get(user=self.anna)

        self.assertTrue(note.title.startswith("Отменено: Экзамен"))

    def test_an_update_says_changed(self):
        item = self.event()
        self.post(event_id=item.pk)

        self.assertTrue(
            Notification.objects.get(user=self.anna).title.startswith("Изменено:")
        )
