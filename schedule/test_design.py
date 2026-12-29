"""Палитра, слой оформления, подсказки и загрузчик (раунд 48)."""

import re

from django.conf import settings
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

STATIC = settings.BASE_DIR / "schedule" / "static"


def read(name):
    return (STATIC / name).read_text(encoding="utf-8")


def light_block():
    """Текст светлого блока «:root { … }» из theme.css (до первой «}»)."""
    text = read("theme.css")
    start = text.index(":root {")

    return text[start:text.index("}", start)]


def tokens():
    """{--имя: значение} светлой палитры (тёмная проверяется в test_theme)."""
    found = re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", light_block())

    return dict(found)


# Переменные, которые задаёт не CSS, а код (inline style: периоды, плашки,
# типы оценок); в style.css они только читаются
SET_BY_CODE = {
    "--plate-bg", "--plate-ink", "--plate-edge", "--veil-bg", "--veil-ink",
    "--period-bg", "--period-edge", "--swatch", "--swatch-bg", "--swatch-edge",
    "--type-base", "--type-ink", "--type-soft",
}


def luminance(color):
    channels = []

    for index in (1, 3, 5):
        value = int(color[index:index + 2], 16) / 255
        channels.append(
            value / 12.92 if value <= 0.03928
            else ((value + 0.055) / 1.055) ** 2.4
        )

    red, green, blue = channels

    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first, second):
    light, dark = sorted((luminance(first), luminance(second)), reverse=True)

    return (light + 0.05) / (dark + 0.05)


class ThemeTests(SimpleTestCase):
    def test_every_used_variable_is_defined(self):
        defined = set(re.findall(
            r"(--[a-z0-9-]+)\s*:",
            read("theme.css") + read("style.css") + read("design.css"),
        ))
        used = set(re.findall(
            r"var\((--[a-z0-9-]+)", read("style.css") + read("design.css")
        ))

        self.assertEqual(used - defined - SET_BY_CODE, set())

    def test_palette_colours_are_not_hard_coded_in_style(self):
        css = read("style.css")
        body = "\n".join(
            line for line in css.splitlines()
            if not line.strip().startswith("--")
        )

        for name in ("--accent", "--ink", "--muted", "--line", "--danger",
                     "--ok-ink", "--warn-line"):
            value = tokens()[name]
            self.assertNotIn(value, body, f"{name} записан HEX-кодом")

    def test_main_colours_follow_the_owner_decisions(self):
        values = tokens()

        # Шапки таблиц тёмно-синие, текст в них белый
        self.assertEqual(values["--head-ink"], "#ffffff")
        self.assertGreater(contrast(values["--head-bg"], "#ffffff"), 7)
        # «Сегодня» жёлтое и читается
        self.assertGreater(
            contrast(values["--today-bg"], values["--today-ink"]), 7
        )
        # Белый на основном синем и на подсказке читается
        self.assertGreater(contrast(values["--accent"], "#ffffff"), 4.5)
        self.assertGreater(contrast(values["--tip-bg"], "#ffffff"), 7)
        # Фон страницы не белый, а голубоватый
        self.assertNotEqual(values["--page-bg"], "#ffffff")
        self.assertGreater(
            int(values["--page-bg"][5:7], 16),
            int(values["--page-bg"][1:3], 16),
        )

    def test_dark_theme_hook_is_only_variables(self):
        """Цвета лежат в :root, чтобы тёмную тему можно было добавить,
        переопределив переменные, и не трогая style.css."""
        css = re.sub(r"/\*.*?\*/", "", read("theme.css"), flags=re.DOTALL)
        selectors = re.findall(r"^([^\s{}][^{}]*)\{", css, flags=re.MULTILINE)

        # светлая палитра и две тёмные (по системе и по кнопке); тёмные
        # только для экрана, на печать идёт светлая (раунд 84)
        self.assertEqual(
            [item.strip() for item in selectors],
            [":root", "@media screen and (prefers-color-scheme: dark)",
             "@media screen"],
        )


class DesignLayerTests(SimpleTestCase):
    def test_every_table_header_is_dark_blue_with_white_text(self):
        css = read("design.css")

        self.assertRegex(
            css,
            r"table thead th:not\(\.is-today\) \{\s*"
            r"background: var\(--head-bg\) !important;",
        )
        self.assertIn("color: var(--head-ink) !important;", css)

    def test_today_is_yellow_everywhere(self):
        css = read("design.css")

        for selector in (".day-card.is-today", ".weekday-tab.is-today",
                         ".calendar-cell.is-today", ".legend-box.is-today",
                         ".mini-cell.is-today a", "th.diary-day.is-today"):
            self.assertIn(selector, css)

        self.assertIn("var(--today-line)", css)

    def test_day_cards_and_workshop_forms_have_a_frame(self):
        css = read("design.css")

        self.assertRegex(
            css, r"\.day-card,\s*\.diary-group-tile \{\s*"
                 r"border: 1\.5px solid var\(--frame-strong\);"
        )
        self.assertIn("#workshop-page .workshop-card", css)

    def test_rooms_are_as_big_as_subjects(self):
        # Название пары — 16px; кабинет не мельче
        self.assertGreaterEqual(int(tokens()["--room-size"][:-2]), 16)
        self.assertIn("var(--room-size)", read("style.css"))

    def test_motion_can_be_turned_off(self):
        css = read("design.css")

        self.assertIn("prefers-reduced-motion: reduce", css)
        self.assertIn("@media print", css)


class TooltipAndLoaderTests(SimpleTestCase):
    def test_tooltip_cannot_be_selected(self):
        css = read("design.css")
        block = css[css.index(".tip {"):css.index(".tip[hidden]")]

        self.assertIn("user-select: none;", block)
        self.assertIn("pointer-events: none;", block)
        self.assertIn("html.tip-lock", css)

    def test_tooltip_script_handles_mouse_keyboard_and_touch(self):
        script = read("tooltip.js")

        for marker in ("data-tip", "mouseover", "focusin", "touchstart",
                       "contextmenu", "Escape", "aria-label",
                       "removeAllRanges", "MutationObserver"):
            self.assertIn(marker, script)

    def test_loader_is_small_corner_r_in_a_circle(self):
        css = read("design.css")
        block = css[css.index(".page-loader {"):css.index("html.is-loading")]

        self.assertIn("position: fixed;", block)
        self.assertIn("top: 8px;", block)
        self.assertIn("left: 8px;", block)
        self.assertIn("border-radius: 50%;", block)

    def test_loader_script_has_delay_and_safety_timeout(self):
        script = read("loader.js")

        for marker in ("DELAY_MS", "SAFETY_MS", "pageshow", "pagehide",
                       "data-no-loader", "SiteLoader"):
            self.assertIn(marker, script)


class MainTemplateTests(TestCase):
    def test_new_files_are_linked_in_the_right_order(self):
        html = self.client.get(reverse("login")).content.decode()

        theme = html.index("theme.css")
        style = html.index("style.css")
        design = html.index("design.css")

        self.assertLess(theme, style)
        self.assertLess(style, design)
        self.assertIn("tooltip.js", html)
        self.assertIn("loader.js", html)
        self.assertIn('class="page-loader"', html)
        self.assertIn('class="page-loader-r">R<', html)

    def test_page_loader_is_hidden_from_screen_readers(self):
        html = self.client.get(reverse("login")).content.decode()

        self.assertRegex(
            html, r'<div class="page-loader" aria-hidden="true">'
        )


class TemplateCommentTests(SimpleTestCase):
    """«{# … #}» в Django однострочный: если закрывающее «#}» на другой
    строке, текст комментария выводится на страницу как есть (раунд 87)."""

    def test_no_multiline_hash_comments_in_templates(self):
        bad = []

        for app in ("schedule", "diary"):
            root = settings.BASE_DIR / app / "templates"

            for path in root.rglob("*.html"):
                text = path.read_text(encoding="utf-8")

                for line_no, line in enumerate(text.splitlines(), 1):
                    if "{#" in line and "#}" not in line.split("{#", 1)[1]:
                        bad.append(f"{path.name}:{line_no}")

        self.assertEqual(
            bad, [],
            "Многострочный «{# #}» показывается на странице; "
            "используйте {% comment %}…{% endcomment %}",
        )


class BackStripTests(TestCase):
    def test_login_page_has_no_raw_comment_text(self):
        html = self.client.get(reverse("login")).content.decode()

        self.assertNotIn("{#", html)
        self.assertNotIn("#}", html)
        self.assertNotIn("вертикальная планка", html)
