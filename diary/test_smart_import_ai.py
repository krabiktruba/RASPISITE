"""Умная загрузка, раунд 79: вопросы про неизвестных, пары из расписания,
подсказка локального ИИ."""

import json
from unittest import mock

from django.test import override_settings
from django.urls import reverse

from schedule import ai_assist, smart_import
from schedule.models import (
    IMPORT_APPLIED,
    IMPORT_PREVIEW,
    Day,
    Group,
    ImportBatch,
    ImportRecord,
    Pair,
    PairGroup,
    Teacher,
)

from .test_smart_import import SmartBase, csv_file

NEW_TEACHER = "Сидоров С. С."
SCHEDULE_HEAD = "Группа;День;№ пары;Предмет;Преподаватель\n"


def schedule_file(*rows):
    return csv_file("s.csv", SCHEDULE_HEAD + "".join(row + "\n" for row in rows))


class AnswerBase(SmartBase):
    def answer(self, batch, kind, name, choice):
        """Нажатие кнопки ответа в предпросмотре."""
        data = self.form_for(batch, action="recheck")
        data["answer"] = f"{smart_import.token_of(kind, name)}|{choice}"
        self.login()

        return self.client.post(self.preview_url(batch), data)

    def page(self, batch):
        self.login()

        return self.client.get(self.preview_url(batch))


class DecisionLogicTests(SmartBase):
    def test_token_is_stable_and_differs_by_kind(self):
        one = smart_import.token_of("teacher", "Иванов И. И.")

        self.assertEqual(one, smart_import.token_of("teacher", "Иванов И. И."))
        self.assertNotEqual(one, smart_import.token_of("group", "Иванов И. И."))

    def test_decide_prefers_the_answer_for_one_name(self):
        decisions = {
            "items": {"teacher|А": "no"}, "yes_all": ["teacher"], "no_all": [],
        }

        self.assertEqual(smart_import.decide(decisions, "teacher", "А"), "no")
        self.assertEqual(smart_import.decide(decisions, "teacher", "Б"), "yes")
        self.assertIsNone(smart_import.decide(decisions, "group", "Б"))
        self.assertIsNone(smart_import.decide({}, "teacher", "Б"))
        self.assertIsNone(smart_import.decide(None, "teacher", "Б"))

    def test_record_answer_keeps_older_answers_and_switches_all(self):
        questions = [
            {"token": smart_import.token_of("teacher", "А"),
             "type": "teacher", "name": "А"},
        ]
        token = questions[0]["token"]
        first = smart_import.record_answer(None, questions, token, "yes")
        self.assertEqual(first["items"], {"teacher|А": "yes"})

        second = smart_import.record_answer(first, questions, token, "no_all")
        self.assertEqual(second["no_all"], ["teacher"])
        self.assertEqual(second["items"], {"teacher|А": "yes"})

        third = smart_import.record_answer(second, questions, token, "yes_all")
        self.assertEqual(third["yes_all"], ["teacher"])
        self.assertEqual(third["no_all"], [])

    def test_unknown_token_or_choice_changes_nothing(self):
        questions = [{"token": "abc", "type": "group", "name": "Х"}]

        for token, choice in (("zzz", "yes"), ("abc", "maybe"), ("abc", "cancel")):
            with self.subTest(token=token, choice=choice):
                result = smart_import.record_answer(None, questions, token, choice)
                self.assertEqual(
                    result, {"items": {}, "yes_all": [], "no_all": []}
                )


class ImpliedPairTests(AnswerBase):
    def test_a_schedule_alone_loads_and_creates_its_pair(self):
        batch = self.start(schedule_file("А-01;вт;2 пара;Химия;Иванов И. И."))
        self.apply(batch)
        batch.refresh_from_db()

        self.assertEqual(batch.status, IMPORT_APPLIED)
        pair = Pair.objects.get(pair_name="Химия")
        self.assertEqual(pair.teacher_id, self.teacher.pk)
        self.assertTrue(PairGroup.objects.filter(pair=pair, group=self.group).exists())
        self.assertTrue(
            Day.objects.filter(group=self.group, weekday_id=2, pair_number=2).exists()
        )

    def test_preview_tells_about_the_created_pairs(self):
        batch = self.start(schedule_file("А-01;вт;2 пара;Химия;Иванов И. И."))

        self.assertContains(self.page(batch), "создано автоматически по расписанию")
        self.assertFalse(Pair.objects.filter(pair_name="Химия").exists())

    def test_an_existing_pair_is_not_duplicated(self):
        batch = self.start(schedule_file("А-01;вт;2 пара;Математика;Иванов И. И."))
        self.apply(batch)

        self.assertEqual(Pair.objects.filter(pair_name="Математика").count(), 1)

    def test_rollback_removes_the_created_pair_too(self):
        batch = self.start(schedule_file("А-01;вт;2 пара;Химия;Иванов И. И."))
        self.apply(batch)
        self.assertGreater(ImportRecord.objects.filter(batch=batch).count(), 1)
        self.login()
        self.client.post(
            reverse("import_rollback", kwargs={"batch_id": batch.pk}),
            {"confirm": "1"},
        )

        self.assertFalse(Pair.objects.filter(pair_name="Химия").exists())
        self.assertFalse(Day.objects.filter(weekday_id=2, pair_number=2).exists())


class QuestionTests(AnswerBase):
    def unknown_teacher_batch(self):
        return self.start(schedule_file(f"А-01;вт;2 пара;Химия;{NEW_TEACHER}"))

    def test_an_unknown_teacher_is_a_question_not_an_error(self):
        batch = self.unknown_teacher_batch()
        page = self.page(batch)

        self.assertContains(page, "Нужны ваши ответы")
        self.assertContains(page, NEW_TEACHER)
        self.assertContains(page, "Да, создать")
        self.assertContains(page, "Да для всех")
        self.assertContains(page, "Нет для всех")
        self.assertContains(page, "Отмена загрузки")
        self.assertNotContains(page, "не найден")

    def test_apply_is_blocked_while_a_question_is_open(self):
        batch = self.unknown_teacher_batch()
        response = self.apply(batch)
        batch.refresh_from_db()

        self.assertEqual(batch.status, IMPORT_PREVIEW)
        self.assertContains(response, "ответьте на вопросы")
        self.assertFalse(Teacher.objects.filter(teacher_name=NEW_TEACHER).exists())
        self.assertFalse(Pair.objects.filter(pair_name="Химия").exists())

    def test_yes_creates_the_teacher_and_the_rest(self):
        batch = self.unknown_teacher_batch()
        response = self.answer(batch, "teacher", NEW_TEACHER, "yes")

        self.assertRedirects(
            response, self.preview_url(batch), fetch_redirect_response=False
        )
        self.assertNotContains(self.page(batch), "Нужны ваши ответы")
        self.assertFalse(Teacher.objects.filter(teacher_name=NEW_TEACHER).exists())

        self.apply(batch)
        batch.refresh_from_db()

        self.assertEqual(batch.status, IMPORT_APPLIED)
        teacher = Teacher.objects.get(teacher_name=NEW_TEACHER)
        self.assertEqual(Pair.objects.get(pair_name="Химия").teacher_id, teacher.pk)
        self.assertTrue(Day.objects.filter(weekday_id=2, pair_number=2).exists())

    def test_created_teacher_is_rolled_back_with_the_load(self):
        batch = self.unknown_teacher_batch()
        self.answer(batch, "teacher", NEW_TEACHER, "yes")
        self.apply(batch)
        self.client.post(
            reverse("import_rollback", kwargs={"batch_id": batch.pk}),
            {"confirm": "1"},
        )

        self.assertFalse(Teacher.objects.filter(teacher_name=NEW_TEACHER).exists())

    def test_no_skips_the_rows_and_creates_nothing(self):
        batch = self.start(schedule_file(
            f"А-01;вт;2 пара;Химия;{NEW_TEACHER}",
            "А-01;ср;1 пара;Физика;Иванов И. И.",
        ))
        self.answer(batch, "teacher", NEW_TEACHER, "no")
        page = self.page(batch)

        self.assertNotContains(page, "Нужны ваши ответы")
        self.assertContains(page, "Строки пропущены")

        self.apply(batch)

        self.assertFalse(Teacher.objects.filter(teacher_name=NEW_TEACHER).exists())
        self.assertFalse(Pair.objects.filter(pair_name="Химия").exists())
        self.assertTrue(Pair.objects.filter(pair_name="Физика").exists())
        self.assertFalse(Day.objects.filter(weekday_id=2, pair_number=2).exists())

    def test_yes_for_all_covers_every_unknown_teacher(self):
        batch = self.start(schedule_file(
            f"А-01;вт;2 пара;Химия;{NEW_TEACHER}",
            "А-01;ср;1 пара;Физика;Козлов К. К.",
        ))
        page = self.page(batch)

        self.assertContains(page, NEW_TEACHER)
        self.assertContains(page, "Козлов К. К.")

        self.answer(batch, "teacher", NEW_TEACHER, "yes_all")
        batch.refresh_from_db()

        self.assertEqual(batch.decisions["yes_all"], ["teacher"])
        self.assertNotContains(self.page(batch), "Нужны ваши ответы")

        self.apply(batch)

        self.assertTrue(Teacher.objects.filter(teacher_name=NEW_TEACHER).exists())
        self.assertTrue(Teacher.objects.filter(teacher_name="Козлов К. К.").exists())

    def test_no_for_all_skips_every_unknown_teacher(self):
        batch = self.start(schedule_file(
            f"А-01;вт;2 пара;Химия;{NEW_TEACHER}",
            "А-01;ср;1 пара;Физика;Козлов К. К.",
        ))
        self.answer(batch, "teacher", "Козлов К. К.", "no_all")
        self.apply(batch)
        batch.refresh_from_db()

        self.assertEqual(batch.status, IMPORT_APPLIED)
        self.assertFalse(Teacher.objects.filter(teacher_name=NEW_TEACHER).exists())
        self.assertFalse(Teacher.objects.filter(teacher_name="Козлов К. К.").exists())

    def test_cancel_removes_the_whole_load(self):
        batch = self.unknown_teacher_batch()
        response = self.answer(batch, "teacher", NEW_TEACHER, "cancel")

        self.assertRedirects(
            response, reverse("import_home"), fetch_redirect_response=False
        )
        self.assertFalse(ImportBatch.objects.filter(pk=batch.pk).exists())
        self.assertFalse(Teacher.objects.filter(teacher_name=NEW_TEACHER).exists())

    def test_unknown_group_with_a_clear_course_can_be_created(self):
        batch = self.start(schedule_file("ПО-107;пн;1 пара;Алгебра;Иванов И. И."))
        page = self.page(batch)

        self.assertContains(page, "ПО-107")
        self.assertContains(page, "Курс будет определён по названию: 1")

        self.answer(batch, "group", "ПО-107", "yes")
        self.apply(batch)

        group = Group.objects.get(group_name="ПО-107")
        self.assertEqual(group.group_course_id, 1)
        self.assertTrue(Day.objects.filter(group=group, pair_number=1).exists())

    def test_group_without_a_course_in_its_name_cannot_be_created(self):
        batch = self.start(schedule_file("Икс;пн;1 пара;Алгебра;Иванов И. И."))
        page = self.page(batch)
        token = smart_import.token_of("group", "Икс")

        self.assertContains(page, "Создать нельзя")
        self.assertNotContains(page, f'value="{token}|yes"')
        self.assertNotContains(page, f'value="{token}|yes_all"')

        # Ответ «да» всё равно не создаёт группу: вопрос остаётся
        self.answer(batch, "group", "Икс", "yes")

        self.assertContains(self.page(batch), "Создать нельзя")
        self.assertFalse(Group.objects.filter(group_name="Икс").exists())

        self.answer(batch, "group", "Икс", "no")
        self.assertNotContains(self.page(batch), "Нужны ваши ответы")

    def test_unknown_curator_answered_no_keeps_the_group_without_him(self):
        batch = self.start(csv_file(
            "g.csv", f"Группа;Куратор\nПО-107;{NEW_TEACHER}\n"
        ))
        self.assertContains(self.page(batch), "Нужны ваши ответы")

        self.answer(batch, "teacher", NEW_TEACHER, "no")
        self.apply(batch)

        group = Group.objects.get(group_name="ПО-107")
        self.assertIsNone(group.group_curator_id)
        self.assertFalse(Teacher.objects.filter(teacher_name=NEW_TEACHER).exists())

    def test_unknown_curator_answered_yes_is_created_and_assigned(self):
        batch = self.start(csv_file(
            "g.csv", f"Группа;Куратор\nПО-107;{NEW_TEACHER}\n"
        ))
        self.answer(batch, "teacher", NEW_TEACHER, "yes")
        self.apply(batch)

        group = Group.objects.get(group_name="ПО-107")
        self.assertEqual(group.group_curator.teacher_name, NEW_TEACHER)

    def test_same_upload_that_defines_the_teacher_asks_nothing(self):
        batch = self.start(
            csv_file("t.csv", f"ФИО\n{NEW_TEACHER}\n"),
            schedule_file(f"А-01;вт;2 пара;Химия;{NEW_TEACHER}"),
        )

        self.assertNotContains(self.page(batch), "Нужны ваши ответы")

    def test_one_question_per_person_even_with_many_rows(self):
        batch = self.start(schedule_file(
            f"А-01;вт;2 пара;Химия;{NEW_TEACHER}",
            f"А-01;ср;2 пара;Химия;{NEW_TEACHER}",
            f"А-01;чт;2 пара;Химия;{NEW_TEACHER}",
        ))
        page = self.page(batch)
        token = smart_import.token_of("teacher", NEW_TEACHER)

        self.assertEqual(page.content.decode().count(f'value="{token}|yes"'), 1)
        self.assertContains(page, "строк в файле: 3")

    def test_the_enter_key_does_not_answer_a_question(self):
        page = self.page(self.unknown_teacher_batch()).content.decode()

        self.assertIn("import-default", page)
        self.assertLess(page.index("import-default"), page.index('name="answer"'))

    def test_a_stranger_cannot_answer(self):
        batch = self.unknown_teacher_batch()
        self.client.force_login(self.teacher_user)
        data = {"answer": f"{smart_import.token_of('teacher', NEW_TEACHER)}|yes"}
        response = self.client.post(self.preview_url(batch), data)

        self.assertEqual(response.status_code, 403)
        batch.refresh_from_db()
        self.assertEqual(batch.decisions, {})


OPAQUE = (
    "Колонка А;Колонка Б;Колонка В;Колонка Г;Колонка Д\n"
    "А-01;вт;2;Химия;Иванов И. И.\n"
)
AI_REPLY = {
    "kind": "schedule", "header_row": 0, "comment": "это расписание",
    "columns": {
        "Группа": 0, "День недели": 1, "Номер пары": 2, "Предмет": 3,
        "Преподаватель": 4,
    },
}
AI_SETTINGS = {
    "AI_IMPORT_URL": "http://localhost:11434/v1", "AI_IMPORT_MODEL": "qwen",
}


def model_says(reply, calls=None):
    content = reply if isinstance(reply, str) else json.dumps(reply)

    def post_json(url, payload, headers, timeout, local=True):
        if calls is not None:
            calls.append((url, payload))

        return {"choices": [{"message": {"content": content}}]}

    return mock.patch.object(ai_assist, "post_json", post_json)


def model_is_down():
    def post_json(*args, **kwargs):
        raise ai_assist.AiUnavailable("ИИ-сервер не отвечает")

    return mock.patch.object(ai_assist, "post_json", post_json)


class AiImportTests(AnswerBase):
    def test_without_ai_the_table_stays_unrecognized_and_says_how_to_connect(self):
        batch = self.start(csv_file("x.csv", OPAQUE))
        _tables, plans = smart_import.load_batch(batch)

        self.assertIsNone(plans[0]["kind"])
        page = self.page(batch)

        self.assertContains(page, "AI_IMPORT_URL")
        self.assertNotContains(page, "Спросить ИИ")

    def test_home_page_shows_the_ai_status(self):
        self.login()
        self.assertContains(self.client.get(reverse("import_home")), "не подключён")

        with override_settings(**AI_SETTINGS):
            response = self.client.get(reverse("import_home"))

        self.assertContains(response, "qwen (локально)")

    @override_settings(**AI_SETTINGS)
    def test_ai_recognizes_a_table_the_rules_cannot(self):
        calls = []

        with model_says(AI_REPLY, calls):
            batch = self.start(csv_file("x.csv", OPAQUE))

        _tables, plans = smart_import.load_batch(batch)

        self.assertEqual(len(calls), 1)
        self.assertEqual(plans[0]["kind"], "schedule")
        self.assertEqual(plans[0]["by"], "ai")

        page = self.page(batch)

        self.assertContains(page, "Подобрано ИИ: это расписание")
        self.assertFalse(Day.objects.filter(weekday_id=2, pair_number=2).exists())

        self.apply(batch)

        self.assertTrue(
            Day.objects.filter(group=self.group, weekday_id=2, pair_number=2).exists()
        )
        self.assertTrue(Pair.objects.filter(pair_name="Химия").exists())

    @override_settings(**AI_SETTINGS)
    def test_ai_is_not_asked_when_the_rules_understood_the_table(self):
        calls = []

        with model_says(AI_REPLY, calls):
            self.start(schedule_file("А-01;вт;2 пара;Химия;Иванов И. И."))

        self.assertEqual(calls, [])

    @override_settings(**AI_SETTINGS)
    def test_a_nonsense_answer_is_refused_and_the_table_stays_open(self):
        with model_says({"kind": "rockets", "header_row": 0, "columns": {}}):
            batch = self.start(csv_file("x.csv", OPAQUE))

        _tables, plans = smart_import.load_batch(batch)

        self.assertIsNone(plans[0]["kind"])

    @override_settings(**AI_SETTINGS)
    def test_a_dead_ai_server_does_not_break_the_upload(self):
        with model_is_down():
            response = self.upload(csv_file("x.csv", OPAQUE))

        batch = ImportBatch.objects.order_by("-batch_id").first()

        self.assertRedirects(
            response, self.preview_url(batch), fetch_redirect_response=False
        )
        self.assertTrue(
            any("ИИ недоступен" in text for text in self.texts(response))
        )
        _tables, plans = smart_import.load_batch(batch)
        self.assertIsNone(plans[0]["kind"])

    @override_settings(**AI_SETTINGS)
    def test_ask_ai_button_fills_one_table(self):
        with model_is_down():
            batch = self.start(csv_file("x.csv", OPAQUE))

        page = self.page(batch)

        self.assertContains(page, "Спросить ИИ")

        data = self.form_for(batch, action="recheck")
        data["ask_ai"] = "0"
        self.login()

        with model_says(AI_REPLY):
            response = self.client.post(self.preview_url(batch), data)

        self.assertContains(response, "Подобрано ИИ")
        batch.refresh_from_db()
        self.assertEqual(batch.plan[0]["kind"], "schedule")
        self.assertEqual(batch.plan[0]["by"], "ai")

    @override_settings(**AI_SETTINGS)
    def test_ask_ai_failure_is_shown_and_keeps_the_plan(self):
        with model_is_down():
            batch = self.start(csv_file("x.csv", OPAQUE))

        data = self.form_for(batch, action="recheck")
        data["ask_ai"] = "0"
        self.login()

        with model_is_down():
            response = self.client.post(self.preview_url(batch), data)

        self.assertContains(response, "ИИ-сервер не отвечает")
        batch.refresh_from_db()
        self.assertIsNone(batch.plan[0]["kind"])

    @override_settings(**AI_SETTINGS)
    def test_changing_a_column_by_hand_removes_the_ai_badge(self):
        with model_says(AI_REPLY):
            batch = self.start(csv_file("x.csv", OPAQUE))

        data = self.form_for(batch, action="recheck")
        data["map_0_2"] = ""  # человек убрал столбец «Номер пары»
        self.login()
        self.client.post(self.preview_url(batch), data)
        batch.refresh_from_db()

        self.assertNotEqual(batch.plan[0].get("by"), "ai")

    @override_settings(
        AI_IMPORT_URL="https://api.example.com/v1", AI_IMPORT_MODEL="big",
    )
    def test_a_remote_server_is_refused_without_explicit_permission(self):
        calls = []

        with model_says(AI_REPLY, calls):
            batch = self.start(csv_file("x.csv", OPAQUE))

        _tables, plans = smart_import.load_batch(batch)

        self.assertEqual(calls, [])
        self.assertIsNone(plans[0]["kind"])

    @override_settings(**AI_SETTINGS)
    def test_personal_columns_are_not_sent_to_the_model(self):
        text = (
            "Колонка А;ИИН;Колонка Б;Колонка В;Колонка Г;Колонка Д\n"
            "А-01;990101300123;пн;1;Химия;Иванов И. И.\n"
        )
        reply = {
            "kind": "schedule", "header_row": 0, "comment": "",
            "columns": {
                "Группа": 0, "День недели": 2, "Номер пары": 3,
                "Предмет": 4, "Преподаватель": 5,
            },
        }
        calls = []

        with model_says(reply, calls):
            self.start(csv_file("x.csv", text))

        self.assertEqual(len(calls), 1)
        self.assertNotIn(
            "990101300123", json.dumps(calls[0][1], ensure_ascii=False)
        )
