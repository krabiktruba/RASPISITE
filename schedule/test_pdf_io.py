"""PDF для печати: печатные формы и широкие таблицы (раунд 84). Без Django.

Нужен reportlab (без него тесты пропускаются), для проверки текста — ещё
pdfplumber (без него проверяется только, что это PDF нужного размера).
"""

import io
import os
import unittest

from schedule import pdf_io

try:
    import pdfplumber
except ImportError:  # pragma: no cover
    pdfplumber = None


def pages_of(content):
    """Тексты страниц PDF (нужен pdfplumber)."""
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        return [page.extract_text() or "" for page in pdf.pages]


def page_sizes(content):
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        return [(round(p.width), round(p.height)) for p in pdf.pages]


FORM = [
    [("Экзаменационная ведомость", "title")],
    [("Предмет: Қазақ тілі, Әдебиет", "plain")],
    [],
    [("№", "head"), ("Студент", "head"), ("Оценка", "head")],
    [(1, "center"), ("Әбілқасымов Ғалым Қ.", "cell"), (85, "center")],
    [(2, "center"), ("Иванов <Иван> & Co", "cell"), ("Н", "center")],
    [("Подпись: ____", "bold")],
]
MERGES = ["A1:C1", "A2:C2", "A7:C7"]


class FontTests(unittest.TestCase):
    def test_fonts_are_in_the_package(self):
        for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVu-LICENSE.txt"):
            self.assertTrue(
                os.path.isfile(os.path.join(pdf_io.FONT_DIR, name)), name
            )

    def test_the_hint_names_the_package(self):
        self.assertIn("pip install reportlab", pdf_io.NEED_REPORTLAB)


class SpanTests(unittest.TestCase):
    def test_a_range_becomes_cell_numbers(self):
        if not pdf_io.available():
            self.skipTest("нет reportlab")

        self.assertEqual(pdf_io._span("A1:E1"), ((0, 0), (4, 0)))
        self.assertEqual(pdf_io._span("B3:C4"), ((1, 2), (2, 3)))

    def test_letters_past_z(self):
        if not pdf_io.available():
            self.skipTest("нет reportlab")

        self.assertEqual(pdf_io._column_index("AA"), 26)


@unittest.skipUnless(pdf_io.available(), "нет reportlab")
class FormTests(unittest.TestCase):
    def build(self, **kwargs):
        kwargs.setdefault("widths", [5, 36, 14])
        kwargs.setdefault("merges", MERGES)

        return pdf_io.build_form_pdf(FORM, title="Ведомость", **kwargs)

    def test_it_is_a_pdf(self):
        content = self.build()

        self.assertTrue(content.startswith(b"%PDF"))
        self.assertIn(b"%%EOF", content[-20:])

    def test_a4_portrait_and_landscape(self):
        if pdfplumber is None:
            self.skipTest("нет pdfplumber")

        self.assertEqual(page_sizes(self.build()), [(595, 842)])
        self.assertEqual(page_sizes(self.build(landscape=True)), [(842, 595)])

    def test_russian_and_kazakh_text(self):
        if pdfplumber is None:
            self.skipTest("нет pdfplumber")

        text = pages_of(self.build())[0]

        for part in ("Экзаменационная ведомость", "Қазақ тілі, Әдебиет",
                     "Әбілқасымов Ғалым Қ.", "85"):
            self.assertIn(part, text)

    def test_markup_in_a_value_is_shown_as_text(self):
        if pdfplumber is None:
            self.skipTest("нет pdfplumber")

        self.assertIn("Иванов <Иван> & Co", pages_of(self.build())[0])

    def test_a_number_without_a_fraction_has_no_point(self):
        if pdfplumber is None:
            self.skipTest("нет pdfplumber")

        rows = [[("Балл", "head")], [(85.0, "center")]]
        text = pages_of(pdf_io.build_form_pdf(rows, widths=[10]))[0]

        self.assertIn("85", text)
        self.assertNotIn("85.0", text)

    def test_empty_form_and_ragged_rows(self):
        self.assertTrue(pdf_io.build_form_pdf([[]], widths=[10]).startswith(b"%PDF"))
        self.assertTrue(
            pdf_io.build_form_pdf(
                [[("а", "head"), ("б", "head")], [("1", "cell")]], widths=[5]
            ).startswith(b"%PDF")
        )

    def test_a_long_table_repeats_the_header(self):
        if pdfplumber is None:
            self.skipTest("нет pdfplumber")

        rows = [[("№", "head"), ("Студент", "head")]] + [
            [(n, "center"), (f"Студент {n}", "cell")] for n in range(1, 120)
        ]
        pages = pages_of(pdf_io.build_form_pdf(rows, widths=[5, 30]))

        self.assertGreater(len(pages), 1)
        for text in pages:
            self.assertIn("Студент", text.splitlines()[0])

    def test_the_footer_has_the_page_number(self):
        if pdfplumber is None:
            self.skipTest("нет pdfplumber")

        self.assertIn("RASPISITE", pages_of(self.build())[0])

    def test_the_title_goes_to_the_metadata(self):
        with pdfplumber.open(io.BytesIO(self.build())) as pdf:
            self.assertEqual(pdf.metadata.get("Title"), "Ведомость")


@unittest.skipUnless(pdf_io.available(), "нет reportlab")
class GridTests(unittest.TestCase):
    HEADER = ["Студент", "Группа"] + [f"Пән {n}" for n in range(1, 31)]

    def body(self, count=5):
        return [
            [f"Студент {n}", "ПО-107"] + ["5"] * 30 for n in range(1, count + 1)
        ]

    def test_a_wide_table_is_cut_into_sheets(self):
        if pdfplumber is None:
            self.skipTest("нет pdfplumber")

        content = pdf_io.build_grid_pdf(
            self.HEADER, self.body(), title="Журнал", subtitle="14.12.2026"
        )
        pages = pages_of(content)

        self.assertGreater(len(pages), 1)
        self.assertEqual(page_sizes(content)[0], (842, 595))

        for number, text in enumerate(pages, 1):
            self.assertIn("Студент 1", text)
            self.assertIn("ПО-107", text)
            self.assertIn(f"Часть {number} из {len(pages)}", text)

        everything = " ".join(pages)

        for n in (1, 15, 30):
            self.assertIn(f"Пән {n}", everything)

    def test_a_narrow_table_is_one_sheet(self):
        if pdfplumber is None:
            self.skipTest("нет pdfplumber")

        content = pdf_io.build_grid_pdf(
            ["Студент", "Группа", "Общий"],
            [["Яблокова", "А-01", "4,5"]], title="Журнал",
        )

        self.assertEqual(len(pages_of(content)), 1)
        self.assertNotIn("Часть", pages_of(content)[0])
        self.assertIn("4,5", pages_of(content)[0])

    def test_chunks_cover_every_column_once(self):
        sizes = [100.0, 40.0] + [60.0] * 20
        pages = pdf_io._chunks(sizes, 2, 400.0)
        seen = [i for page in pages for i in page[2:]]

        self.assertEqual(seen, list(range(2, 22)))

        for page in pages:
            self.assertEqual(page[:2], [0, 1])
            self.assertLessEqual(sum(sizes[i] for i in page), 400.0 + 1e-6)

    def test_chunks_with_only_fixed_columns(self):
        self.assertEqual(pdf_io._chunks([10.0, 10.0], 2, 100.0), [[0, 1]])

    def test_an_oversize_column_still_gets_a_sheet(self):
        pages = pdf_io._chunks([50.0, 50.0, 900.0, 20.0], 2, 400.0)

        self.assertEqual([p[2:] for p in pages], [[2], [3]])

    def test_a_long_table_has_many_pages_with_the_header(self):
        if pdfplumber is None:
            self.skipTest("нет pdfplumber")

        content = pdf_io.build_grid_pdf(
            ["Студент", "Группа"], [[f"С {n}", "Г"] for n in range(300)],
            title="Журнал",
        )
        pages = pages_of(content)

        self.assertGreater(len(pages), 2)
        for text in pages:
            self.assertIn("Студент Группа", text)

    def test_empty_body(self):
        self.assertTrue(
            pdf_io.build_grid_pdf(["Студент", "Группа"], [], title="Журнал")
            .startswith(b"%PDF")
        )


class MissingLibraryTests(unittest.TestCase):
    def test_builders_explain_what_to_install(self):
        original = pdf_io.HAVE_REPORTLAB
        pdf_io.HAVE_REPORTLAB = False

        try:
            self.assertFalse(pdf_io.available())

            with self.assertRaises(RuntimeError) as caught:
                pdf_io.build_form_pdf([[]])

            self.assertIn("reportlab", str(caught.exception))

            with self.assertRaises(RuntimeError):
                pdf_io.build_grid_pdf(["a"], [], title="t")
        finally:
            pdf_io.HAVE_REPORTLAB = original


if __name__ == "__main__":
    unittest.main()
