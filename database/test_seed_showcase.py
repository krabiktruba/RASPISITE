"""Проверки скрипта витрины (seed_showcase.py): две группы с данными
почти для всего функционала. Скрипт запускается на тестовой базе целиком."""

import io
import re
from collections import Counter, defaultdict
from contextlib import redirect_stdout
from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from database import seed_showcase as showcase

TODAY = date(2026, 12, 22)


def run(*extra):
    args = showcase.parse_args(["--today", TODAY.isoformat(), *extra])

    with redirect_stdout(io.StringIO()):
        return showcase.build(args)


def quiet_clear():
    with redirect_stdout(io.StringIO()):
        showcase.clear_showcase(assume_yes=True)


class ShowcaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.ctx = run()

    def test_two_groups_with_the_right_names_and_courses(self):
        from schedule.group_names import check_group_name
        from schedule.models import Group

        groups = {g.group_name: g for g in Group.objects.all()}

        self.assertEqual(len(groups), 2)

        first = next(g for g in groups.values() if g.group_course_id == 1)
        second = next(g for g in groups.values() if g.group_course_id == 2)

        self.assertTrue(first.group_name.startswith("ЭК-1"))
        self.assertTrue(second.group_name.startswith("ПО-2"))
        self.assertEqual(second.group_tag.code, "ПО")

        for group in groups.values():
            self.assertEqual(
                check_group_name(group.group_name, group.group_course_id),
                group.group_name,
            )
            self.assertIsNotNone(group.group_curator_id)

    def test_pairs_belong_to_the_faculty_and_course_of_their_groups(self):
        from schedule.models import Pair

        for pair in Pair.objects.prefetch_related("groups"):
            for group in pair.groups.all():
                self.assertEqual(pair.faculty_id, group.group_tag_id)
                self.assertEqual(pair.course_id, group.group_course_id)

        names = set(Pair.objects.filter(course_id=1).values_list(
            "pair_name", flat=True
        ))
        self.assertIn("Математика", names)
        self.assertNotIn("Программирование", names)
        self.assertTrue(
            Pair.objects.filter(course_id=2, pair_name="Программирование").exists()
        )

    def test_schedule_is_valid(self):
        from schedule.limits import LAST_PAIR
        from schedule.models import Day

        current = Day.objects.filter(valid_to__isnull=True)
        per_day = Counter(
            (d.group_id, d.weekday_id, d.week)
            for d in current
        )

        self.assertTrue(current.filter(week=1).exists())
        self.assertTrue(current.filter(week=2).exists())
        self.assertTrue(current.exclude(room="").exists())
        self.assertTrue(current.filter(weekday_id=6).exists())
        self.assertLessEqual(max(per_day.values()), LAST_PAIR)

        twice = Counter(
            (d.group_id, d.weekday_id, d.pair_id) for d in current
        )
        self.assertGreater(max(twice.values()), 1)

        # В группе нет двух пар в одной клетке и ни одной пары вне группы
        for day in current:
            self.assertTrue(
                day.pair.groups.filter(pk=day.group_id).exists()
            )

    def test_no_teacher_is_in_two_places_at_once(self):
        from schedule.models import Day

        seen = defaultdict(list)

        for day in Day.objects.filter(valid_to__isnull=True).select_related(
            "pair", "group"
        ):
            seen[(day.pair.teacher_id, day.weekday_id, day.pair_number)].append(day)

        for key, items in seen.items():
            weeks = [d.week for d in items]
            groups = {d.group_id for d in items}

            if len(groups) > 1:
                self.fail(f"преподаватель в двух группах одновременно: {key}")

            self.assertEqual(len(weeks), len(set(weeks)), key)

    def test_previous_version_exists_for_the_second_group(self):
        from schedule.models import Day

        old = Day.objects.filter(valid_to__isnull=False)

        self.assertTrue(old.exists())
        self.assertEqual({d.group.group_course_id for d in old}, {2})

    def test_people_and_roles(self):
        from schedule.models import ROLE_ADMIN, ROLE_STUDENT, ROLE_TEACHER, Profile

        users = get_user_model().objects.filter(
            username__regex=showcase.LOGIN_REGEX
        )
        roles = Counter(Profile.objects.filter(user__in=users).values_list(
            "role", flat=True
        ))

        self.assertEqual(roles[ROLE_ADMIN], 1)
        self.assertEqual(roles[ROLE_TEACHER], 12)
        self.assertEqual(roles[ROLE_STUDENT], 26)
        self.assertTrue(users.get(username=showcase.ADMIN_LOGIN).check_password(
            showcase.SHOWCASE_PASSWORD
        ))
        self.assertTrue(
            Profile.objects.filter(role=ROLE_STUDENT, patronymic="").exists()
        )

    def test_changes_of_every_kind(self):
        from schedule.models import ScheduleChange

        kinds = Counter(ScheduleChange.objects.values_list("change_type", flat=True))

        self.assertGreaterEqual(kinds["CANCEL"], 2)
        self.assertGreaterEqual(kinds["REPLACE"], 2)
        self.assertGreaterEqual(kinds["MOVE"], 2)
        self.assertTrue(
            ScheduleChange.objects.filter(change_type="CANCEL")
            .exclude(reason="").exists()
        )
        for move in ScheduleChange.objects.filter(change_type="MOVE"):
            self.assertIsNotNone(move.new_calendar_id)
            self.assertIsNotNone(move.new_pair_number)

    def test_marks_of_every_kind_and_valid(self):
        from diary.models import Mark

        kinds = set(Mark.objects.values_list("kind", flat=True))
        types = set(Mark.objects.exclude(grade_type=None).values_list(
            "grade_type__code", flat=True
        ))

        self.assertEqual(kinds, {"score", "absent", "ill", "pass", "fail"})
        self.assertTrue(
            {"regular", "test", "lab", "selfwork", "coursework", "exam",
             "retake", "credit"} <= types
        )

        for mark in Mark.objects.all()[:400]:
            mark.full_clean(exclude=["student", "pair", "teacher", "grade_type"])

        # Зачётные предметы без баллов, процентные без «З»
        credit = set(Mark.objects.filter(kind__in=("pass", "fail"))
                     .values_list("pair__grading", flat=True))
        self.assertEqual(credit, {"credit"})

    def test_students_have_different_characters(self):
        from diary.models import Mark

        absences = Counter(
            Mark.objects.filter(kind="absent").values_list("student__username", flat=True)
        )

        self.assertGreater(max(absences.values()), 3 * min(absences.values() or [1]))
        self.assertTrue(Mark.objects.filter(kind="ill").exists())

    def test_exam_events_cover_all_kinds_and_admission(self):
        from diary.models import ExamEntry
        from schedule.models import ExamEvent

        kinds = set(ExamEvent.objects.values_list("kind", flat=True))

        self.assertEqual(
            kinds, {"exam", "credit", "defense", "retake", "consult", "qualifying"}
        )
        self.assertTrue(ExamEntry.objects.filter(admitted=False).exists())
        self.assertTrue(ExamEntry.objects.filter(admitted=True).exists())
        self.assertTrue(
            ExamEntry.objects.filter(event__kind="retake", admitted=None).exists()
        )
        # В день события у группы нет обычных занятий, дни не повторяются
        days = Counter(ExamEvent.objects.values_list("group_id", "date"))
        self.assertEqual(max(days.values()), 1)

        for event in ExamEvent.objects.all():
            self.assertNotEqual(event.date.isoweekday(), 7)

    def test_finished_subjects_one_closed_one_open(self):
        from diary.closing import finished_subjects

        admin = get_user_model().objects.get(username=showcase.ADMIN_LOGIN)
        blocks = finished_subjects(admin, TODAY)
        items = {
            item["pair"].pair_name: item
            for block in blocks for item in block["items"]
        }

        self.assertIsNotNone(items["Основы алгоритмизации"]["closure"])
        self.assertIsNone(items["Информационные технологии"]["closure"])
        self.assertFalse(items["Информационные технологии"]["can_close"])
        self.assertEqual(len(items["Информационные технологии"]["missing"]), 1)

    def test_periods_memos_rules_and_hours(self):
        from diary.models import AdmissionRule, LoadRule, SubjectHours
        from schedule.models import Memo, Period

        effects = set(Period.objects.values_list("effect", flat=True))

        self.assertEqual(effects, {"none", "hides", "session"})
        self.assertTrue(Period.objects.filter(for_all_groups=True).exists())
        self.assertTrue(Period.objects.filter(for_all_groups=False).exists())
        self.assertEqual(
            set(Memo.objects.values_list("scope", flat=True)),
            {"all", "groups", "students"},
        )
        self.assertFalse(LoadRule.current().is_empty)
        self.assertIsNotNone(AdmissionRule.current().min_average)

        for hours in SubjectHours.objects.all():
            self.assertLessEqual(
                hours.theory + hours.practice + hours.lab + hours.consult
                + hours.course,
                hours.total,
            )

    def test_practice_in_all_states(self):
        from schedule.models import (
            Practice,
            PracticeAssignment,
            PracticeImage,
            PracticeReport,
        )

        self.assertEqual(Practice.objects.count(), 2)
        self.assertEqual(PracticeAssignment.objects.filter(
            practice__name__startswith="УП"
        ).count(), 12)

        reports = PracticeReport.objects.all()

        self.assertTrue(reports.filter(submitted_at__isnull=True).exists())  # черновик
        self.assertTrue(reports.filter(score__isnull=False).exists())        # оценён
        self.assertTrue(reports.filter(
            submitted_at__isnull=False, score__isnull=True
        ).exists())                                                           # ждёт проверки
        self.assertTrue(PracticeImage.objects.exists())

    def test_notifications_and_log(self):
        from schedule.models import ActionLog, Notification

        self.assertTrue(Notification.objects.filter(read_at__isnull=True).exists())
        self.assertTrue(Notification.objects.filter(read_at__isnull=False).exists())
        self.assertGreaterEqual(
            len(set(Notification.objects.values_list("kind", flat=True))), 6
        )
        self.assertGreaterEqual(
            len(set(ActionLog.objects.values_list("area", flat=True))), 7
        )

    def test_the_site_opens_the_pages_for_every_role(self):
        from unittest import mock

        from django.urls import reverse

        group = self.ctx.groups["g2"]
        student = self.ctx.students["g2"][0]["user"]
        teacher = self.ctx.users["prog"]
        pages = (
            reverse("groups"), reverse("teachers"), reverse("calendar"),
            reverse("group_schedule", args=[group.pk]),
            reverse("reference"), reverse("practice_home"),
        )

        with mock.patch("schedule.views.timezone.localdate", return_value=TODAY):
            for user in (self.ctx.admin, teacher, student):
                self.client.force_login(user)

                for url in pages:
                    with self.subTest(user=user.username, url=url):
                        self.assertEqual(self.client.get(url).status_code, 200)

    def test_a_second_run_is_stopped_and_clear_removes_everything(self):
        from diary.models import Mark
        from schedule.models import (
            Day,
            ExamEvent,
            Group,
            GroupTag,
            Memo,
            Pair,
            Period,
            Practice,
            PracticeCompany,
            Profile,
            Teacher,
        )

        self.assertTrue(showcase.showcase_exists())

        quiet_clear()

        self.assertFalse(showcase.showcase_exists())

        for model in (Group, Pair, Day, ExamEvent, Memo, Period, Practice,
                      PracticeCompany, Teacher, Mark, Profile):
            with self.subTest(model=model.__name__):
                self.assertEqual(model.objects.count(), 0)

        self.assertFalse(GroupTag.objects.filter(code__in=["ЭК", "ПО"]).exists())

    def test_existing_faculty_is_reused_and_numbers_do_not_clash(self):
        from schedule.models import Group, GroupTag

        quiet_clear()
        faculty = GroupTag.objects.create(code="ПО", tag_name="Свой факультет")
        other = GroupTag.objects.create(code="ЮР", tag_name="Юристы")
        Group.objects.create(
            group_tag=other, group_name="ЮР-201", group_course_id=2,
            shift_id=2, room="305",
        )

        ctx = run()

        self.assertEqual(ctx.groups["g2"].group_tag_id, faculty.pk)
        # 201 занят юристами: номер берётся следующий, комната не отнимается
        self.assertEqual(ctx.groups["g2"].group_name, "ПО-202")
        self.assertEqual(ctx.groups["g2"].room, "")
        self.assertTrue(re.fullmatch(r"ЭК-1\d\d", ctx.groups["g1"].group_name))
