"""Допуск, пересдача и экзаменационная оценка (раунд 73)."""

from datetime import date

from django.test import SimpleTestCase
from django.urls import reverse

from schedule.actionlog import acting_as
from schedule.context import zone_of
from schedule.limits import LAST_PAIR
from schedule.models import (
    EXAM_CONSULT,
    EXAM_CREDIT,
    EXAM_DEFENSE,
    EXAM_QUALIFYING,
    EXAM_RETAKE,
    GRADING_CREDIT,
    NOTE_EXAM,
    ActionLog,
    Notification,
)

from .exam_results import (
    MODE_CREDIT,
    MODE_NONE,
    MODE_SCORE,
    add_to_retake,
    auto_admission,
    clean_note,
    event_rows,
    history,
    parse_result,
    remove_from_retake,
    result_mode,
    result_type,
    retake_candidates,
    rule_text,
    save_admission,
    save_results,
)
from .grade_types import EXAM, RETAKE, type_by_code
from .grading import Scale
from .models import (
    MARK_ABSENT,
    MARK_FAIL,
    MARK_PASS,
    MARK_SCORE,
    AdmissionRule,
    ExamEntry,
    GradeType,
    Mark,
    SubjectClosure,
)
from .student_journal import pair_result, student_marks
from .student_overall import semester_results
from .test_exams import EXAM_DAY, TODAY, ExamBase
from .tests import today_is

RETAKE_DAY = date(2026, 10, 28)  # среда, внутри сессии
NEXT_DAY = date(2026, 10, 21)
AFTER_DAY = date(2026, 10, 29)


class ParseTests(SimpleTestCase):
    def test_empty(self):
        self.assertEqual(parse_result("", MODE_SCORE), (None, None, ""))
        self.assertEqual(parse_result("   ", MODE_CREDIT), (None, None, ""))
        self.assertEqual(parse_result(None, MODE_SCORE), (None, None, ""))

    def test_scores(self):
        self.assertEqual(parse_result("85", MODE_SCORE), (MARK_SCORE, 85, ""))
        self.assertEqual(parse_result(" 7 5 ", MODE_SCORE), (MARK_SCORE, 75, ""))
        self.assertEqual(parse_result("0", MODE_SCORE), (MARK_SCORE, 0, ""))
        self.assertEqual(parse_result("100", MODE_SCORE), (MARK_SCORE, 100, ""))

    def test_bad_scores(self):
        for text in ("101", "-5", "8,5", "abc", "з"):
            with self.subTest(text=text):
                kind, score, error = parse_result(text, MODE_SCORE)

                self.assertIsNone(kind)
                self.assertIsNone(score)
                self.assertTrue(error)

    def test_absent_in_both_modes(self):
        for mode in (MODE_SCORE, MODE_CREDIT):
            for text in ("н", "Н", "n"):
                with self.subTest(mode=mode, text=text):
                    self.assertEqual(
                        parse_result(text, mode), (MARK_ABSENT, None, "")
                    )

    def test_credit_words(self):
        for text in ("з", "З", "зачтено", "+"):
            self.assertEqual(
                parse_result(text, MODE_CREDIT), (MARK_PASS, None, "")
            )

        for text in ("нз", "НЗ", "н з", "-", "Не зачтено"):
            self.assertEqual(
                parse_result(text, MODE_CREDIT), (MARK_FAIL, None, "")
            )

    def test_numbers_are_refused_in_credit_mode(self):
        self.assertTrue(parse_result("85", MODE_CREDIT)[2])


class RuleTests(ExamBase):
    def test_the_rule_is_created_once_with_defaults(self):
        first = AdmissionRule.current()
        second = AdmissionRule.current()

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(AdmissionRule.objects.count(), 1)
        self.assertEqual(first.pass_score, 50)
        self.assertIsNone(first.min_average)
        self.assertIsNone(first.max_absences)

    def test_empty_rule_admits_everybody(self):
        self.assertEqual(auto_admission(AdmissionRule(), 5.0, 99), (True, ""))

    def test_low_average(self):
        rule = AdmissionRule(min_average=50)
        ok, reason = auto_admission(rule, 42.5, 0)

        self.assertFalse(ok)
        self.assertIn("42,5", reason)
        self.assertIn("50", reason)

    def test_average_on_the_border_is_enough(self):
        self.assertTrue(auto_admission(AdmissionRule(min_average=50), 50, 0)[0])

    def test_no_marks_is_not_a_reason_to_refuse(self):
        self.assertTrue(auto_admission(AdmissionRule(min_average=50), None, 0)[0])

    def test_absences(self):
        rule = AdmissionRule(max_absences=3)

        self.assertTrue(auto_admission(rule, None, 3)[0])

        ok, reason = auto_admission(rule, None, 4)

        self.assertFalse(ok)
        self.assertIn("пропусков 4", reason)

    def test_zero_absences_allowed_means_no_absences(self):
        self.assertFalse(auto_admission(AdmissionRule(max_absences=0), None, 1)[0])

    def test_both_reasons(self):
        ok, reason = auto_admission(
            AdmissionRule(min_average=60, max_absences=1), 40, 5
        )

        self.assertFalse(ok)
        self.assertIn("; ", reason)

    def test_rule_text(self):
        self.assertIn("не задано", rule_text(AdmissionRule()))
        self.assertIn("не ниже 60", rule_text(AdmissionRule(min_average=60)))
        self.assertIn("не больше 0", rule_text(AdmissionRule(max_absences=0)))

    def test_clean_note(self):
        self.assertEqual(clean_note("  болел   долго "), "болел долго")
        self.assertEqual(len(clean_note("я" * 500)), 200)
        self.assertEqual(clean_note(None), "")


class ModeTests(ExamBase):
    def test_modes(self):
        self.assertEqual(result_mode(self.event()), MODE_SCORE)
        self.assertEqual(
            result_mode(self.event(kind=EXAM_QUALIFYING, day=NEXT_DAY)), MODE_SCORE
        )
        self.assertEqual(
            result_mode(self.event(kind=EXAM_DEFENSE, day=date(2026, 10, 22))),
            MODE_SCORE,
        )
        self.assertEqual(
            result_mode(self.event(kind=EXAM_CREDIT, day=date(2026, 10, 23))),
            MODE_CREDIT,
        )
        self.assertEqual(
            result_mode(self.event(kind=EXAM_CONSULT, day=date(2026, 10, 26))),
            MODE_NONE,
        )

    def test_a_credit_subject_always_gets_credit_marks(self):
        self.physics.grading = GRADING_CREDIT
        self.physics.save()

        self.assertEqual(result_mode(self.event()), MODE_CREDIT)
        self.assertEqual(result_mode(self.event(kind=EXAM_RETAKE, day=RETAKE_DAY)), MODE_CREDIT)

    def test_types(self):
        self.assertEqual(result_type(self.event()).code, "exam")
        self.assertEqual(
            result_type(self.event(kind=EXAM_QUALIFYING, day=NEXT_DAY)).code, "exam"
        )
        self.assertEqual(
            result_type(self.event(kind=EXAM_DEFENSE, day=date(2026, 10, 22))).code,
            "coursework",
        )
        self.assertEqual(
            result_type(self.event(kind=EXAM_CREDIT, day=date(2026, 10, 23))).code,
            "credit",
        )
        self.assertEqual(
            result_type(self.event(kind=EXAM_RETAKE, day=RETAKE_DAY)).code,
            "retake",
        )

    def test_the_retake_type_is_hidden_and_weightless(self):
        item = type_by_code(RETAKE)

        self.assertTrue(item.is_hidden)
        self.assertEqual(item.weight, 0)
        self.assertEqual(type_by_code(RETAKE).pk, item.pk)
        self.assertEqual(GradeType.objects.filter(code=RETAKE).count(), 1)


class BestOfTests(ExamBase):
    def setUp(self):
        self.exam = type_by_code(EXAM)
        self.retake = type_by_code(RETAKE)
        self.scale = Scale()

    def buckets(self, exam=None, retake=None, regular=None):
        result = {}

        if exam is not None:
            self.scale.add(result, self.exam.pk, exam)

        if retake is not None:
            self.scale.add(result, self.retake.pk, retake)

        if regular is not None:
            self.scale.add(result, None, regular)

        return result

    def test_the_retake_has_no_share_of_its_own(self):
        self.assertNotIn(self.retake.pk, self.scale.weights)

    def test_a_better_retake_replaces_the_exam(self):
        self.assertEqual(self.scale.average(self.buckets(exam=40, retake=70)), 70)

    def test_a_worse_retake_changes_nothing(self):
        self.assertEqual(self.scale.average(self.buckets(exam=60, retake=30)), 60)

    def test_a_retake_without_an_exam_counts(self):
        self.assertEqual(self.scale.average(self.buckets(retake=55)), 55)

    def test_only_an_exam(self):
        self.assertEqual(self.scale.average(self.buckets(exam=48)), 48)

    def test_with_regular_marks(self):
        value = self.scale.average(self.buckets(exam=40, retake=70, regular=80))

        self.assertAlmostEqual(value, (20 * 80 + 50 * 70) / 70)

    def test_the_exam_is_no_longer_missing_after_a_retake(self):
        self.assertIn("Экзамен", self.scale.missing(self.buckets(regular=80)))
        self.assertNotIn(
            "Экзамен", self.scale.missing(self.buckets(regular=80, retake=60))
        )

    def test_the_final_grade_in_the_students_summary(self):
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=EXAM_DAY,
            pair_number=LAST_PAIR, kind=MARK_SCORE, score=40, grade_type=self.exam,
        )
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=RETAKE_DAY,
            pair_number=LAST_PAIR, kind=MARK_SCORE, score=70, grade_type=self.retake,
        )
        result = semester_results(self.anna)
        subjects = result["courses"][0]["semesters"][0]["subjects"]

        self.assertEqual(subjects[0]["final"], 70)


class HistoryTests(ExamBase):
    def put(self, student, day, score=None, kind=MARK_SCORE, number=1,
            grade_type=None):
        return Mark.objects.create(
            student=student, pair=self.physics, lesson_date=day,
            pair_number=number, kind=kind, score=score, grade_type=grade_type,
        )

    def test_average_and_absences(self):
        self.put(self.anna, date(2026, 10, 13), 80)
        self.put(self.anna, date(2026, 10, 14), 60)
        self.put(self.anna, date(2026, 10, 15), kind=MARK_ABSENT)
        self.put(self.anna, date(2026, 10, 16), kind=MARK_ABSENT)
        found = history(self.event(), [self.anna.pk, self.boris.pk])

        self.assertEqual(found[self.anna.pk], (70, 2))
        self.assertEqual(found[self.boris.pk], (None, 0))

    def test_the_event_day_and_later_are_not_counted(self):
        self.put(self.anna, EXAM_DAY, 10)
        self.put(self.anna, NEXT_DAY, 10)

        self.assertEqual(history(self.event(), [self.anna.pk])[self.anna.pk], (None, 0))

    def test_previous_semesters_are_not_counted(self):
        self.put(self.anna, date(2026, 8, 20), 10)

        self.assertEqual(history(self.event(), [self.anna.pk])[self.anna.pk], (None, 0))

    def test_exam_scores_and_exam_absences_are_not_counted(self):
        exam = type_by_code(EXAM)
        self.put(self.anna, date(2026, 10, 13), 90)
        self.put(self.anna, date(2026, 10, 14), 10, grade_type=exam)
        self.put(self.anna, date(2026, 10, 15), kind=MARK_ABSENT, grade_type=exam)
        found = history(self.event(), [self.anna.pk])[self.anna.pk]

        self.assertEqual(found, (90, 0))

    def test_sick_leave_is_not_an_absence(self):
        self.put(self.anna, date(2026, 10, 13), kind="ill")

        self.assertEqual(history(self.event(), [self.anna.pk])[self.anna.pk][1], 0)

    def test_other_subjects_are_not_counted(self):
        Mark.objects.create(
            student=self.anna, pair=self.pair, lesson_date=date(2026, 10, 13),
            pair_number=1, kind=MARK_SCORE, score=10,
        )

        self.assertEqual(history(self.event(), [self.anna.pk])[self.anna.pk], (None, 0))


class RowTests(ExamBase):
    def rows(self, event=None):
        return {row["id"]: row for row in event_rows(event or self.event())}

    def test_all_students_of_the_group_by_alphabet(self):
        rows = event_rows(self.event())

        self.assertEqual(
            [row["id"] for row in rows],
            [self.boris.pk, self.vera.pk, self.anna.pk],
        )
        self.assertIn("Борисов", rows[0]["name"])

    def test_students_of_other_groups_and_staff_are_absent(self):
        ids = {row["id"] for row in event_rows(self.event())}

        self.assertNotIn(self.stranger.pk, ids)
        self.assertNotIn(self.admin.pk, ids)

    def test_everybody_is_admitted_without_rules(self):
        self.assertTrue(all(row["admitted"] for row in event_rows(self.event())))

    def test_the_rule_refuses_a_weak_student(self):
        rule = AdmissionRule.current()
        rule.min_average = 60
        rule.save()
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=date(2026, 10, 13),
            pair_number=1, kind=MARK_SCORE, score=40,
        )
        rows = self.rows()

        self.assertFalse(rows[self.anna.pk]["admitted"])
        self.assertFalse(rows[self.anna.pk]["can_grade"])
        self.assertIn("40,0", rows[self.anna.pk]["reason"])
        self.assertEqual(rows[self.anna.pk]["average"], "40,0")
        self.assertTrue(rows[self.boris.pk]["admitted"])

    def test_a_manual_decision_wins(self):
        rule = AdmissionRule.current()
        rule.max_absences = 0
        rule.save()
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=date(2026, 10, 13),
            pair_number=1, kind=MARK_ABSENT,
        )
        event = self.event()

        self.assertFalse(self.rows(event)[self.anna.pk]["admitted"])

        ExamEntry.objects.create(event=event, student=self.anna, admitted=True)
        row = self.rows(event)[self.anna.pk]

        self.assertTrue(row["admitted"])
        self.assertTrue(row["overridden"])
        self.assertEqual(row["override"], "yes")
        self.assertFalse(row["auto_ok"])

    def test_a_manual_refusal(self):
        event = self.event()
        ExamEntry.objects.create(
            event=event, student=self.boris, admitted=False, note="долги"
        )
        row = self.rows(event)[self.boris.pk]

        self.assertFalse(row["admitted"])
        self.assertEqual(row["override"], "no")
        self.assertEqual(row["note"], "долги")

    def test_a_defense_needs_admission_but_a_retake_lists_only_entries(self):
        defense = self.event(kind=EXAM_DEFENSE, day=NEXT_DAY)

        self.assertEqual(len(event_rows(defense)), 3)

        retake = self.event(kind=EXAM_RETAKE, day=RETAKE_DAY)

        self.assertEqual(event_rows(retake), [])

        ExamEntry.objects.create(event=retake, student=self.vera)

        self.assertEqual([row["id"] for row in event_rows(retake)], [self.vera.pk])

    def test_the_result_is_attached(self):
        event = self.event()
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=EXAM_DAY,
            pair_number=LAST_PAIR, kind=MARK_SCORE, score=77, grade_type=type_by_code(EXAM),
        )
        row = self.rows(event)[self.anna.pk]

        self.assertEqual(row["text"], "77")
        self.assertTrue(row["can_grade"])

    def test_a_not_admitted_student_with_a_result_can_still_be_corrected(self):
        event = self.event()
        ExamEntry.objects.create(event=event, student=self.anna, admitted=False)
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=EXAM_DAY,
            pair_number=LAST_PAIR, kind=MARK_SCORE, score=30, grade_type=type_by_code(EXAM),
        )

        self.assertTrue(self.rows(event)[self.anna.pk]["can_grade"])


class SaveResultsTests(ExamBase):
    def save(self, event, **fields):
        return save_results(
            event, self.admin,
            {f"res_{key}": value for key, value in fields.items()},
            EXAM_DAY,
        )

    def test_creating_scores(self):
        event = self.event()
        saved, errors = self.save(
            event, **{str(self.anna.pk): "85", str(self.boris.pk): "н"}
        )
        anna = Mark.objects.get(student=self.anna)
        boris = Mark.objects.get(student=self.boris)

        self.assertEqual((saved, errors), (2, []))
        self.assertEqual(
            (anna.kind, anna.score, anna.lesson_date, anna.pair),
            (MARK_SCORE, 85, EXAM_DAY, self.physics),
        )
        self.assertEqual(anna.grade_type.code, "exam")
        self.assertEqual(anna.pair_number, LAST_PAIR)
        self.assertEqual((boris.kind, boris.score), (MARK_ABSENT, None))
        self.assertEqual(boris.grade_type.code, "exam")

    def test_updating_and_clearing(self):
        event = self.event()
        self.save(event, **{str(self.anna.pk): "85"})

        self.assertEqual(self.save(event, **{str(self.anna.pk): "90"}), (1, []))
        self.assertEqual(Mark.objects.get().score, 90)

        self.assertEqual(self.save(event, **{str(self.anna.pk): ""}), (1, []))
        self.assertFalse(Mark.objects.exists())

    def test_the_same_text_changes_nothing(self):
        event = self.event()
        self.save(event, **{str(self.anna.pk): "85"})

        self.assertEqual(self.save(event, **{str(self.anna.pk): "85"}), (0, []))
        self.assertEqual(self.save(event), (0, []))

    def test_one_bad_cell_saves_nothing(self):
        event = self.event()
        saved, errors = self.save(
            event, **{str(self.anna.pk): "85", str(self.boris.pk): "200"}
        )

        self.assertEqual(saved, 0)
        self.assertEqual(len(errors), 1)
        self.assertIn("Борисов", errors[0])
        self.assertFalse(Mark.objects.exists())

    def test_the_slot_avoids_an_existing_mark(self):
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=EXAM_DAY,
            pair_number=LAST_PAIR, kind=MARK_SCORE, score=10,
        )
        self.save(self.event(), **{str(self.anna.pk): "85"})

        self.assertEqual(
            sorted(Mark.objects.filter(student=self.anna).values_list(
                "pair_number", flat=True
            )),
            [LAST_PAIR - 1, LAST_PAIR],
        )

    def test_a_regular_mark_of_that_day_is_left_alone(self):
        regular = Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=EXAM_DAY,
            pair_number=LAST_PAIR, kind=MARK_SCORE, score=10,
        )
        event = self.event()
        row = [r for r in event_rows(event) if r["id"] == self.anna.pk][0]

        self.assertIsNone(row["mark"])

        self.save(event, **{str(self.anna.pk): "85"})
        regular.refresh_from_db()

        self.assertEqual(regular.score, 10)

    def test_the_future_is_refused(self):
        saved, errors = save_results(
            self.event(), self.admin, {f"res_{self.anna.pk}": "85"}, TODAY
        )

        self.assertEqual(saved, 0)
        self.assertIn("с дня события", errors[0])
        self.assertFalse(Mark.objects.exists())

    def test_a_closed_subject_is_refused(self):
        SubjectClosure.objects.create(
            pair=self.physics, group=self.group, semester=self.semester
        )
        saved, errors = self.save(self.event(), **{str(self.anna.pk): "85"})

        self.assertEqual(saved, 0)
        self.assertIn("закрыт", errors[0])

    def test_a_consultation_has_no_marks(self):
        event = self.event(kind=EXAM_CONSULT)
        saved, errors = self.save(event, **{str(self.anna.pk): "85"})

        self.assertEqual(saved, 0)
        self.assertTrue(errors)

    def test_a_student_who_is_not_admitted_gets_no_mark(self):
        event = self.event()
        ExamEntry.objects.create(event=event, student=self.anna, admitted=False)
        saved, errors = self.save(event, **{str(self.anna.pk): "85"})

        self.assertEqual(saved, 0)
        self.assertIn("не допущен", errors[0])

    def test_an_empty_cell_of_a_not_admitted_student_is_fine(self):
        event = self.event()
        ExamEntry.objects.create(event=event, student=self.anna, admitted=False)

        self.assertEqual(self.save(event, **{str(self.anna.pk): ""}), (0, []))

    def test_credit_marks(self):
        event = self.event(kind=EXAM_CREDIT)
        self.save(event, **{str(self.anna.pk): "з", str(self.boris.pk): "нз"})

        self.assertEqual(Mark.objects.get(student=self.anna).kind, MARK_PASS)
        self.assertEqual(Mark.objects.get(student=self.boris).kind, MARK_FAIL)
        self.assertEqual(Mark.objects.get(student=self.anna).grade_type.code, "credit")

    def test_a_number_is_refused_for_a_credit(self):
        event = self.event(kind=EXAM_CREDIT)

        self.assertTrue(self.save(event, **{str(self.anna.pk): "85"})[1])

    def test_defense_goes_under_the_coursework_type(self):
        event = self.event(kind=EXAM_DEFENSE)
        self.save(event, **{str(self.anna.pk): "70"})

        self.assertEqual(Mark.objects.get().grade_type.code, "coursework")

    def test_the_examiner_is_recorded_for_a_teacher(self):
        event = self.event()
        save_results(
            event, self.other_user, {f"res_{self.anna.pk}": "85"}, EXAM_DAY
        )

        self.assertEqual(Mark.objects.get().teacher, self.other_teacher)

    def test_the_mark_is_logged(self):
        event = self.event()

        with acting_as(self.admin):
            self.save(event, **{str(self.anna.pk): "85"})

        self.assertTrue(
            ActionLog.objects.filter(summary__contains="Физика").exists()
        )


class AdmissionSaveTests(ExamBase):
    def save(self, event, **fields):
        return save_admission(event, fields)

    def test_refuse_and_allow(self):
        event = self.event()
        saved, errors = self.save(
            event, **{
                f"adm_{self.anna.pk}": "no", f"note_{self.anna.pk}": "долги",
                f"adm_{self.boris.pk}": "yes",
            }
        )
        anna = ExamEntry.objects.get(student=self.anna)
        boris = ExamEntry.objects.get(student=self.boris)

        self.assertEqual((saved, errors), (2, []))
        self.assertEqual((anna.admitted, anna.note), (False, "долги"))
        self.assertTrue(boris.admitted)

    def test_back_to_the_rule_removes_the_entry(self):
        event = self.event()
        self.save(event, **{f"adm_{self.anna.pk}": "no"})

        self.assertEqual(self.save(event, **{f"adm_{self.anna.pk}": "auto"}), (1, []))
        self.assertFalse(ExamEntry.objects.exists())

    def test_a_note_alone_keeps_the_entry(self):
        event = self.event()
        self.save(event, **{
            f"adm_{self.anna.pk}": "auto", f"note_{self.anna.pk}": "справка",
        })
        entry = ExamEntry.objects.get()

        self.assertIsNone(entry.admitted)
        self.assertEqual(entry.note, "справка")

    def test_no_change_no_work(self):
        event = self.event()
        self.save(event, **{f"adm_{self.anna.pk}": "no"})

        self.assertEqual(self.save(event, **{f"adm_{self.anna.pk}": "no"}), (0, []))
        self.assertEqual(self.save(event, **{f"adm_{self.anna.pk}": "auto"}), (1, []))
        self.assertEqual(self.save(event, **{f"adm_{self.anna.pk}": "auto"}), (0, []))

    def test_junk_is_ignored(self):
        event = self.event()
        saved, _ = self.save(event, **{
            f"adm_{self.anna.pk}": "maybe", "adm_99999": "no",
        })

        self.assertEqual(saved, 0)
        self.assertFalse(ExamEntry.objects.exists())

    def test_a_consultation_has_no_admission(self):
        event = self.event(kind=EXAM_CONSULT)

        self.assertTrue(self.save(event, **{f"adm_{self.anna.pk}": "no"})[1])

    def test_a_refusal_notifies_the_student(self):
        event = self.event()
        self.save(event, **{f"adm_{self.anna.pk}": "no"})
        note = Notification.objects.get(user=self.anna)

        self.assertEqual(note.kind, NOTE_EXAM)
        self.assertTrue(note.title.startswith("Не допущен(а)"))
        self.assertFalse(Notification.objects.filter(user=self.boris).exists())

    def test_an_allowance_after_a_rule_refusal_notifies(self):
        rule = AdmissionRule.current()
        rule.max_absences = 0
        rule.save()
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=date(2026, 10, 13),
            pair_number=1, kind=MARK_ABSENT,
        )
        event = self.event()
        self.save(event, **{f"adm_{self.anna.pk}": "yes"})

        self.assertTrue(
            Notification.objects.get(user=self.anna).title.startswith("Допущен(а)")
        )

    def test_a_note_does_not_notify(self):
        event = self.event()
        self.save(event, **{
            f"adm_{self.anna.pk}": "auto", f"note_{self.anna.pk}": "справка",
        })

        self.assertFalse(Notification.objects.exists())

    def test_the_entry_is_logged(self):
        event = self.event()

        with acting_as(self.admin):
            self.save(event, **{f"adm_{self.anna.pk}": "no"})

        # Правила допуска группы создаются при первом сохранении и тоже
        # попадают в журнал отдельной строкой
        entry = ActionLog.objects.get(object_type="ExamEntry")

        self.assertEqual(entry.action, "create")
        self.assertIn("Физика", entry.summary)


class RetakeTests(ExamBase):
    def setUp(self):
        self.exam_event = self.event()
        self.exam = type_by_code(EXAM)

    def grade(self, student, score=None, kind=MARK_SCORE, event=None):
        event = event or self.exam_event

        return Mark.objects.create(
            student=student, pair=self.physics, lesson_date=event.date,
            pair_number=LAST_PAIR, kind=kind, score=score,
            grade_type=result_type(event),
        )

    def retake(self, day=RETAKE_DAY):
        return self.event(kind=EXAM_RETAKE, day=day)

    def test_low_absent_and_refused_students_are_candidates(self):
        self.grade(self.anna, 30)
        self.grade(self.boris, 80)
        self.grade(self.vera, kind=MARK_ABSENT)

        found = {item["id"]: item for item in retake_candidates(self.retake())}

        self.assertEqual(set(found), {self.anna.pk, self.vera.pk})
        self.assertIn("30 баллов", found[self.anna.pk]["reason"])
        self.assertIn("не явился", found[self.vera.pk]["reason"])

    def test_the_border_is_the_rule_value(self):
        self.grade(self.anna, 49)
        self.grade(self.boris, 50)
        found = {item["id"] for item in retake_candidates(self.retake())}

        self.assertEqual(found, {self.anna.pk})

        rule = AdmissionRule.current()
        rule.pass_score = 40
        rule.save()

        self.assertEqual(retake_candidates(self.retake()), [])

    def test_not_admitted_students_are_candidates(self):
        ExamEntry.objects.create(
            event=self.exam_event, student=self.boris, admitted=False
        )
        found = retake_candidates(self.retake())

        self.assertEqual([item["id"] for item in found], [self.boris.pk])
        self.assertIn("не допущен", found[0]["reason"])

    def test_students_without_a_result_are_not_candidates(self):
        self.assertEqual(retake_candidates(self.retake()), [])

    def test_a_credit_failure(self):
        event = self.event(kind=EXAM_CREDIT, day=NEXT_DAY)
        self.grade(self.anna, kind=MARK_FAIL, event=event)
        self.grade(self.boris, kind=MARK_PASS, event=event)
        found = retake_candidates(self.retake())

        self.assertIn(self.anna.pk, [item["id"] for item in found])
        self.assertNotIn(self.boris.pk, [item["id"] for item in found])
        self.assertIn("не зачтено", [i for i in found if i["id"] == self.anna.pk][0]["reason"])

    def test_the_latest_event_decides(self):
        self.grade(self.anna, 30)
        later = self.event(day=NEXT_DAY)
        self.grade(self.anna, 90, event=later)

        self.assertEqual(retake_candidates(self.retake()), [])

    def test_events_after_the_retake_are_ignored(self):
        later = self.event(day=AFTER_DAY)
        self.grade(self.anna, 10, event=later)

        self.assertEqual(retake_candidates(self.retake()), [])

    def test_other_subjects_and_groups_are_ignored(self):
        other_group = self.other_group()
        self.event(group=other_group, pair=self.physics)
        retake = self.retake()

        self.assertEqual(retake_candidates(retake), [])

    def test_adding(self):
        self.grade(self.anna, 30)
        retake = self.retake()
        added, errors = add_to_retake(retake, [str(self.anna.pk)])
        entry = ExamEntry.objects.get(event=retake)

        self.assertEqual((added, errors), (1, []))
        self.assertEqual(entry.student, self.anna)
        self.assertIn("30 баллов", entry.note)
        self.assertEqual([item["id"] for item in retake_candidates(retake)], [])

        note = Notification.objects.get(user=self.anna)

        self.assertTrue(note.title.startswith("Пересдача"))
        self.assertIn("28.10.2026", note.text)

    def test_adding_twice_changes_nothing(self):
        self.grade(self.anna, 30)
        retake = self.retake()
        add_to_retake(retake, [str(self.anna.pk)])
        added, errors = add_to_retake(retake, [str(self.anna.pk)])

        self.assertEqual(ExamEntry.objects.filter(event=retake).count(), 1)
        self.assertEqual(added, 0)
        self.assertTrue(errors)

    def test_only_one_retake_per_subject(self):
        self.grade(self.anna, 30)
        first = self.retake()
        add_to_retake(first, [str(self.anna.pk)])
        second = self.retake(day=AFTER_DAY)
        added, errors = add_to_retake(second, [str(self.anna.pk)])

        self.assertEqual(added, 0)
        self.assertTrue(errors)
        self.assertNotIn(self.anna.pk, [i["id"] for i in retake_candidates(second)])

    def test_a_student_with_a_good_result_is_refused(self):
        self.grade(self.boris, 90)
        added, errors = add_to_retake(self.retake(), [str(self.boris.pk)])

        self.assertEqual(added, 0)
        self.assertTrue(errors)

    def test_nobody_chosen(self):
        self.assertEqual(add_to_retake(self.retake(), []), (0, ["Никто не выбран."]))
        self.assertEqual(add_to_retake(self.retake(), ["x"])[0], 0)

    def test_only_a_retake_has_a_list(self):
        self.assertEqual(add_to_retake(self.exam_event, [str(self.anna.pk)])[0], 0)

    def test_removing(self):
        self.grade(self.anna, 30)
        retake = self.retake()
        add_to_retake(retake, [str(self.anna.pk)])

        self.assertEqual(remove_from_retake(retake, self.anna.pk), (True, ""))
        self.assertFalse(ExamEntry.objects.filter(event=retake).exists())

        titles = list(
            Notification.objects.filter(user=self.anna).values_list("title", flat=True)
        )

        self.assertTrue(any(t.startswith("Пересдача отменена") for t in titles))

    def test_removing_with_a_result_is_refused(self):
        self.grade(self.anna, 30)
        retake = self.retake()
        add_to_retake(retake, [str(self.anna.pk)])
        self.grade(self.anna, 60, event=retake)
        ok, error = remove_from_retake(retake, self.anna.pk)

        self.assertFalse(ok)
        self.assertTrue(error)
        self.assertTrue(ExamEntry.objects.filter(event=retake).exists())

    def test_removing_a_stranger(self):
        self.assertFalse(remove_from_retake(self.retake(), self.anna.pk)[0])

    def test_the_retake_result_beats_a_low_exam(self):
        self.grade(self.anna, 30)
        retake = self.retake()
        add_to_retake(retake, [str(self.anna.pk)])

        saved, errors = save_results(
            retake, self.admin, {f"res_{self.anna.pk}": "65"}, RETAKE_DAY
        )

        self.assertEqual((saved, errors), (1, []))
        self.assertEqual(Mark.objects.get(grade_type__code="retake").score, 65)

        subjects = semester_results(self.anna)["courses"][0]["semesters"][0]["subjects"]

        self.assertEqual(subjects[0]["final"], 65)

    def test_only_listed_students_can_be_graded_in_a_retake(self):
        retake = self.retake()
        saved, errors = save_results(
            retake, self.admin, {f"res_{self.anna.pk}": "65"}, RETAKE_DAY
        )

        self.assertEqual((saved, errors), (0, []))
        self.assertFalse(Mark.objects.exists())


class PageTests(ExamBase):
    def url(self, event):
        return reverse("exam_event", kwargs={"event_id": event.pk})

    def open(self, event, user=None):
        self.client.force_login(user or self.admin)

        with today_is(EXAM_DAY):
            return self.client.get(self.url(event))

    def post(self, event, user=None, today=EXAM_DAY, **data):
        self.client.force_login(user or self.admin)

        with today_is(today):
            return self.client.post(self.url(event), data)

    def texts(self, response):
        from django.contrib.messages import get_messages

        return [str(item) for item in get_messages(response.wsgi_request)]

    # доступ

    def test_guest_is_sent_to_login(self):
        self.assertEqual(self.client.get(self.url(self.event())).status_code, 302)

    def test_students_are_refused(self):
        self.assertEqual(self.open(self.event(), self.anna).status_code, 403)

    def test_an_unrelated_teacher_is_refused(self):
        self.assertEqual(self.open(self.event(), self.teacher_user).status_code, 403)

    def test_the_teacher_of_the_subject_may_open(self):
        self.assertEqual(self.open(self.event(), self.other_user).status_code, 200)

    def test_the_examiner_may_open(self):
        event = self.event(examiner=self.teacher)

        self.assertEqual(self.open(event, self.teacher_user).status_code, 200)

    def test_a_missing_event_is_404(self):
        self.client.force_login(self.admin)

        self.assertEqual(
            self.client.get(reverse("exam_event", kwargs={"event_id": 9999})).status_code,
            404,
        )

    def test_the_page_is_in_the_diary_zone(self):
        self.assertEqual(zone_of("exam_event"), ("diary", "Дневник"))

    # содержимое

    def test_the_sheet(self):
        response = self.open(self.event(time_text="9:00", room="214"))

        self.assertContains(response, "ЭКЗАМЕН")
        self.assertContains(response, "Борисов")
        self.assertContains(response, "Яблокова")
        self.assertContains(response, "Допущен")
        self.assertContains(response, "не задано")
        self.assertContains(response, f'name="res_{self.anna.pk}"')
        self.assertContains(response, f'name="adm_{self.anna.pk}"')
        self.assertNotContains(response, "Допуск и оценки")

    def test_a_teacher_does_not_see_the_admission_controls(self):
        response = self.open(self.event(), self.other_user)

        self.assertContains(response, f'name="res_{self.anna.pk}"')
        self.assertNotContains(response, f'name="adm_{self.anna.pk}"')
        self.assertNotContains(response, "Сохранить допуск")

    def test_a_future_event_has_no_grade_inputs_enabled(self):
        self.client.force_login(self.admin)

        with today_is(TODAY):
            response = self.client.get(self.url(self.event()))

        self.assertContains(response, "ещё не наступило")
        self.assertContains(response, "disabled")

    def test_a_consultation_page(self):
        response = self.open(self.event(kind=EXAM_CONSULT))

        self.assertContains(response, "нет допуска и оценок")
        self.assertNotContains(response, "res_")

    def test_the_credit_hint(self):
        self.assertContains(self.open(self.event(kind=EXAM_CREDIT)), "З, НЗ или Н")

    def test_the_retake_page_lists_candidates_for_the_admin_only(self):
        exam = self.event()
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=EXAM_DAY,
            pair_number=LAST_PAIR, kind=MARK_SCORE, score=20, grade_type=type_by_code(EXAM),
        )
        retake = self.event(kind=EXAM_RETAKE, day=RETAKE_DAY)
        del exam
        response = self.open(retake)

        self.assertContains(response, "Кого поставить на пересдачу")
        self.assertContains(response, "20 баллов")
        self.assertContains(response, "В списке пока никого")

        response = self.open(retake, self.other_user)

        self.assertNotContains(response, "Кого поставить на пересдачу")

    # действия

    def test_saving_grades_as_a_teacher(self):
        event = self.event()
        response = self.post(event, self.other_user, **{
            "action": "grades", f"res_{self.anna.pk}": "88",
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.url(event))
        self.assertEqual(Mark.objects.get().score, 88)
        self.assertIn("Оценки сохранены.", self.texts(response))

    def test_a_form_without_an_action_saves_grades(self):
        event = self.event()
        self.post(event, **{f"res_{self.anna.pk}": "70"})

        self.assertEqual(Mark.objects.get().score, 70)

    def test_nothing_changed(self):
        response = self.post(self.event(), action="grades")

        self.assertIn("Изменений нет.", self.texts(response))

    def test_errors_are_shown(self):
        response = self.post(self.event(), **{
            "action": "grades", f"res_{self.anna.pk}": "500",
        })

        self.assertFalse(Mark.objects.exists())
        self.assertTrue(any("Яблокова" in text for text in self.texts(response)))

    def test_grades_before_the_day_are_refused(self):
        response = self.post(self.event(), today=TODAY, **{
            "action": "grades", f"res_{self.anna.pk}": "88",
        })

        self.assertFalse(Mark.objects.exists())
        self.assertTrue(any("с дня события" in t for t in self.texts(response)))

    def test_admission_is_only_for_the_admin(self):
        event = self.event()
        response = self.post(event, self.other_user, **{
            "action": "admission", f"adm_{self.anna.pk}": "no",
        })

        self.assertEqual(response.status_code, 403)
        self.assertFalse(ExamEntry.objects.exists())

    def test_saving_admission(self):
        event = self.event()
        response = self.post(event, **{
            "action": "admission", f"adm_{self.anna.pk}": "no",
        })

        self.assertEqual(response.status_code, 302)
        self.assertIn("Допуск сохранён.", self.texts(response))
        self.assertFalse(ExamEntry.objects.get().admitted)
        self.assertContains(self.open(event), "Не допущен")

    def test_retake_actions_are_only_for_the_admin(self):
        retake = self.event(kind=EXAM_RETAKE, day=RETAKE_DAY)

        for data in (
            {"action": "retake_add", "student": self.anna.pk},
            {"remove_student": self.anna.pk},
        ):
            with self.subTest(data=data):
                self.assertEqual(self.post(retake, self.other_user, **data).status_code, 403)

    def test_adding_and_removing_through_the_page(self):
        exam = self.event()
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=EXAM_DAY,
            pair_number=LAST_PAIR, kind=MARK_SCORE, score=20, grade_type=type_by_code(EXAM),
        )
        del exam
        retake = self.event(kind=EXAM_RETAKE, day=RETAKE_DAY)
        response = self.post(retake, action="retake_add", student=[self.anna.pk])

        self.assertIn("Студенты добавлены в пересдачу.", self.texts(response))
        self.assertEqual(ExamEntry.objects.get().student, self.anna)

        page = self.open(retake)

        self.assertContains(page, "Яблокова")
        self.assertContains(page, "Убрать")

        response = self.post(retake, remove_student=self.anna.pk)

        self.assertIn("Студент убран из списка пересдачи.", self.texts(response))
        self.assertFalse(ExamEntry.objects.exists())

    def test_removing_with_junk(self):
        retake = self.event(kind=EXAM_RETAKE, day=RETAKE_DAY)
        response = self.post(retake, remove_student="abc")

        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.texts(response))

    def test_posting_to_a_consultation(self):
        response = self.post(self.event(kind=EXAM_CONSULT), **{
            "action": "grades", f"res_{self.anna.pk}": "5",
        })

        self.assertFalse(Mark.objects.exists())
        self.assertTrue(self.texts(response))

    # ссылки

    def test_the_plate_links_to_the_sheet_for_staff_and_teachers(self):
        event = self.event(day=date(2026, 10, 19))
        url = reverse("group_schedule", kwargs={"group_id": self.group.pk})

        for user, shown in (
            (self.admin, True), (self.other_user, True), (self.anna, False),
        ):
            with self.subTest(user=user.username):
                self.client.force_login(user)

                with today_is(TODAY):
                    response = self.client.get(url + "?date=2026-10-19")

                self.assertEqual(
                    f'href="{self.url(event)}"' in response.content.decode(), shown
                )

    def test_a_consultation_plate_has_no_link(self):
        event = self.event(kind=EXAM_CONSULT, day=date(2026, 10, 19))
        self.client.force_login(self.admin)
        url = reverse("group_schedule", kwargs={"group_id": self.group.pk})

        with today_is(TODAY):
            response = self.client.get(url + "?date=2026-10-19")

        self.assertNotContains(response, self.url(event))

    def test_the_event_list_of_the_group_links_to_the_sheet(self):
        event = self.event()
        self.client.force_login(self.admin)

        with today_is(TODAY):
            response = self.client.get(
                reverse("group_exams", kwargs={"group_id": self.group.pk})
                + "?month=2026-10"
            )

        self.assertContains(response, self.url(event))


class RulesPageTests(ExamBase):
    def url_of(self):
        return reverse("constructor_rules")

    def post(self, **data):
        self.client.force_login(self.admin)

        return self.client.post(self.url_of(), {"form": "admission", **data})

    def test_the_form_is_on_the_page(self):
        self.client.force_login(self.admin)
        response = self.client.get(self.url_of())

        self.assertContains(response, "Допуск и пересдача")
        self.assertContains(response, 'name="pass_score"')
        self.assertContains(response, 'value="50"')

    def test_saving(self):
        response = self.post(pass_score="45", min_average="55", max_absences="0")
        rule = AdmissionRule.current()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            (rule.pass_score, rule.min_average, rule.max_absences), (45, 55, 0)
        )

    def test_empty_limits_clear_the_rule(self):
        self.post(pass_score="50", min_average="60", max_absences="5")
        self.post(pass_score="50", min_average="", max_absences="")
        rule = AdmissionRule.current()

        self.assertIsNone(rule.min_average)
        self.assertIsNone(rule.max_absences)

    def test_the_low_score_is_required(self):
        response = self.post(pass_score="", min_average="", max_absences="")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "укажи число")
        self.assertEqual(AdmissionRule.current().pass_score, 50)

    def test_junk_and_out_of_range(self):
        for data in (
            {"pass_score": "abc"}, {"pass_score": "0"}, {"pass_score": "101"},
            {"pass_score": "50", "min_average": "101"},
            {"pass_score": "50", "min_average": "x"},
            {"pass_score": "50", "max_absences": "-1"},
            {"pass_score": "50", "max_absences": "1000"},
        ):
            with self.subTest(data=data):
                response = self.post(**data)

                self.assertEqual(response.status_code, 200)

        self.assertEqual(AdmissionRule.current().pass_score, 50)

    def test_the_load_form_still_works(self):
        from .models import LoadRule

        self.client.force_login(self.admin)
        response = self.client.post(
            self.url_of(), {"max_week_hours": "30", "max_day_pairs": "4"}
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(LoadRule.current().max_week_hours, 30)
        self.assertEqual(AdmissionRule.current().pass_score, 50)

    def test_a_teacher_is_refused(self):
        self.client.force_login(self.teacher_user)

        self.assertEqual(self.client.get(self.url_of()).status_code, 403)

    def test_the_rule_is_logged(self):
        rule = AdmissionRule.current()
        rule.pass_score = 40

        with acting_as(self.admin):
            rule.save()

        self.assertTrue(
            ActionLog.objects.filter(summary__contains="правила допуска").exists()
        )


class PairResultTests(ExamBase):
    """Результаты событий входят в итог предмета в дневнике студента."""

    def result(self, student=None):
        student = student or self.anna
        marks = student_marks(
            student, [self.physics.pk], self.semester.start_date,
            self.semester.end_date,
        )

        return pair_result(self.physics, [], marks, Scale(), TODAY)

    def put(self, day, score=None, kind=MARK_SCORE, code=EXAM):
        return Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=day,
            pair_number=LAST_PAIR, kind=kind, score=score,
            grade_type=type_by_code(code),
        )

    def test_an_exam_counts_without_a_lesson(self):
        self.put(EXAM_DAY, 80)
        result = self.result()

        self.assertEqual(result["final"], 80)
        self.assertEqual(result["scores"], 1)

    def test_the_better_of_exam_and_retake(self):
        self.put(EXAM_DAY, 40)
        self.put(RETAKE_DAY, 70, code=RETAKE)

        self.assertEqual(self.result()["final"], 70)

    def test_a_credit_event(self):
        self.put(EXAM_DAY, kind=MARK_FAIL, code="credit")
        self.put(RETAKE_DAY, kind=MARK_PASS, code="credit")
        result = self.result()

        self.assertEqual(result["credit"], MARK_PASS)

    def test_exam_absence_is_not_a_missed_lesson(self):
        self.put(EXAM_DAY, kind=MARK_ABSENT)

        self.assertEqual(self.result()["absent"], 0)

    def test_regular_marks_without_lessons_are_still_ignored(self):
        Mark.objects.create(
            student=self.anna, pair=self.physics, lesson_date=EXAM_DAY,
            pair_number=1, kind=MARK_SCORE, score=99,
        )

        self.assertIsNone(self.result()["final"])

    def test_other_students_are_not_mixed_in(self):
        self.put(EXAM_DAY, 80)

        self.assertIsNone(self.result(self.boris)["final"])
