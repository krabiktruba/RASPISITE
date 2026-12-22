"""Кнопка оформления: cookie, атрибут data-theme, безопасный возврат (раунд 83)."""

from django.test import TestCase
from django.urls import reverse

from schedule.theme import COOKIE


class ThemeSwitchTests(TestCase):
    def page(self):
        return self.client.get(reverse("login"))

    def test_no_attribute_by_default(self):
        self.assertNotContains(self.page(), "data-theme=")

    def test_attribute_follows_cookie(self):
        for theme in ("dark", "light"):
            with self.subTest(theme=theme):
                self.client.cookies[COOKIE] = theme

                self.assertContains(self.page(), f'data-theme="{theme}"')

    def test_unknown_cookie_is_ignored(self):
        self.client.cookies[COOKIE] = "<script>"

        self.assertNotContains(self.page(), "data-theme=")
        self.assertNotContains(self.page(), "<script>alert")

    def test_button_offers_next_theme(self):
        self.assertContains(self.page(), 'value="light"')

        self.client.cookies[COOKIE] = "light"
        self.assertContains(self.page(), 'value="dark"')

        self.client.cookies[COOKIE] = "dark"
        self.assertContains(self.page(), 'value="auto"')

    def test_set_theme_is_post_only(self):
        self.assertEqual(self.client.get(reverse("set_theme")).status_code, 405)

    def test_set_theme_sets_cookie_and_returns(self):
        response = self.client.post(
            reverse("set_theme"), {"theme": "dark", "next": "/login/"}
        )

        self.assertRedirects(response, "/login/", fetch_redirect_response=False)
        self.assertEqual(response.cookies[COOKIE].value, "dark")
        self.assertContains(self.page(), 'data-theme="dark"')

    def test_auto_is_stored_too(self):
        self.client.cookies[COOKIE] = "dark"
        response = self.client.post(
            reverse("set_theme"), {"theme": "auto", "next": "/"}
        )

        self.assertEqual(response.cookies[COOKIE].value, "auto")
        self.assertNotContains(self.page(), "data-theme=")

    def test_bad_theme_does_not_set_cookie(self):
        response = self.client.post(
            reverse("set_theme"), {"theme": "neon", "next": "/"}
        )

        self.assertNotIn(COOKIE, response.cookies)

    def test_foreign_next_is_ignored(self):
        response = self.client.post(
            reverse("set_theme"),
            {"theme": "dark", "next": "https://evil.example/"},
        )

        self.assertEqual(response["Location"], "/")

    def test_works_together_with_kazakh(self):
        self.client.cookies["raspi_lang"] = "kk"
        self.client.cookies[COOKIE] = "dark"
        page = self.page()

        self.assertContains(page, 'data-theme="dark"')
        self.assertContains(page, 'lang="kk"')
        self.assertContains(page, "Безендіру: қараңғы")
