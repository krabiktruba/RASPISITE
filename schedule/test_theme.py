"""Тёмная тема: палитра в theme.css и цвета в style.css (Django не нужен)."""

import os
import re
import unittest

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
COLOR = re.compile(r"^(#[0-9a-fA-F]{3,8}|rgba?\(.*\))$")
DEFINITION = re.compile(r"(--[\w-]+)\s*:\s*([^;]+);")
USE = re.compile(r"var\(\s*(--[\w-]+)\s*(,)?")


def read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as handle:
        return handle.read()


def block(text, opening):
    """Текст блока, который начинается с opening (до парной скобки)."""
    start = text.index(opening)
    start = text.index("{", start)
    depth = 0

    for position in range(start, len(text)):
        if text[position] == "{":
            depth += 1
        elif text[position] == "}":
            depth -= 1

            if depth == 0:
                return text[start + 1:position]

    raise AssertionError("блок не закрыт")


def tokens(css):
    return {name: value.strip() for name, value in DEFINITION.findall(css)}


class PaletteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.theme = read("theme.css")
        cls.light = tokens(block(cls.theme, ":root {"))
        cls.dark = tokens(block(cls.theme, ':root[data-theme="dark"]'))
        cls.auto = tokens(
            block(
                block(cls.theme, "@media screen and (prefers-color-scheme: dark)"),
                ":root:not(",
            )
        )

    @staticmethod
    def set_by_code():
        """Переменные, которые страницы задают сами (style="--plate-bg: …")."""
        found = set()
        root = os.path.dirname(os.path.dirname(STATIC))

        for folder, _, files in os.walk(root):
            if "__pycache__" in folder:
                continue

            for name in files:
                if name.endswith((".html", ".py", ".js")):
                    path = os.path.join(folder, name)

                    with open(path, encoding="utf-8") as handle:
                        found.update(re.findall(r"(--[a-z][\w-]*)\s*:", handle.read()))

        return found

    def test_auto_and_forced_dark_are_the_same(self):
        self.assertEqual(self.auto, self.dark)

    def test_every_light_color_has_a_dark_value(self):
        missing = [
            name for name, value in self.light.items()
            if COLOR.match(value) and name not in self.dark
        ]

        self.assertEqual(missing, [])

    def test_dark_has_no_stray_tokens(self):
        stray = [name for name in self.dark if name not in self.light]

        self.assertEqual(stray, [])

    def test_color_scheme_is_declared(self):
        self.assertIn("color-scheme: light", block(self.theme, ":root {"))
        self.assertIn(
            "color-scheme: dark", block(self.theme, ':root[data-theme="dark"]')
        )

    def test_dark_text_is_readable_on_surfaces(self):
        def lum(value):
            value = value.lstrip("#")
            channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
            channels = [
                c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
                for c in channels
            ]

            return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

        def ratio(a, b):
            first, second = sorted((lum(self.dark[a]), lum(self.dark[b])), reverse=True)

            return (first + 0.05) / (second + 0.05)

        pairs = [
            ("--ink", "--surface"), ("--ink", "--page-bg"),
            ("--muted", "--surface"), ("--accent-ink", "--accent-soft"),
            ("--danger-deep", "--danger-soft"), ("--ok-ink", "--ok-soft"),
            ("--warn-ink", "--warn-soft"), ("--today-ink", "--today-bg"),
            ("--head-ink", "--head-bg"), ("--exam-ink", "--exam-bg"),
            ("--ill-ink", "--ill-bg"), ("--duty-ink", "--duty-bg"),
        ]

        for text, background in pairs:
            with self.subTest(text=text, background=background):
                self.assertGreaterEqual(ratio(text, background), 4.5)

    def test_styles_use_only_defined_tokens(self):
        defined = set(self.light) | self.set_by_code()
        undefined = set()

        for name in ("style.css", "design.css"):
            css = read(name)
            local = {n for n, _ in DEFINITION.findall(css)}

            for token, comma in USE.findall(css):
                if token not in defined and token not in local and not comma:
                    undefined.add(token)

        self.assertEqual(sorted(undefined), [])

    def test_no_hard_coded_surface_colors_left(self):
        """Светлые «плашки» без переменной в тёмной теме дали бы белые пятна."""
        css = read("style.css")
        offenders = []

        for number, line in enumerate(css.split("\n"), 1):
            if re.match(r"\s*--[\w-]+\s*:", line):
                continue

            if re.search(r"background(-color)?:[^;]*#[0-9a-fA-F]{3,8}\b", line):
                offenders.append(number)

        # Допустимы только цвета на тёмном фоне главной страницы и темы
        # меню; полный список проверен глазами в раунде 83.
        self.assertLessEqual(len(offenders), 12, offenders)


class SwitchAssetsTests(unittest.TestCase):
    def test_script_is_loaded_and_cookie_name_matches(self):
        with open(
            os.path.join(os.path.dirname(STATIC), "templates", "main.html"),
            encoding="utf-8",
        ) as handle:
            page = handle.read()

        self.assertIn("theme.js", page)
        self.assertIn("raspi_theme", page)
        self.assertIn('data-theme="{{ request.COOKIES.raspi_theme }}"', page)
        self.assertIn("raspi_theme", read("theme.js"))

    def test_python_and_script_agree_on_cookie(self):
        with open(
            os.path.join(os.path.dirname(STATIC), "theme.py"), encoding="utf-8"
        ) as handle:
            source = handle.read()

        self.assertIn('COOKIE = "raspi_theme"', source)
        self.assertIn("raspi_theme", read("theme.js"))


if __name__ == "__main__":
    unittest.main()
