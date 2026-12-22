"""Плавающий поиск: списки, права, ограничения и подключение (раунд 63)."""

from pathlib import Path

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import (
    ROLE_STUDENT,
    ActionLog,
    Group,
    Profile,
    Teacher,
)
from .picker import (
    PICK_LIMIT,
    SOURCES,
    normalize,
    parse_params,
    query_words,
)
from .tests import PASSWORD, BaseTestCase

STATIC = Path(__file__).parent / "static"


class NormalizeTests(SimpleTestCase):
    def test_case_yo_and_spaces(self):
        self.assertEqual(normalize("  Ёлкин   ПЁТР "), "елкин петр")
        self.assertEqual(normalize(None), "")

    def test_words_are_limited(self):
        self.assertEqual(query_words("а б в г д е ж з"), ["а", "б", "в", "г", "д"])
        self.assertEqual(len(query_words("я" * 500)[0]), 40)
        self.assertEqual(query_words("   "), [])

    def test_whole_query_is_cut_before_splitting(self):
        words = query_words("слово " * 100)

        self.assertLessEqual(len(words), 5)

    def test_params_keep_only_numbers(self):
        self.assertEqual(parse_params("students", {"group": "7"}), {"group": 7})
        self.assertEqual(parse_params("students", {"group": "7; drop"}), {})
        self.assertEqual(parse_params("students", {"group": ""}), {})
        self.assertEqual(parse_params("groups", {"group": "7"}), {})

    def test_registry_and_rights(self):
        self.assertEqual(
            {key: staff_only for key, (_, staff_only) in SOURCES.items()},
            {"groups": False, "teachers": False,
             "students": True, "actors": True},
        )


class PickBase(BaseTestCase):
    def student(self, username, last, first, patronymic="", group=None):
        user = get_user_model().objects.create_user(
            username, password=PASSWORD, last_name=last, first_name=first
        )
        Profile.objects.create(
            user=user, role=ROLE_STUDENT, group=group, patronymic=patronymic
        )

        return user

    def group_named(self, name):
        return Group.objects.create(
            group_tag=self.faculty,
            group_name=name, group_course=self.course, shift=self.shift
        )

    def ask(self, user, source, q="", **extra):
        if user is not None:
            self.client.force_login(user)

        return self.client.get(
            reverse("pick"), {"source": source, "q": q, **extra}
        )

    def texts(self, response):
        return [item["text"] for item in response.json()["items"]]


class EndpointTests(PickBase):
    def test_anonymous_is_sent_to_login(self):
        self.client.logout()

        response = self.client.get(reverse("pick"), {"source": "groups"})

        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_unknown_source_is_404_and_post_is_refused(self):
        self.assertEqual(self.ask(self.admin, "everything").status_code, 404)
        self.assertEqual(self.ask(self.admin, "").status_code, 404)

        self.assertEqual(
            self.client.post(reverse("pick"), {"source": "groups"}).status_code,
            405,
        )

    def test_response_is_json_and_not_cached(self):
        response = self.ask(self.admin, "groups")

        self.assertEqual(response["Content-Type"], "application/json")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(
            set(response.json()), {"items", "more", "limit"}
        )
        self.assertEqual(response.json()["limit"], PICK_LIMIT)


class GroupSearchTests(PickBase):
    def setUp(self):
        for name in ("Б-02", "ПА-02", "ПИ-101", "Ёлка-3"):
            self.group_named(name)

    def test_everybody_signed_in_may_search_groups(self):
        for user in (self.admin, self.teacher_user(), self.user):
            self.assertEqual(self.ask(user, "groups").status_code, 200)

    def teacher_user(self):
        return get_user_model().objects.get(profile__teacher=self.teacher)

    def test_substring_any_case(self):
        # Совпадение по любой части названия; начинающиеся с запроса — первыми
        self.assertEqual(self.texts(self.ask(self.admin, "groups", "а-0")),
                         ["А-01", "ПА-02"])
        self.assertEqual(self.texts(self.ask(self.admin, "groups", "пи")),
                         ["ПИ-101"])
        self.assertEqual(self.texts(self.ask(self.admin, "groups", "ПИ-1")),
                         ["ПИ-101"])

    def test_yo_equals_ye_both_ways(self):
        self.assertEqual(self.texts(self.ask(self.admin, "groups", "елка")),
                         ["Ёлка-3"])
        self.assertEqual(self.texts(self.ask(self.admin, "groups", "ЁЛКА")),
                         ["Ёлка-3"])

    def test_names_that_start_with_the_query_go_first(self):
        found = self.texts(self.ask(self.admin, "groups", "а"))

        self.assertEqual(found[0], "А-01")
        self.assertIn("ПА-02", found)
        self.assertIn("Ёлка-3", found)

    def test_every_word_must_match(self):
        self.assertEqual(self.texts(self.ask(self.admin, "groups", "пи 101")),
                         ["ПИ-101"])
        self.assertEqual(self.texts(self.ask(self.admin, "groups", "пи 999")),
                         [])

    def test_like_characters_are_not_wildcards(self):
        self.assertEqual(self.texts(self.ask(self.admin, "groups", "%")), [])
        self.assertEqual(self.texts(self.ask(self.admin, "groups", "_")), [])

    def test_hint_and_id(self):
        item = self.ask(self.admin, "groups", "а-01").json()["items"][0]

        self.assertEqual(item["id"], str(self.group.pk))
        self.assertEqual(item["hint"], "1 курс · 1 смена")

    def test_empty_query_lists_the_first_groups(self):
        found = self.texts(self.ask(self.admin, "groups"))

        # порядок задаёт сортировка базы (у неё свои правила для «Ё»)
        self.assertEqual(
            set(found), {"А-01", "Б-02", "ПА-02", "ПИ-101", "Ёлка-3"}
        )
        self.assertEqual(len(found), 5)

    def test_cap_and_more_flag(self):
        for number in range(15):
            self.group_named(f"Гр-{number:02d}")

        response = self.ask(self.admin, "groups", "гр").json()

        self.assertEqual(len(response["items"]), PICK_LIMIT)
        self.assertTrue(response["more"])
        # уточнили — всё поместилось
        narrow = self.ask(self.admin, "groups", "гр-1").json()
        self.assertEqual(len(narrow["items"]), 5)
        self.assertFalse(narrow["more"])

    def test_exactly_the_limit_is_not_more(self):
        for number in range(PICK_LIMIT):
            self.group_named(f"Ровно-{number}")

        response = self.ask(self.admin, "groups", "ровно").json()

        self.assertEqual(len(response["items"]), PICK_LIMIT)
        self.assertFalse(response["more"])

    def test_silly_queries_do_not_break(self):
        for query in ("я" * 1000, "а " * 200, "'; DROP TABLE x; --", "\x00"):
            with self.subTest(query=query[:12]):
                self.assertEqual(
                    self.ask(self.admin, "groups", query).status_code, 200
                )


class TeacherSearchTests(PickBase):
    def test_only_teachers_with_accounts(self):
        Teacher.objects.create(teacher_name="Безучётный Б. Б.")

        found = self.texts(self.ask(self.user, "teachers"))

        self.assertEqual(found, ["Иванов И. И."])
        self.assertEqual(
            self.texts(self.ask(self.user, "teachers", "иван")),
            ["Иванов И. И."],
        )
        self.assertEqual(self.texts(self.ask(self.user, "teachers", "безуч")), [])


class StudentSearchTests(PickBase):
    def setUp(self):
        self.other = self.group_named("Б-02")
        self.anna = self.student("anna", "Иванова", "Анна", "Петровна",
                                 self.group)
        self.maria = self.student("maria", "Иванова", "Мария", "", self.group)
        self.boris = self.student("boris", "Борисов", "Борис", "", self.other)
        self.loner = self.student("loner", "Одинокий", "Олег")

    def test_staff_only(self):
        teacher = get_user_model().objects.get(profile__teacher=self.teacher)

        for user in (teacher, self.user):
            self.assertEqual(self.ask(user, "students", "ив").status_code, 403)

        self.assertEqual(self.ask(self.admin, "students", "ив").status_code, 200)

    def test_by_surname_name_patronymic_and_login(self):
        for query in ("иванова", "анна", "петровна", "anna", "ПЕТРОВ"):
            with self.subTest(query=query):
                self.assertIn(
                    "Иванова Анна Петровна",
                    self.texts(self.ask(self.admin, "students", query)),
                )

    def test_two_words_narrow_the_list(self):
        self.assertEqual(
            self.texts(self.ask(self.admin, "students", "иванова анна")),
            ["Иванова Анна Петровна"],
        )
        self.assertEqual(
            self.texts(self.ask(self.admin, "students", "анна иванова")),
            ["Иванова Анна Петровна"],
        )

    def test_group_rule_limits_the_list(self):
        everyone = self.texts(self.ask(self.admin, "students", "и"))
        only = self.ask(self.admin, "students", "и", group=self.group.pk)

        self.assertIn("Борисов Борис", everyone)
        self.assertEqual(
            self.texts(only), ["Иванова Анна Петровна", "Иванова Мария"]
        )

    def test_bad_group_rule_is_ignored(self):
        found = self.texts(
            self.ask(self.admin, "students", "борис", group="1; DROP")
        )

        self.assertEqual(found, ["Борисов Борис"])

    def test_id_is_the_user_and_hint_is_the_group(self):
        item = self.ask(self.admin, "students", "борисов").json()["items"][0]

        self.assertEqual(item["id"], str(self.boris.pk))
        self.assertEqual(item["hint"], "Б-02")

    def test_student_without_group_has_no_hint(self):
        item = self.ask(self.admin, "students", "одинокий").json()["items"][0]

        self.assertEqual(item["hint"], "")

    def test_teachers_and_admins_are_not_students(self):
        self.assertEqual(self.texts(self.ask(self.admin, "students", "admin")), [])
        self.assertEqual(
            self.texts(self.ask(self.admin, "students", "teacherivanov")), []
        )

    def test_surname_match_goes_before_other_matches(self):
        self.student("sonya", "Анисимова", "Софья", "", self.group)
        found = self.texts(self.ask(self.admin, "students", "ан"))

        # «Анисимова» начинается с «ан», а у «Иванова …» «ан» только внутри
        self.assertEqual(found[0], "Анисимова Софья")

    def test_cap(self):
        for number in range(14):
            self.student(f"mass{number}", f"Масс{number:02d}", "Ма")

        response = self.ask(self.admin, "students", "масс").json()

        self.assertEqual(len(response["items"]), PICK_LIMIT)
        self.assertTrue(response["more"])

    def test_query_count_does_not_depend_on_rows(self):
        for number in range(10):
            self.student(f"q{number}", f"Запрос{number}", "З", "", self.other)

        self.client.force_login(self.admin)

        # Вход в счёт не идёт: считаем только сам поиск
        with CaptureQueriesContext(connection) as queries:
            self.ask(None, "students", "запрос")

        self.assertLessEqual(len(queries), 4)


class ActorSearchTests(PickBase):
    def setUp(self):
        for name in ("admin", "admin", "Иванов И. И.", "ivan@gmail.com", ""):
            ActionLog.objects.create(
                actor_name=name, area="schedule", action="update",
                summary="x",
            )

    def test_staff_only(self):
        self.assertEqual(self.ask(self.user, "actors").status_code, 403)

    def test_distinct_names_without_empty(self):
        found = self.texts(self.ask(self.admin, "actors"))

        self.assertEqual(len(found), 3)
        self.assertEqual(set(found), {"admin", "Иванов И. И.", "ivan@gmail.com"})

    def test_filter_and_value_is_the_name(self):
        # Кириллица не находит латиницу и наоборот: ищем по буквам запроса
        response = self.ask(self.admin, "actors", "иван").json()

        self.assertEqual(
            [item["id"] for item in response["items"]], ["Иванов И. И."]
        )

        response = self.ask(self.admin, "actors", "ivan").json()

        self.assertEqual(
            {item["id"]: item["text"] for item in response["items"]},
            {"ivan@gmail.com": "ivan@gmail.com"},
        )

    def test_cap(self):
        for number in range(14):
            ActionLog.objects.create(
                actor_name=f"user{number:02d}", area="changes",
                action="create", summary="x",
            )

        response = self.ask(self.admin, "actors", "user").json()

        self.assertEqual(len(response["items"]), PICK_LIMIT)
        self.assertTrue(response["more"])


class WiringTests(PickBase):
    def test_script_is_on_every_page_with_its_address(self):
        self.client.force_login(self.admin)

        for name in ("users", "action_log", "groups"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))

                self.assertContains(response, "picker.js")
                self.assertContains(
                    response, f'data-url="{reverse("pick")}"'
                )

    def test_users_page_marks_group_selects(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("users"))
        html = response.content.decode()

        # фильтр по группе и выбор группы в строке (каждого) студента
        self.assertGreaterEqual(html.count('data-pick="groups"'), 2)
        self.assertContains(
            response, 'id="user-group" name="group" data-pick="groups"'
        )

    def test_log_page_marks_user_and_group_selects(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("action_log"))

        self.assertContains(response, 'data-pick="actors"', count=1)
        self.assertContains(response, 'data-pick="groups"', count=1)

    def test_native_selects_are_still_there(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("action_log"))

        self.assertContains(response, '<select id="log-user"')
        self.assertContains(response, '<select id="log-group"')


class StaticTests(SimpleTestCase):
    def test_script_rules(self):
        script = (STATIC / "picker.js").read_text(encoding="utf-8")

        for marker in (
            'select[data-pick]', "data-pick-label", "data-pick-from",
            "raspisite:pick:", "localStorage", "RECENT_MAX = 5",
            "AbortController", "DELAY", 'element("button", "pick-call", "ъ")',
            'event.key === "ъ"', "SHEET_BELOW", "aria-live",
            "is-sheet", 'new Event("change"', "new Option(",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, script)

        # текст результатов вставляется как текст, не как разметка
        self.assertNotIn("innerHTML", script)

    def test_panel_css(self):
        css = (STATIC / "style.css").read_text(encoding="utf-8")

        for selector in (".pick-panel {", ".pick-panel.is-sheet {",
                         ".pick-call {", ".pick-input {", ".pick-item {",
                         ".pick-panel[hidden]"):
            with self.subTest(selector=selector):
                self.assertIn(selector, css)

        # на телефоне поле ввода не меньше 16px, иначе iOS приближает страницу
        self.assertRegex(css, r"\.pick-input \{[^}]*font-size: 16px")
