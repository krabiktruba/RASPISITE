"""ИИ-помощник загрузки: настройки, что уходит модели, проверка ответа
(Django не нужен, сеть не используется)."""

import json
import unittest

from schedule import ai_assist as ai
from schedule.table_read import Table


def table(rows):
    return Table("f", "t", rows, list(range(1, len(rows) + 1)))


GOOD_REPLY = {
    "kind": "schedule", "header_row": 0,
    "columns": {
        "Группа": 0, "День недели": 1, "Номер пары": 2, "Предмет": 3,
        "Преподаватель": 4,
    },
    "comment": "заголовки совпали",
}

ROWS = [
    ["Топ", "Wkd", "№", "Subj", "Teacher"],
    ["ПО-107", "пн", "1", "Алгебра", "Иванов И. И."],
]


def fake_post(reply, calls=None):
    def post(url, payload, headers, timeout):
        if calls is not None:
            calls.append((url, payload, headers, timeout))

        content = reply if isinstance(reply, str) else json.dumps(reply)

        return {"choices": [{"message": {"content": content}}]}

    return post


CONFIG = ai.parse_config("http://localhost:11434/v1", "qwen")


class ConfigTests(unittest.TestCase):
    def test_not_configured(self):
        self.assertIsNone(ai.parse_config("", "m"))
        self.assertIsNone(ai.parse_config("http://localhost:1/v1", ""))

    def test_parsing(self):
        config = ai.parse_config(" http://localhost:11434/v1/ ", "m", "k", "45")

        self.assertEqual(config.url, "http://localhost:11434/v1")
        self.assertEqual((config.key, config.timeout), ("k", 45))
        self.assertFalse(config.allow_remote)

    def test_timeout_is_bounded_and_forgiving(self):
        self.assertEqual(ai.parse_config("http://l/v1", "m", timeout="x").timeout, 30)
        self.assertEqual(ai.parse_config("http://l/v1", "m", timeout="1").timeout, 3)
        self.assertEqual(ai.parse_config("http://l/v1", "m", timeout="9999").timeout, 300)

    def test_local_addresses(self):
        for url in (
            "http://localhost:11434/v1", "http://127.0.0.1:8080/v1",
            "http://192.168.1.5/v1", "http://10.0.0.2:1234/v1",
            "http://[::1]:11434/v1",
        ):
            with self.subTest(url=url):
                self.assertTrue(ai.is_local_url(url))

        for url in (
            "https://api.example.com/v1", "http://8.8.8.8/v1",
            "http://localhost.evil.com/v1",
        ):
            with self.subTest(url=url):
                self.assertFalse(ai.is_local_url(url))

    def test_remote_needs_a_flag(self):
        remote = ai.parse_config("https://api.example.com/v1", "m")

        with self.assertRaisesRegex(ai.AiError, "не локальный"):
            ai.check_allowed(remote)

        ai.check_allowed(ai.parse_config("https://api.example.com/v1", "m", allow_remote=True))

    def test_bad_scheme(self):
        with self.assertRaisesRegex(ai.AiError, "http"):
            ai.check_allowed(ai.parse_config("file:///etc/passwd", "m"))

    def test_status(self):
        self.assertEqual(ai.status_text(None), "")
        self.assertEqual(ai.status_text(CONFIG), "qwen (локально)")


class WhatGoesOutTests(unittest.TestCase):
    def test_cells_are_scrubbed(self):
        text = "Иванов 123456789012 тел +7 701 123 45 67 мейл a.b@mail.ru"
        scrubbed = ai.scrub_cell(text)

        self.assertNotIn("123456789012", scrubbed)
        self.assertNotIn("701", scrubbed)
        self.assertNotIn("@", scrubbed)
        self.assertIn("<ИИН>", scrubbed)
        self.assertIn("<телефон>", scrubbed)
        self.assertIn("<почта>", scrubbed)

    def test_long_cells_are_cut(self):
        self.assertEqual(len(ai.scrub_cell("а" * 500)), ai.CELL_CHARS)

    def test_ordinary_numbers_survive(self):
        self.assertEqual(ai.scrub_cell("ПО-107 каб. 215 8.30"), "ПО-107 каб. 215 8.30")

    def test_personal_columns_are_not_sent_at_all(self):
        rows = [
            ["Группа", "ИИН", "Телефон", "Предмет", "Заметки"],
            ["ПО-107", "990101300123", "+7 701 000 00 00", "Алгебра", "звонить 87011234567"],
            ["ПО-107", "990101300124", "+7 701 000 00 01", "Физика", "ок"],
        ]
        sample, kept = ai.sample_of(rows)
        sent = json.dumps(sample, ensure_ascii=False)

        self.assertEqual(kept, [0, 3, 4])
        self.assertNotIn("9901013", sent)
        self.assertNotIn("701", sent)
        self.assertNotIn("87011234567", sent)

    def test_a_column_full_of_numbers_that_look_personal_is_dropped(self):
        rows = [["Код", "Группа"]] + [[f"99010130012{n}", "ПО-107"] for n in range(5)]
        _sample, kept = ai.sample_of(rows)

        self.assertEqual(kept, [1])

    def test_limits(self):
        rows = [[str(c) for c in range(40)] for _ in range(50)]
        sample, kept = ai.sample_of(rows)

        self.assertEqual(len(sample), ai.SAMPLE_ROWS)
        self.assertEqual(len(kept), ai.SAMPLE_COLUMNS)

    def test_the_prompt_lists_types_and_the_table(self):
        sample, _ = ai.sample_of(ROWS)
        messages = ai.build_messages(sample)
        text = messages[1]["content"]

        self.assertEqual(messages[0]["role"], "system")
        for word in ("schedule", "bells", "teachers", "groups", "pairs", "Кабинет"):
            self.assertIn(word, text)
        self.assertIn("строка 1: 0=ПО-107; 1=пн", text)


class ChatTests(unittest.TestCase):
    def test_request_shape_without_key(self):
        calls = []
        ai.chat(CONFIG, [{"role": "user", "content": "x"}], post=fake_post("ok", calls))
        [(url, payload, headers, timeout)] = calls

        self.assertEqual(url, "http://localhost:11434/v1/chat/completions")
        self.assertEqual(payload["model"], "qwen")
        self.assertEqual(payload["temperature"], 0)
        self.assertFalse(payload["stream"])
        self.assertNotIn("Authorization", headers)
        self.assertEqual(timeout, 30)

    def test_key_goes_in_a_header(self):
        calls = []
        config = ai.parse_config("http://localhost:1/v1", "m", key="secret")
        ai.chat(config, [], post=fake_post("ok", calls))

        self.assertEqual(calls[0][2]["Authorization"], "Bearer secret")

    def test_remote_is_refused_before_any_request(self):
        calls = []
        remote = ai.parse_config("https://api.example.com/v1", "m")

        with self.assertRaises(ai.AiError):
            ai.chat(remote, [], post=fake_post("ok", calls))

        self.assertEqual(calls, [])

    def test_odd_replies(self):
        for reply in ({}, {"choices": []}, {"choices": [{"message": {}}]},
                      {"choices": [{"message": {"content": "  "}}]}):
            with self.subTest(reply=reply):
                with self.assertRaises(ai.AiError):
                    ai.chat(CONFIG, [], post=lambda *a, r=reply: r)


class JsonTests(unittest.TestCase):
    def test_plain_fenced_and_chatty(self):
        body = '{"kind": "pairs"}'

        for text in (body, f"```json\n{body}\n```", f"Вот ответ: {body}. Удачи!"):
            with self.subTest(text=text):
                self.assertEqual(ai.extract_json(text), {"kind": "pairs"})

    def test_garbage(self):
        for text in ("нет json", "{сломан", "[1, 2]", ""):
            with self.subTest(text=text):
                with self.assertRaises(ai.AiError):
                    ai.extract_json(text)


class PlanTests(unittest.TestCase):
    def reply(self, **changes):
        data = json.loads(json.dumps(GOOD_REPLY))
        data.update(changes)

        return data

    def test_good_reply_becomes_a_plan(self):
        plan = ai.plan_from_reply(self.reply(), table(ROWS))

        self.assertEqual(plan["kind"], "schedule")
        self.assertEqual(plan["header_row"], 0)
        self.assertEqual(plan["map"]["Предмет"], 3)
        self.assertEqual(plan["by"], "ai")
        self.assertEqual(plan["comment"], "заголовки совпали")
        self.assertFalse(plan["auto"])

    def test_unknown_or_missing_kind(self):
        for kind in ("none", "", None, "weather", "teachers; DROP"):
            with self.subTest(kind=kind):
                with self.assertRaises(ai.AiError):
                    ai.plan_from_reply(self.reply(kind=kind), table(ROWS))

    def test_header_row_must_exist(self):
        for value in (None, -1, 99, "x", True, 1.5):
            with self.subTest(value=value):
                with self.assertRaises(ai.AiError):
                    ai.plan_from_reply(self.reply(header_row=value), table(ROWS))

    def test_invented_fields_and_columns_are_dropped(self):
        columns = dict(GOOD_REPLY["columns"], Цвет=1, Кабинет=99, Неделя=None)
        plan = ai.plan_from_reply(self.reply(columns=columns), table(ROWS))

        self.assertNotIn("Цвет", plan["map"])
        self.assertNotIn("Кабинет", plan["map"])
        self.assertNotIn("Неделя", plan["map"])

    def test_a_column_cannot_be_used_twice(self):
        columns = dict(GOOD_REPLY["columns"])
        columns["Предмет"] = 0

        with self.assertRaisesRegex(ai.AiError, "Предмет"):
            ai.plan_from_reply(self.reply(columns=columns), table(ROWS))

    def test_missing_required_is_refused(self):
        columns = {"Группа": 0, "День недели": 1}

        with self.assertRaisesRegex(ai.AiError, "не нашёл столбцы"):
            ai.plan_from_reply(self.reply(columns=columns), table(ROWS))

    def test_columns_must_be_an_object(self):
        with self.assertRaises(ai.AiError):
            ai.plan_from_reply(self.reply(columns=[0, 1]), table(ROWS))

    def test_digits_in_text_are_accepted(self):
        columns = {key: str(value) for key, value in GOOD_REPLY["columns"].items()}
        plan = ai.plan_from_reply(self.reply(columns=columns), table(ROWS))

        self.assertEqual(plan["map"]["Группа"], 0)

    def test_hidden_columns_cannot_be_chosen(self):
        with self.assertRaisesRegex(ai.AiError, "не нашёл столбцы"):
            ai.plan_from_reply(self.reply(), table(ROWS), shown={0, 1, 2, 3})

    def test_comment_is_cleaned_and_cut(self):
        plan = ai.plan_from_reply(self.reply(comment="а\n\nб " * 200), table(ROWS))

        self.assertLessEqual(len(plan["comment"]), 200)
        self.assertNotIn("\n", plan["comment"])


class SuggestTests(unittest.TestCase):
    def test_end_to_end_with_a_fake_model(self):
        calls = []
        plan = ai.suggest(table(ROWS), CONFIG, post=fake_post(
            "Ответ:\n```json\n" + json.dumps(GOOD_REPLY) + "\n```", calls
        ))

        self.assertEqual(plan["kind"], "schedule")
        self.assertEqual(len(calls), 1)

    def test_personal_data_never_reaches_the_model(self):
        rows = [
            ["Группа", "ИИН", "День", "№", "Предмет", "Преподаватель"],
            ["ПО-107", "990101300123", "пн", "1", "Алгебра", "Иванов И. И."],
        ]
        calls = []
        reply = {
            "kind": "schedule", "header_row": 0, "comment": "",
            "columns": {
                "Группа": 0, "День недели": 2, "Номер пары": 3,
                "Предмет": 4, "Преподаватель": 5,
            },
        }
        ai.suggest(table(rows), CONFIG, post=fake_post(reply, calls))
        sent = json.dumps(calls[0][1], ensure_ascii=False)

        self.assertNotIn("990101300123", sent)
        self.assertNotIn("ИИН", sent)

    def test_empty_table(self):
        with self.assertRaises(ai.AiError):
            ai.suggest(table([[""]]), CONFIG, post=fake_post("{}"))

    def test_a_bad_answer_is_an_error_not_a_plan(self):
        with self.assertRaises(ai.AiError):
            ai.suggest(table(ROWS), CONFIG, post=fake_post("не знаю"))


if __name__ == "__main__":
    unittest.main()
