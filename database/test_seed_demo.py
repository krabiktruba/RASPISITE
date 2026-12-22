"""Проверки чистой логики скрипта демо-данных (seed_demo.py).

С базой тесты не работают: проверяются придуманные колледж, расписание,
замены и оценки. Скрипт пишет в базу только при запуске из командной строки.
"""

import io
import random
from collections import Counter, defaultdict
from contextlib import redirect_stderr
from datetime import date, time, timedelta

from django.test import SimpleTestCase

from database import seed_demo as seed

TODAY = date(2026, 11, 17)
SEMESTER_START = date(2026, 9, 1)
HOLIDAYS = {date(2026, 12, 16), date(2026, 12, 17)}


def monday(day):
    return day - timedelta(days=day.weekday())


def kind_of(day):
    weeks = (monday(day) - monday(SEMESTER_START)).days // 7

    return 1 if weeks % 2 == 0 else 2


def school_day(day):
    return day.isoweekday() != 7 and day not in HOLIDAYS


def make_plan(size="medium", seed_value=11, **kwargs):
    return seed.plan_college(
        random.Random(seed_value), seed.SIZES[size], 4, **kwargs
    )


class DemoPlanTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.plan = make_plan()

    def test_sizes(self):
        plan = self.plan
        self.assertEqual(len(plan.groups), 6 * 4 * 2)
        self.assertGreaterEqual(len(plan.students), len(plan.groups) * 18)
        self.assertGreater(len(plan.teachers), 40)

    def test_group_names_follow_the_site_format(self):
        from schedule.group_names import check_group_name

        for group in self.plan.groups:
            self.assertEqual(
                check_group_name(group.name, group.course), group.name
            )

        names = [g.name for g in self.plan.groups]
        self.assertEqual(len(names), len(set(names)))

    def test_rooms_are_unique(self):
        rooms = [g.room for g in self.plan.groups]
        self.assertEqual(len(rooms), len(set(rooms)))

    def test_both_shifts_are_used(self):
        self.assertEqual({g.shift for g in self.plan.groups}, {1, 2})

    def test_curriculum_has_no_repeated_subjects(self):
        for group in self.plan.groups:
            self.assertEqual(len(group.subjects), len(set(group.subjects)))

    def test_cells_follow_the_database_rules(self):
        cells = defaultdict(list)

        for slot in self.plan.slots:
            self.assertTrue(1 <= slot.number <= 4)
            self.assertTrue(1 <= slot.weekday <= 6)
            self.assertIn(slot.week, (0, 1, 2))
            cells[(slot.group, slot.weekday, slot.number)].append(slot.week)

        for weeks in cells.values():
            # Уникальность (группа, день, номер, неделя) и правило ячейки:
            # либо одна пара на каждую неделю, либо верхняя плюс нижняя
            self.assertEqual(len(weeks), len(set(weeks)))

            if len(weeks) > 1:
                self.assertEqual(sorted(weeks), [1, 2])

    def test_at_most_one_split_cell_per_group_per_day(self):
        split = defaultdict(set)

        for slot in self.plan.slots:
            if slot.week != 0:
                split[(slot.group, slot.weekday)].add(slot.number)

        self.assertTrue(split)

        for numbers in split.values():
            self.assertEqual(len(numbers), 1)

    def test_has_split_cells_and_special_rooms(self):
        slots = self.plan.slots
        self.assertTrue(any(s.week == 1 for s in slots))
        self.assertTrue(any(s.week == 2 for s in slots))
        self.assertTrue(any(s.room == seed.SPORT_ROOM for s in slots))

    def test_slots_use_only_pairs_of_their_group(self):
        for slot in self.plan.slots:
            self.assertIn(slot.group, self.plan.pairs[slot.key].groups)

    def test_no_teacher_is_in_two_places(self):
        cells = defaultdict(list)

        for slot in self.plan.slots:
            teacher = self.plan.pairs[slot.key].teacher
            cells[(teacher, slot.weekday, slot.number)].append(slot)

        for items in cells.values():
            for i, first in enumerate(items):
                for second in items[i + 1:]:
                    if first.key != second.key:
                        self.assertFalse(
                            seed.weeks_compatible(first.week, second.week)
                        )

    def test_teacher_load_is_reasonable(self):
        loads = Counter()

        for slot in self.plan.slots:
            loads[self.plan.pairs[slot.key].teacher] += 1

        self.assertLessEqual(max(loads.values()), 24)

    def test_most_planned_cells_are_filled(self):
        stats = seed.schedule_stats(self.plan)
        self.assertGreater(stats["placed"], stats["wanted"] * 0.75)
        self.assertGreaterEqual(stats["lowest"], 10)

    def test_every_group_has_a_curator_who_teaches_there(self):
        for group in self.plan.groups:
            teachers = {
                self.plan.pairs[(group.spec, group.course, s)].teacher
                for s in group.subjects
            }
            self.assertIn(group.curator, teachers)

    def test_duties_are_valid(self):
        seen = set()

        for shift, weekday, teacher in self.plan.duties:
            self.assertIn(shift, (1, 2))
            self.assertTrue(1 <= weekday <= 6)
            self.assertNotIn((shift, weekday, teacher), seen)
            seen.add((shift, weekday, teacher))

    def test_logins_are_gmail_style(self):
        from schedule.gmail import normalize_gmail

        logins = [seed.ADMIN_LOGIN]
        logins += [t.login for t in self.plan.teachers]
        logins += [s.login for s in self.plan.students]

        for login in logins:
            self.assertEqual(normalize_gmail(login), login)

        self.assertEqual(len(logins), len(set(logins)))

    def test_login_pattern_matches_all_demo_logins(self):
        import re

        pattern = re.compile(seed.DEMO_LOGIN_REGEX)

        for login in (seed.ADMIN_LOGIN, self.plan.teachers[0].login,
                      self.plan.students[0].login):
            self.assertTrue(pattern.match(login))

        self.assertFalse(pattern.match("demonstrator@gmail.com"))
        self.assertFalse(pattern.match("ivanov@gmail.com"))

    def test_descriptions_fit_the_limit(self):
        from schedule.limits import DESCRIPTION_MAX, ROOM_MAX

        for pair in self.plan.pairs.values():
            self.assertLessEqual(len(pair.description), DESCRIPTION_MAX)
            self.assertLessEqual(len(pair.room), ROOM_MAX)

    def test_same_seed_gives_the_same_college(self):
        again = make_plan()
        self.assertEqual(
            [g.name for g in self.plan.groups], [g.name for g in again.groups]
        )
        self.assertEqual(len(self.plan.slots), len(again.slots))

    def test_other_seed_gives_other_college(self):
        other = make_plan(seed_value=12)
        self.assertNotEqual(
            [t.person.full for t in self.plan.teachers],
            [t.person.full for t in other.teachers],
        )

    def test_small_size(self):
        plan = make_plan("small")
        self.assertEqual(len(plan.groups), 3 * 4)
        self.assertEqual({g.shift for g in plan.groups}, {1, 2})

    def test_existing_names_and_rooms_are_avoided(self):
        plan = make_plan(
            "small", reserved_names={"ПО-101", "ПО-102"},
            reserved_rooms={"101", " 201 "},
        )
        names = {g.name for g in plan.groups}
        rooms = {g.room for g in plan.groups}
        self.assertNotIn("ПО-101", names)
        self.assertIn("ПО-103", names)
        self.assertNotIn("101", rooms)
        self.assertNotIn("201", rooms)

    def test_existing_people_are_avoided(self):
        first = make_plan("small")
        taken = {t.person.full for t in first.teachers}
        again = make_plan("small", taken_people=taken)
        names = {t.person.full for t in again.teachers}
        self.assertFalse(names & taken)


class DemoChangesTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.rng = random.Random(5)
        cls.plan = seed.plan_college(cls.rng, seed.SIZES["medium"], 4)
        cls.changes = seed.plan_changes(
            cls.plan, cls.rng, TODAY, kind_of, school_day
        )

    def active(self, group, day):
        kind = kind_of(day)

        return {
            s.number: s for s in self.plan.slots
            if s.group == group and s.weekday == day.isoweekday()
            and s.week in (0, kind)
        }

    def test_all_three_kinds_exist(self):
        kinds = Counter(c["type"] for c in self.changes)
        self.assertGreater(kinds["CANCEL"], 10)
        self.assertGreater(kinds["REPLACE"], 10)
        self.assertGreater(kinds["MOVE"], 0)

    def test_every_change_points_at_a_real_lesson(self):
        for change in self.changes:
            self.assertTrue(school_day(change["date"]))
            slot = self.active(change["group"], change["date"]).get(
                change["number"]
            )
            self.assertIsNotNone(slot)
            self.assertEqual(slot.key, change["key"])

    def test_one_change_per_lesson(self):
        cells = [
            (c["group"], c["date"], c["number"]) for c in self.changes
        ]
        self.assertEqual(len(cells), len(set(cells)))

    def test_changes_are_around_today(self):
        for change in self.changes:
            self.assertLessEqual(abs((change["date"] - TODAY).days), 14)

    def test_replacement_teacher_is_free(self):
        used = set()

        for change in self.changes:
            if change["type"] != "REPLACE":
                continue

            teacher = change["teacher"]
            self.assertNotEqual(
                teacher, self.plan.pairs[change["key"]].teacher
            )
            self.assertTrue(seed.teacher_free_on(
                self.plan.busy, teacher, change["date"].isoweekday(),
                change["number"], kind_of(change["date"]),
            ))
            token = (change["date"], change["number"], teacher)
            self.assertNotIn(token, used)
            used.add(token)

    def test_move_goes_to_a_free_cell_later(self):
        targets = []

        for change in self.changes:
            if change["type"] != "MOVE":
                continue

            new_day = change["new_date"]
            self.assertGreater(new_day, change["date"])
            self.assertTrue(school_day(new_day))
            self.assertNotIn(
                change["new_number"], self.active(change["group"], new_day)
            )
            targets.append(
                (change["group"], new_day, change["new_number"])
            )

        self.assertEqual(len(targets), len(set(targets)))


class DemoMarksTests(SimpleTestCase):
    def setUp(self):
        self.rng = random.Random(3)
        self.students = [
            seed.StudentPlan(
                i, 0, seed.Person("Тестов", "Тест", "Тестович", False),
                ability=75, skip=0.1,
            )
            for i in range(200)
        ]

    def test_nothing_without_marks_or_attendance(self):
        self.assertEqual(
            seed.lesson_marks(self.rng, self.students, TODAY, False, False),
            [],
        )

    def test_scores_and_absences(self):
        kinds = Counter()

        for _ in range(10):
            for student, kind, score in seed.lesson_marks(
                self.rng, self.students, TODAY, True, True
            ):
                kinds[kind] += 1

                if kind == "score":
                    self.assertTrue(20 <= score <= 100)
                else:
                    self.assertIsNone(score)

        self.assertGreater(kinds["score"], kinds["absent"] * 3)
        self.assertGreater(kinds["absent"], 0)

    def test_attendance_only_has_no_scores(self):
        for _ in range(10):
            for _, kind, _ in seed.lesson_marks(
                self.rng, self.students, TODAY, True, False
            ):
                self.assertNotEqual(kind, "score")

    def test_illness_overrides_everything(self):
        self.students[0].ill_days.add(TODAY)
        result = dict(
            (s.idx, kind) for s, kind, _ in seed.lesson_marks(
                self.rng, self.students, TODAY, True, True
            )
        )
        self.assertEqual(result[0], "ill")

    def test_illness_spells_are_short(self):
        seed.prepare_students(
            self.rng, self.students,
            [TODAY - timedelta(days=i) for i in range(1, 30)],
        )
        sick = [s for s in self.students if s.ill_days]
        self.assertTrue(sick)

        for student in sick:
            self.assertLessEqual(len(student.ill_days), 6)


class DemoHelpersTests(SimpleTestCase):
    def test_female_forms(self):
        self.assertEqual(seed.female_surname("Фёдоров"), "Фёдорова")
        self.assertEqual(seed.female_surname("Сейтказин"), "Сейтказина")
        self.assertEqual(seed.female_surname("Кравченко"), "Кравченко")
        self.assertEqual(seed.female_surname("Ким"), "Ким")

    def test_female_patronymic(self):
        taken = set()
        rng = random.Random(1)

        for _ in range(80):
            person = seed.make_person(rng, taken)

            if person.female:
                self.assertTrue(person.patronymic.endswith("вна"))
            else:
                self.assertTrue(person.patronymic.endswith("вич"))

    def test_semesters_are_consecutive_and_do_not_overlap(self):
        spans = [seed.semester_dates(n, 2026) for n in range(1, 9)]

        for start, end in spans:
            self.assertLess(start, end)

        for first, second in zip(spans, spans[1:]):
            self.assertLess(first[1], second[0])

        # Седьмой семестр — осень 2026, восьмой — весна 2027
        self.assertEqual(spans[6][0], date(2026, 9, 1))
        self.assertEqual(spans[7][1], date(2027, 5, 28))

    def test_pair_times(self):
        pairs, gaps = seed.pair_times(time(8, 30), 4)
        self.assertEqual(len(pairs), 4)
        self.assertEqual(len(gaps), 3)
        self.assertEqual(pairs[0][0], time(8, 30))

        for (_, end), (start, nxt) in zip(pairs, gaps):
            self.assertEqual(end, start)

        for (_, end), (start, _) in zip(gaps, pairs[1:]):
            self.assertEqual(end, start)

    def test_arguments(self):
        args = seed.parse_args([])
        self.assertEqual((args.size, args.weeks, args.seed), ("medium", 6, 2026))
        args = seed.parse_args(["--size", "large", "--weeks", "0"])
        self.assertEqual((args.size, args.weeks), ("large", 0))

        # argparse печатает ошибку в stderr; в тестах это шум
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                seed.parse_args(["--weeks", "99"])

            with self.assertRaises(SystemExit):
                seed.parse_args(["--size", "huge"])
