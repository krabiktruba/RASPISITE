"""Версии расписания группы: срок действия «с даты по дату» (раунд 69)."""

from datetime import date

from django.db import IntegrityError, transaction
from django.test import SimpleTestCase
from django.urls import reverse

from schedule.changes import group_days_by_number, teacher_conflict
from schedule.csv_io import _export_schedule
from schedule.models import SCHEDULE_FROM, Day, Semester, Weekday
from schedule.versions import (
    active_q,
    create_version,
    current_start,
    current_starts,
    delete_version,
    end_after_weeks,
    in_force,
    list_versions,
    overlap_q,
    range_text,
    set_range,
)
from schedule.weeks import week_kind

from .lessons import teacher_day_lessons
from .student_journal import held_lessons
from .tests import LESSON, LessonBase, make_pair, today_is

NOV2 = date(2026, 11, 2)  # понедельник
NOV1 = date(2026, 11, 1)


def spans(group_id):
    return [(v["start"], v["end"], v["count"]) for v in list_versions(group_id)]


class VersionCase(LessonBase):
    def setUp(self):
        self.gid = self.group.pk

    def split_at_november(self, pair=None):
        """Версия A (до 1 ноября) и B (с 2 ноября, пара pair)."""
        create_version(self.gid, SCHEDULE_FROM, NOV2, None)

        if pair is not None:
            Day.objects.filter(group=self.group, valid_from=NOV2).update(
                pair=pair
            )


class RangeHelperTests(SimpleTestCase):
    def test_end_after_weeks(self):
        self.assertEqual(
            end_after_weeks(date(2027, 1, 5), 4), date(2027, 2, 1)
        )
        self.assertEqual(
            end_after_weeks(date(2027, 1, 5), 1), date(2027, 1, 11)
        )

    def test_range_text(self):
        self.assertEqual(range_text(SCHEDULE_FROM, None), "без срока")
        self.assertEqual(
            range_text(date(2027, 1, 5), None), "с 05.01.2027"
        )
        self.assertEqual(
            range_text(date(2026, 9, 1), date(2026, 12, 20)),
            "01.09.2026 — 20.12.2026",
        )
        self.assertEqual(
            range_text(SCHEDULE_FROM, date(2026, 12, 20)),
            "с начала — 20.12.2026",
        )


class ModelTests(VersionCase):
    def test_old_rows_are_one_open_version(self):
        self.assertEqual(spans(self.gid), [(SCHEDULE_FROM, None, 1)])

    def test_active_and_in_force(self):
        row = Day.objects.get(group=self.group)
        row.valid_from, row.valid_to = date(2026, 9, 1), date(2026, 12, 20)
        row.save()

        for day, expected in (
            (date(2026, 8, 31), False), (date(2026, 9, 1), True),
            (date(2026, 12, 20), True), (date(2026, 12, 21), False),
        ):
            with self.subTest(day=day):
                self.assertEqual(in_force(row, day), expected)
                self.assertEqual(
                    Day.objects.filter(active_q(day)).exists(), expected
                )

    def test_open_end_is_always_active_after_start(self):
        row = Day.objects.get(group=self.group)
        row.valid_from = date(2026, 9, 1)
        row.save()

        self.assertTrue(in_force(row, date(2099, 1, 1)))
        self.assertFalse(in_force(row, date(2026, 8, 31)))

    def test_overlap_q(self):
        row = Day.objects.get(group=self.group)
        row.valid_from, row.valid_to = date(2026, 9, 1), date(2026, 9, 30)
        row.save()

        def hit(first, last):
            return Day.objects.filter(overlap_q(first, last)).exists()

        self.assertTrue(hit(date(2026, 9, 30), date(2026, 10, 5)))
        self.assertTrue(hit(date(2026, 8, 1), date(2026, 9, 1)))
        self.assertFalse(hit(date(2026, 10, 1), date(2026, 10, 5)))
        self.assertFalse(hit(date(2026, 8, 1), date(2026, 8, 31)))

    def test_same_slot_in_two_versions_is_allowed(self):
        row = Day.objects.get(group=self.group)

        Day.objects.create(
            group=self.group, pair=self.pair, pair_number=1,
            weekday=row.weekday, valid_from=NOV2,
        )

        self.assertEqual(Day.objects.filter(group=self.group).count(), 2)

    def test_same_slot_in_one_version_is_refused(self):
        row = Day.objects.get(group=self.group)

        with self.assertRaises(IntegrityError), transaction.atomic():
            Day.objects.create(
                group=self.group, pair=self.pair, pair_number=1,
                weekday=row.weekday,
            )

    def test_end_before_start_is_refused(self):
        row = Day.objects.get(group=self.group)

        with self.assertRaises(IntegrityError), transaction.atomic():
            Day.objects.create(
                group=self.group, pair=self.pair, pair_number=2,
                weekday=row.weekday, valid_from=NOV2, valid_to=NOV1,
            )


class CreateVersionTests(VersionCase):
    def test_copy_after_the_legacy_version_cuts_it(self):
        done, text = create_version(self.gid, SCHEDULE_FROM, NOV2, None)

        self.assertTrue(done)
        self.assertIn("заканчивается 01.11.2026", text)
        self.assertEqual(
            spans(self.gid),
            [(SCHEDULE_FROM, NOV1, 1), (NOV2, None, 1)],
        )

    def test_copy_copies_cells(self):
        create_version(self.gid, SCHEDULE_FROM, NOV2, None)

        old, new = (
            Day.objects.get(group=self.group, valid_from=start)
            for start in (SCHEDULE_FROM, NOV2)
        )

        self.assertEqual(
            (old.pair_id, old.pair_number, old.weekday_id, old.week),
            (new.pair_id, new.pair_number, new.weekday_id, new.week),
        )

    def test_weeks_in_the_middle_keep_a_tail(self):
        start = date(2027, 1, 5)

        create_version(self.gid, SCHEDULE_FROM, start, end_after_weeks(start, 4))

        self.assertEqual(
            spans(self.gid),
            [
                (SCHEDULE_FROM, date(2027, 1, 4), 1),
                (start, date(2027, 2, 1), 1),
                (date(2027, 2, 2), None, 1),
            ],
        )

    def test_end_is_taken_from_the_next_version(self):
        create_version(self.gid, SCHEDULE_FROM, date(2027, 3, 1), None)

        done, _ = create_version(
            self.gid, SCHEDULE_FROM, date(2027, 1, 11), None
        )

        self.assertTrue(done)
        self.assertEqual(
            [(s, e) for s, e, _ in spans(self.gid)],
            [
                (SCHEDULE_FROM, date(2027, 1, 10)),
                (date(2027, 1, 11), date(2027, 2, 28)),
                (date(2027, 3, 1), None),
            ],
        )

    def test_refusals(self):
        create_version(self.gid, SCHEDULE_FROM, date(2027, 3, 1), None)

        cases = (
            (SCHEDULE_FROM, NOV2, NOV1, "раньше её начала"),
            (SCHEDULE_FROM, date(2027, 3, 1), None, "уже есть"),
            (SCHEDULE_FROM, NOV2, date(2027, 3, 5), "заходит на следующую"),
            (date(2030, 1, 1), NOV2, None, "Такой версии"),
            (SCHEDULE_FROM, SCHEDULE_FROM, None, "слишком ранняя"),
        )

        for source, start, end, text in cases:
            with self.subTest(text=text):
                before = spans(self.gid)
                done, message = create_version(self.gid, source, start, end)

                self.assertFalse(done)
                self.assertIn(text, message)
                self.assertEqual(spans(self.gid), before)


class RangeAndDeleteTests(VersionCase):
    def test_set_range(self):
        done, text = set_range(
            self.gid, SCHEDULE_FROM, date(2026, 9, 1), date(2026, 12, 20)
        )

        self.assertTrue(done)
        self.assertIn("01.09.2026 — 20.12.2026", text)
        self.assertEqual(
            spans(self.gid), [(date(2026, 9, 1), date(2026, 12, 20), 1)]
        )

    def test_range_cannot_overlap_a_neighbour(self):
        self.split_at_november()

        done, text = set_range(self.gid, SCHEDULE_FROM, SCHEDULE_FROM, NOV2)

        self.assertFalse(done)
        self.assertIn("пересекается", text)

    def test_range_can_leave_a_gap(self):
        self.split_at_november()

        done, _ = set_range(
            self.gid, SCHEDULE_FROM, SCHEDULE_FROM, date(2026, 10, 25)
        )

        self.assertTrue(done)
        self.assertIsNone(self.lesson(date(2026, 10, 26)))
        self.assertIsNotNone(self.lesson(NOV2))

    def test_range_errors(self):
        self.assertFalse(
            set_range(self.gid, SCHEDULE_FROM, NOV2, NOV1)[0]
        )
        self.assertFalse(
            set_range(self.gid, date(2030, 1, 1), NOV2, None)[0]
        )

    def test_delete(self):
        self.split_at_november()

        done, text = delete_version(self.gid, NOV2)

        self.assertTrue(done)
        self.assertIn("записей: 1", text)
        self.assertEqual(len(spans(self.gid)), 1)

    def test_the_only_version_stays(self):
        done, text = delete_version(self.gid, SCHEDULE_FROM)

        self.assertFalse(done)
        self.assertIn("Единственную", text)
        self.assertEqual(len(spans(self.gid)), 1)

    def test_deleting_a_missing_version(self):
        self.assertFalse(delete_version(self.gid, NOV2)[0])


class CurrentStartTests(VersionCase):
    def setUp(self):
        super().setUp()
        self.split_at_november()

    def test_active_today_wins(self):
        self.assertEqual(current_start(self.gid, date(2026, 10, 1)), SCHEDULE_FROM)
        self.assertEqual(current_start(self.gid, date(2026, 12, 1)), NOV2)

    def test_gap_takes_the_next_one_then_the_last(self):
        set_range(self.gid, SCHEDULE_FROM, SCHEDULE_FROM, date(2026, 10, 25))
        set_range(self.gid, NOV2, NOV2, date(2026, 12, 20))

        self.assertEqual(current_start(self.gid, date(2026, 10, 30)), NOV2)
        self.assertEqual(current_start(self.gid, date(2027, 2, 1)), NOV2)

    def test_no_rows_means_legacy_start(self):
        self.assertEqual(
            current_start(self.stranger.profile.group_id, LESSON), SCHEDULE_FROM
        )

    def test_current_starts_for_many_groups(self):
        other = self.stranger.profile.group
        Day.objects.create(
            group=other, pair=self.pair, pair_number=1,
            weekday=Weekday.objects.get(pk=2),
        )

        result = current_starts([self.gid, other.pk, 99999], date(2026, 12, 1))

        self.assertEqual(result, {self.gid: NOV2, other.pk: SCHEDULE_FROM})


class ReaderTests(VersionCase):
    """Все, кто читает расписание по дате, видят версию этого дня."""

    def setUp(self):
        super().setUp()
        self.physics = make_pair(self.group, self.other_teacher, "Физика")
        self.split_at_november(self.physics)

    def test_week_lessons(self):
        self.assertEqual(self.lesson(LESSON)["subject"], "Математика")
        self.assertEqual(self.lesson(NOV2)["subject"], "Физика")

    def test_gap_has_no_lessons(self):
        set_range(self.gid, SCHEDULE_FROM, SCHEDULE_FROM, date(2026, 10, 18))

        self.assertIsNone(self.lesson(LESSON))
        self.assertIsNotNone(self.lesson(NOV2))

    def test_semester_journal_follows_the_versions(self):
        semester = Semester.objects.create(
            semester_number=1, start_date=date(2026, 9, 1),
            end_date=date(2026, 12, 25),
        )

        by_pair = held_lessons(self.gid, semester)

        self.assertEqual(len(by_pair[self.pair.pk]), 8)
        self.assertEqual(len(by_pair[self.physics.pk]), 8)
        self.assertLess(
            max(lesson["day"] for lesson in by_pair[self.pair.pk]), NOV2
        )
        self.assertGreaterEqual(
            min(lesson["day"] for lesson in by_pair[self.physics.pk]), NOV2
        )

    def test_teacher_day_lessons(self):
        self.assertEqual(
            [
                lesson["pair_id"]
                for lesson in teacher_day_lessons(self.teacher.pk, LESSON)
            ],
            [self.pair.pk],
        )
        self.assertEqual(
            teacher_day_lessons(self.other_teacher.pk, LESSON), []
        )
        self.assertEqual(
            [
                lesson["pair_id"]
                for lesson in teacher_day_lessons(self.other_teacher.pk, NOV2)
            ],
            [self.physics.pk],
        )
        self.assertEqual(teacher_day_lessons(self.teacher.pk, NOV2), [])

    def test_group_days_by_number(self):
        before = group_days_by_number(self.gid, 1, week_kind(LESSON), LESSON)
        after = group_days_by_number(self.gid, 1, week_kind(NOV2), NOV2)
        everything = group_days_by_number(self.gid, 1, week_kind(NOV2))

        self.assertEqual(before[1].pair_id, self.pair.pk)
        self.assertEqual(after[1].pair_id, self.physics.pk)
        self.assertEqual(len(everything), 1)

    def test_teacher_conflict(self):
        self.assertEqual(
            teacher_conflict(self.other_teacher.pk, NOV2, 1, []), "А-01"
        )
        self.assertIsNone(
            teacher_conflict(self.other_teacher.pk, LESSON, 1, [])
        )
        self.assertEqual(
            teacher_conflict(self.teacher.pk, LESSON, 1, []), "А-01"
        )
        self.assertIsNone(teacher_conflict(self.teacher.pk, NOV2, 1, []))

    def test_csv_export_takes_the_current_version(self):
        with today_is(date(2026, 10, 20)):
            rows = _export_schedule()

        self.assertEqual([row[3] for row in rows], ["Математика"])

        with today_is(date(2026, 11, 5)):
            rows = _export_schedule()

        self.assertEqual([row[3] for row in rows], ["Физика"])

    def test_schedule_pages_open_for_both_versions(self):
        self.client.force_login(self.admin)

        for day in (LESSON, NOV2):
            with self.subTest(day=day), today_is(day):
                response = self.client.get(
                    reverse("group_schedule", kwargs={"group_id": self.gid}),
                    {"date": day.isoformat()},
                )

                self.assertEqual(response.status_code, 200)


class EditorTests(VersionCase):
    def setUp(self):
        super().setUp()
        self.physics = make_pair(self.group, self.other_teacher, "Физика")
        self.client.force_login(self.admin)

    def edit_url(self, start=None):
        url = reverse("group_edit", kwargs={"group_id": self.gid})

        return f"{url}?from={start.isoformat()}" if start else url

    def versions_url(self):
        return reverse("group_versions", kwargs={"group_id": self.gid})

    def act(self, **data):
        return self.client.post(self.versions_url(), data)

    def test_panel_shows_the_legacy_version(self):
        with today_is(LESSON):
            response = self.client.get(self.edit_url())

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["version_chips"]), 1)
        self.assertTrue(response.context["version_legacy"])
        self.assertContains(response, "Версии расписания")
        self.assertContains(response, "без срока")

    def test_unknown_version_falls_back_to_the_current_one(self):
        self.split_at_november()

        with today_is(NOV2):
            response = self.client.get(self.edit_url() + "?from=junk")

        self.assertEqual(response.context["version_start"], NOV2)

        with today_is(NOV2):
            response = self.client.get(self.edit_url(date(2031, 1, 1)))

        self.assertEqual(response.context["version_start"], NOV2)

    def test_editor_shows_the_chosen_version(self):
        self.split_at_november(self.physics)

        old = self.client.get(self.edit_url(SCHEDULE_FROM))
        new = self.client.get(self.edit_url(NOV2))

        def selected(response):
            return {
                row["field"]: row["selected"]
                for day in response.context["edit_days"]
                for row in day["rows"]
            }["cell_1_1"]

        self.assertEqual(selected(old), self.pair.pk)
        self.assertEqual(selected(new), self.physics.pk)
        self.assertEqual(
            [chip["selected"] for chip in new.context["version_chips"]],
            [False, True],
        )

    def test_saving_changes_only_the_chosen_version(self):
        self.split_at_november()

        response = self.client.post(
            self.edit_url(NOV2), {"cell_1_1": str(self.physics.pk)}
        )

        self.assertRedirects(
            response, self.edit_url(NOV2), fetch_redirect_response=False
        )
        old = Day.objects.get(group=self.group, valid_from=SCHEDULE_FROM)
        new = Day.objects.get(group=self.group, valid_from=NOV2)

        self.assertEqual(old.pair_id, self.pair.pk)
        self.assertEqual(new.pair_id, self.physics.pk)

    def test_new_cell_gets_the_range_of_its_version(self):
        self.split_at_november()
        set_range(self.gid, NOV2, NOV2, date(2026, 12, 20))

        self.client.post(self.edit_url(NOV2), {
            "cell_1_1": str(self.pair.pk), "cell_2_1": str(self.physics.pk),
        })

        added = Day.objects.get(group=self.group, weekday_id=2)

        self.assertEqual((added.valid_from, added.valid_to), (NOV2, date(2026, 12, 20)))

    def test_clearing_a_cell_in_one_version_keeps_the_other(self):
        self.split_at_november()

        self.client.post(self.edit_url(NOV2), {})

        self.assertTrue(
            Day.objects.filter(group=self.group, valid_from=SCHEDULE_FROM).exists()
        )
        self.assertFalse(
            Day.objects.filter(group=self.group, valid_from=NOV2).exists()
        )

    def test_create_with_weeks(self):
        response = self.act(
            action="create", **{"from": SCHEDULE_FROM.isoformat()},
            start="2027-01-05", weeks="4",
        )

        self.assertRedirects(
            response, self.edit_url(date(2027, 1, 5)),
            fetch_redirect_response=False,
        )
        self.assertEqual(len(spans(self.gid)), 3)

    def test_create_errors(self):
        for data, text in (
            ({"start": ""}, "Укажи дату"),
            ({"start": "2027-01-05", "weeks": "0"}, "от 1 до"),
            ({"start": "2027-01-05", "weeks": "9999"}, "от 1 до"),
            ({"start": "2027-01-05", "end": "2027-01-01"}, "раньше"),
        ):
            with self.subTest(text=text):
                response = self.act(
                    action="create", **{"from": SCHEDULE_FROM.isoformat()},
                    **data,
                )
                page = self.client.get(response["Location"])

                self.assertContains(page, text)
                self.assertEqual(len(spans(self.gid)), 1)

    def test_range_action(self):
        self.act(
            action="range", **{"from": SCHEDULE_FROM.isoformat()},
            start="2026-09-01", end="2026-12-20",
        )

        self.assertEqual(
            spans(self.gid), [(date(2026, 9, 1), date(2026, 12, 20), 1)]
        )

    def test_empty_start_means_from_the_beginning(self):
        self.act(action="range", **{"from": SCHEDULE_FROM.isoformat()},
                 start="2026-09-01", end="")
        self.assertEqual(spans(self.gid), [(date(2026, 9, 1), None, 1)])

        self.act(action="range", **{"from": "2026-09-01"}, start="", end="")

        self.assertEqual(spans(self.gid), [(SCHEDULE_FROM, None, 1)])

    def test_not_a_date_in_range_is_refused(self):
        self.act(action="range", **{"from": SCHEDULE_FROM.isoformat()},
                 start="завтра", end="")

        self.assertEqual(spans(self.gid), [(SCHEDULE_FROM, None, 1)])

    def test_delete_action(self):
        self.split_at_november()

        self.act(action="delete", **{"from": NOV2.isoformat()})

        self.assertEqual(len(spans(self.gid)), 1)

    def test_unknown_action_and_get(self):
        self.act(action="boom", **{"from": SCHEDULE_FROM.isoformat()})

        self.assertEqual(len(spans(self.gid)), 1)
        self.assertEqual(self.client.get(self.versions_url()).status_code, 302)

    def test_students_and_teachers_cannot_change_versions(self):
        for user in (self.anna, self.teacher_user):
            with self.subTest(user=user.username):
                self.client.force_login(user)

                response = self.act(
                    action="create", **{"from": SCHEDULE_FROM.isoformat()},
                    start="2027-01-05", weeks="2",
                )

                self.assertEqual(response.status_code, 403)
                self.assertEqual(len(spans(self.gid)), 1)

    def test_migration_declares_the_new_fields(self):
        import schedule.migrations as package

        path = package.__path__[0] + "/0008_day_validity.py"

        with open(path, encoding="utf-8") as handle:
            text = handle.read()

        for needle in (
            '"valid_from"', '"valid_to"', "0007_pair_grading",
            "unique_group_weekday_pair_week_from", "day_valid_range",
            '"unique_group_weekday_pair_week"',
        ):
            self.assertIn(needle, text)
