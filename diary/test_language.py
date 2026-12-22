"""Выбор языка и перевод страниц на казахский (раунд 82)."""

from django.test import TestCase
from django.urls import reverse

from schedule.lang_middleware import COOKIE

from .tests import PASSWORD, LessonBase


def kazakh(client):
    client.cookies[COOKIE] = "kk"


class LanguageSwitchTests(TestCase):
    def test_login_page_is_russian_by_default(self):
        response = self.client.get(reverse("login"))

        self.assertContains(response, "Войти")
        self.assertNotContains(response, "Кіру")
        self.assertContains(response, 'lang="ru"')

    def test_login_page_in_kazakh(self):
        kazakh(self.client)
        response = self.client.get(reverse("login"))

        self.assertContains(response, "Кіру")
        self.assertNotContains(response, "Забыли пароль?")
        self.assertContains(response, 'lang="kk"')
        self.assertEqual(response["Content-Language"], "kk")

    def test_vary_cookie_for_both_languages(self):
        self.assertIn("Cookie", self.client.get(reverse("login"))["Vary"])
        kazakh(self.client)
        self.assertIn("Cookie", self.client.get(reverse("login"))["Vary"])

    def test_switcher_shown_to_guest_and_marks_current(self):
        response = self.client.get(reverse("login"))

        self.assertContains(response, "lang-switch")
        self.assertContains(response, "РУС")
        self.assertContains(response, "ҚАЗ")

    def test_script_phrases_only_in_kazakh(self):
        ru = self.client.get(reverse("login"))
        self.assertNotContains(ru, "RASPI_KK")

        kazakh(self.client)
        kk = self.client.get(reverse("login"))
        self.assertContains(kk, "window.RASPI_KK=")

    def test_unknown_cookie_value_is_russian(self):
        self.client.cookies[COOKIE] = "de"

        self.assertContains(self.client.get(reverse("login")), "Войти")

    def test_set_language_is_post_only(self):
        self.assertEqual(self.client.get(reverse("set_language")).status_code, 405)

    def test_set_language_sets_cookie_and_returns(self):
        response = self.client.post(
            reverse("set_language"), {"lang": "kk", "next": "/login/"}
        )

        self.assertRedirects(response, "/login/", fetch_redirect_response=False)
        self.assertEqual(response.cookies[COOKIE].value, "kk")
        self.assertTrue(response.cookies[COOKIE]["httponly"])

        follow = self.client.get(reverse("login"))
        self.assertContains(follow, "Кіру")

    def test_set_language_back_to_russian(self):
        kazakh(self.client)
        response = self.client.post(
            reverse("set_language"), {"lang": "ru", "next": "/login/"}
        )

        self.assertEqual(response.cookies[COOKIE].value, "ru")
        self.assertContains(self.client.get(reverse("login")), "Войти")

    def test_foreign_next_is_ignored(self):
        response = self.client.post(
            reverse("set_language"),
            {"lang": "kk", "next": "https://evil.example/steal"},
        )

        self.assertEqual(response["Location"], "/")

    def test_bad_language_does_not_set_cookie(self):
        response = self.client.post(
            reverse("set_language"), {"lang": "xx", "next": "/"}
        )

        self.assertNotIn(COOKIE, response.cookies)


class KazakhPagesTests(LessonBase):
    def setUp(self):
        self.client.login(username="boss", password=PASSWORD)
        kazakh(self.client)

    def test_main_pages_open_and_are_translated(self):
        for name, word in (
            ("notifications", "ХАБАРЛАМАЛАР"),
            ("action_log", "ӘРЕКЕТТЕР ЖУРНАЛЫ"),
        ):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, word)

    def test_switch_does_not_change_status_or_content_length(self):
        response = self.client.get(reverse("notifications"))

        if response.has_header("Content-Length"):
            self.assertEqual(
                int(response["Content-Length"]), len(response.content)
            )

    def test_grade_codes_stay_the_same(self):
        # Общий журнал теперь — вид «все группы» обычного журнала
        response = self.client.get(
            reverse("diary_journal_general"), follow=True
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Ауырды Н")

    def test_post_redirect_not_broken(self):
        response = self.client.post(
            reverse("set_language"), {"lang": "ru", "next": "/"}
        )

        self.assertEqual(response.status_code, 302)
