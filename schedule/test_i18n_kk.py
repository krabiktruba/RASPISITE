"""Каталог казахского перевода и прослойка перевода страниц (Django не нужен)."""

import json
import os
import unittest

from schedule import i18n_extract, i18n_kk
from schedule.i18n_kk import Catalog, check_pair, parse_tsv, translate_html

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def catalog_of(text):
    catalog = Catalog()
    catalog.load(text, "test.tsv")

    return catalog


class ParseTests(unittest.TestCase):
    def test_skips_comments_blank_and_untranslated(self):
        text = "# заметка\n\nДа\tИә\nНет\t\nБез перевода\n"

        self.assertEqual(parse_tsv(text), [(3, "Да", "Иә")])

    def test_extra_columns_are_notes(self):
        self.assertEqual(parse_tsv("Да\tИә\tзаметка\n"), [(1, "Да", "Иә")])

    def test_check_pair(self):
        self.assertEqual(check_pair("{} из {}", "{} / {}"), "")
        self.assertEqual(check_pair("{} вместо {}", "{2} орнына {1}"), "")
        self.assertNotEqual(check_pair("{} из {}", "{}"), "")
        self.assertNotEqual(check_pair("{} и {}", "{1} {}"), "")
        self.assertNotEqual(check_pair("{} и {}", "{1} {3}"), "")
        self.assertNotEqual(check_pair("Да", "<b>Иә</b>"), "")

    def test_bad_pair_goes_to_problems(self):
        catalog = catalog_of("{} из {}\t{}\nДа\tИә\n")

        self.assertEqual(len(catalog.problems), 1)
        self.assertEqual(catalog.node("Да"), "Иә")


class MatchTests(unittest.TestCase):
    def setUp(self):
        self.catalog = catalog_of(
            "Сохранить\tСақтау\n"
            "Найдено: {}\tТабылды: {}\n"
            "{} вместо {}\t{2} орнына {1}\n"
            "{} пар\t{} жұп\n"
            "Вы только смотрите: оценки ставит преподаватель занятия.\t"
            "Сіз тек қарап отырсыз.\n"
        )

    def test_exact(self):
        self.assertEqual(self.catalog.node("Сохранить"), "Сақтау")
        self.assertIsNone(self.catalog.node("Неизвестно"))

    def test_placeholder(self):
        self.assertEqual(self.catalog.node("Найдено: 12"), "Табылды: 12")
        self.assertEqual(self.catalog.node("5 пар"), "5 жұп")

    def test_reordered_placeholders(self):
        self.assertEqual(
            self.catalog.node("Иванов вместо Петрова"), "Петрова орнына Иванов"
        )

    def test_leading_punctuation_is_kept(self):
        self.assertEqual(self.catalog.node(": Сохранить"), ": Сақтау")

    def test_long_phrase_inside_text(self):
        result = self.catalog.node(
            "Внимание! Вы только смотрите: оценки ставит преподаватель занятия."
        )

        self.assertEqual(result, "Внимание! Сіз тек қарап отырсыз.")

    def test_catalog_does_not_translate_inside_words(self):
        self.assertIsNone(self.catalog.node("Сохранить как"))


class HtmlTests(unittest.TestCase):
    def setUp(self):
        self.catalog = catalog_of(
            "Сохранить\tСақтау\nПоиск\tІздеу\nНазад\tАртқа\n"
            "Найдено: {}\tТабылды: {}\n"
        )

    def test_text_and_whitespace(self):
        page = "<p>\n   Сохранить\n</p>"

        self.assertEqual(translate_html(self.catalog, page), "<p>\n   Сақтау\n</p>")

    def test_opaque_blocks_untouched(self):
        page = (
            "<script>var a = 'Сохранить';</script>"
            "<style>.x::after{content:'Сохранить'}</style>"
            "<textarea>Сохранить</textarea><pre>Сохранить</pre>"
            "<code>Сохранить</code><!-- Сохранить -->"
        )

        self.assertEqual(translate_html(self.catalog, page), page)

    def test_attributes(self):
        page = (
            '<input placeholder="Поиск" title="Назад" class="Поиск">'
            '<a aria-label="Назад" href="/Поиск">x</a>'
        )
        result = translate_html(self.catalog, page)

        self.assertIn('placeholder="Іздеу"', result)
        self.assertIn('title="Артқа"', result)
        self.assertIn('aria-label="Артқа"', result)
        self.assertIn('class="Поиск"', result)
        self.assertIn('href="/Поиск"', result)

    def test_button_value_only_for_buttons(self):
        page = (
            '<input type="submit" value="Сохранить">'
            '<input type="text" value="Сохранить">'
        )
        result = translate_html(self.catalog, page)

        self.assertIn('type="submit" value="Сақтау"', result)
        self.assertIn('type="text" value="Сохранить"', result)

    def test_entities_roundtrip(self):
        catalog = catalog_of("Найдено: {}\tТабылды: {}\n")

        self.assertEqual(
            translate_html(catalog, "<p>Найдено: 5 &amp; 6</p>"),
            "<p>Табылды: 5 &amp; 6</p>",
        )

    def test_lang_attribute(self):
        page = '<html lang="ru"><body></body></html>'

        self.assertIn('lang="kk"', translate_html(self.catalog, page))

    def test_unknown_text_stays_russian(self):
        page = "<p>Совсем другое</p>"

        self.assertEqual(translate_html(self.catalog, page), page)

    def test_latin_and_numbers_not_touched(self):
        page = "<p>Journal 2026</p>"

        self.assertEqual(translate_html(self.catalog, page), page)


class JsonTests(unittest.TestCase):
    def setUp(self):
        self.catalog = catalog_of("Сохранено\tСақталды\nОшибка: {}\tҚате: {}\n")

    def test_values_translated_keys_kept(self):
        source = json.dumps({"Сохранено": "Сохранено", "n": 3, "x": ["Ошибка: 1"]})
        result = json.loads(i18n_kk.translate_json_text(self.catalog, source))

        self.assertEqual(result["Сохранено"], "Сақталды")
        self.assertEqual(result["n"], 3)
        self.assertEqual(result["x"], ["Қате: 1"])

    def test_broken_json_returned_as_is(self):
        self.assertEqual(i18n_kk.translate_json_text(self.catalog, "{не json"), "{не json")


class ScriptPhrasesTests(unittest.TestCase):
    def test_only_js_files_go_to_page(self):
        catalog = Catalog()
        catalog.load("Да\tИә\n", "kk_main.tsv")
        catalog.load("Нет\tЖоқ\n", "kk_js.tsv")

        self.assertEqual(catalog.js, {"Нет": "Жоқ"})
        self.assertIn('"Нет": "Жоқ"', i18n_kk.js_script(catalog))
        self.assertNotIn("Да", i18n_kk.js_script(catalog))

    def test_script_cannot_break_out_of_tag(self):
        catalog = Catalog()
        catalog.load("Да\tИә &amp; жоқ\n", "kk_js.tsv")

        self.assertNotIn("</", i18n_kk.js_script(catalog)[8:-9])
        self.assertNotIn("&amp;", i18n_kk.js_script(catalog))

    def test_empty_when_no_phrases(self):
        self.assertEqual(i18n_kk.js_script(Catalog()), "")


class RealCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = i18n_kk.load_catalog()

    def test_no_problems(self):
        self.assertEqual(self.catalog.problems, [])

    def test_catalog_is_big(self):
        self.assertGreater(self.catalog.size, 1500)

    def test_no_conflicting_duplicates(self):
        seen = {}
        folder = i18n_kk.CATALOG_DIR

        for name in sorted(os.listdir(folder)):
            if not name.endswith(".tsv") or name.startswith("kk_js"):
                continue

            with open(os.path.join(folder, name), encoding="utf-8") as handle:
                for number, ru, kk in parse_tsv(handle.read()):
                    key = i18n_kk.clean_key(ru)
                    value = i18n_kk.normalize(kk)

                    if key in seen and seen[key][0] != value:
                        self.fail(f"{name}:{number} «{key[:40]}» уже переведено иначе")

                    seen[key] = (value, name)

    def test_script_phrases_have_same_translation_as_main(self):
        for ru, kk in self.catalog.js.items():
            with self.subTest(ru=ru[:40]):
                if "{}" not in ru:
                    self.assertEqual(self.catalog.exact.get(ru), kk)

    def test_grade_codes_are_kept(self):
        for code in ("Н", "Б", "З", "НЗ"):
            with self.subTest(code=code):
                self.assertIn(self.catalog.node(code) or code, (code,))

    def test_language_switch_labels_are_kept(self):
        for label in ("РУС", "ҚАЗ", "Русский", "Қазақша"):
            with self.subTest(label=label):
                self.assertEqual(self.catalog.node(label) or label, label)

    def test_dates(self):
        page = (
            "<p>Понедельник, 14 декабря 2026</p><p>14 дек</p>"
            "<p>Декабрь 2026</p><span>Вт, 15 дек</span>"
        )
        result = translate_html(self.catalog, page)

        self.assertIn("14 желтоқсан 2026, Дүйсенбі", result)
        self.assertIn("14 жел", result)
        self.assertIn("Желтоқсан 2026", result)
        self.assertIn("15 жел, Сс", result)

    def test_weekdays_and_months_in_both_forms(self):
        self.assertEqual(self.catalog.node("Понедельник"), "Дүйсенбі")
        self.assertEqual(self.catalog.node("Воскресенье"), "Жексенбі")
        self.assertEqual(self.catalog.node("Январь"), "Қаңтар")

    def test_typical_page_fragment(self):
        page = (
            '<nav><a href="/">Выйти</a><button>Сохранить</button></nav>'
            "<h1>РАСПИСАНИЕ</h1><p>Найдено: 7.</p>"
        )
        result = translate_html(self.catalog, page)

        self.assertIn("Шығу", result)
        self.assertIn("Сақтау", result)
        self.assertNotIn("Выйти", result)


class ExtractTests(unittest.TestCase):
    def test_template_keys(self):
        keys = i18n_extract.template_keys(
            "<p>Всего: {{ n }} записей</p><a title=\"Закрыть\">x</a>"
            "<script>var s = 'Скрипт';</script>"
        )

        self.assertIn("Всего: {} записей", keys)
        self.assertIn("Закрыть", keys)
        self.assertFalse([key for key in keys if "Скрипт" in key])

    def test_js_keys(self):
        keys = i18n_extract.js_keys(
            'node.textContent = T("Найдено: {} из {}", a, b); var x = `Итого ${n}`;'
        )

        self.assertIn("Найдено: {} из {}", keys)
        self.assertIn("Итого {}", keys)

    def test_python_keys_skip_logging_and_docstrings(self):
        keys = i18n_extract.python_keys(
            '"""Докстринг."""\n\ndef f():\n    return "Сообщение"\n'
        )

        self.assertIn("Сообщение", keys)
        self.assertNotIn("Докстринг.", keys)


class CoverageTests(unittest.TestCase):
    """Новые надписи в шаблонах и скриптах не должны оставаться без перевода."""

    # Буквенные коды и слова для распознавания ввода: остаются русскими
    ALLOWED = {
        "с", "на", "Ж", "К", "Ч", "е", "Ъ", "ъ",
    }

    def test_templates_and_scripts_are_translated(self):
        found = i18n_extract.collect(ROOT, include_python=False)
        catalog = i18n_kk.load_catalog()
        missing = []

        for key, places in sorted(found.items()):
            if key in self.ALLOWED or catalog.node(key) is not None:
                continue

            missing.append(f"{key[:60]} ({', '.join(sorted(places))[:60]})")

        self.assertEqual(
            missing, [],
            "нет перевода: добавьте строки в schedule/i18n/*.tsv "
            "(python manage.py kk_missing покажет список)",
        )


if __name__ == "__main__":
    unittest.main()
