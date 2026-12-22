"""Запись .xlsx без библиотек (раунд 62)."""

import io
import zipfile
from xml.etree import ElementTree as ET

from django.test import SimpleTestCase

from .xlsx_io import (
    CONTENT_TYPE,
    build_xlsx,
    column_letter,
    sheet_title,
)

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def letters_to_index(letters):
    index = 0

    for char in letters:
        index = index * 26 + ord(char) - 64

    return index - 1


def read_sheet(content):
    """Строки листа как списки (пустые ячейки — None)."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        root = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))

    rows = []

    for row in root.findall(".//m:sheetData/m:row", NS):
        values = {}

        for cell in row.findall("m:c", NS):
            letters = "".join(c for c in cell.get("r") if c.isalpha())
            index = letters_to_index(letters)

            if cell.get("t") == "inlineStr":
                values[index] = "".join(
                    node.text or "" for node in cell.iter(f"{{{NS['m']}}}t")
                )
            elif cell.find("m:v", NS) is not None:
                raw = cell.find("m:v", NS).text
                values[index] = float(raw) if "." in raw else int(raw)

        width = max(values) + 1 if values else 0
        rows.append([values.get(i) for i in range(width)])

    return rows


class ColumnLetterTests(SimpleTestCase):
    def test_letters(self):
        for index, expected in (
            (0, "A"), (25, "Z"), (26, "AA"), (51, "AZ"), (52, "BA"),
            (701, "ZZ"), (702, "AAA"),
        ):
            with self.subTest(index=index):
                self.assertEqual(column_letter(index), expected)
                self.assertEqual(letters_to_index(expected), index)


class SheetTitleTests(SimpleTestCase):
    def test_forbidden_characters_and_length(self):
        self.assertEqual(sheet_title("Журнал: 2026/27"), "Журнал  2026 27")
        self.assertEqual(len(sheet_title("я" * 50)), 31)
        self.assertEqual(sheet_title("   "), "Лист")
        self.assertEqual(sheet_title("'x'"), "x")


class BuildTests(SimpleTestCase):
    def test_file_is_a_valid_zip_with_all_parts(self):
        content = build_xlsx([["a"], [1]])

        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            self.assertIsNone(archive.testzip())
            self.assertEqual(
                sorted(archive.namelist()),
                ["[Content_Types].xml", "_rels/.rels", "xl/_rels/workbook.xml.rels",
                 "xl/styles.xml", "xl/workbook.xml",
                 "xl/worksheets/sheet1.xml"],
            )

            for name in archive.namelist():
                ET.fromstring(archive.read(name))  # каждая часть — корректный XML

    def test_content_type_constant(self):
        self.assertTrue(CONTENT_TYPE.endswith("spreadsheetml.sheet"))

    def test_values_round_trip(self):
        rows = [
            ["Студент", "Оценок", "Средний"],
            ["Борисов Борис", 3, 71.5],
            ["Ветрова Вера", 0, None],
        ]

        self.assertEqual(
            read_sheet(build_xlsx(rows)),
            [["Студент", "Оценок", "Средний"],
             ["Борисов Борис", 3, 71.5],
             ["Ветрова Вера", 0]],
        )

    def test_formula_like_text_stays_text(self):
        content = build_xlsx([["h"], ["=1+1"], ["@SUM(A1)"], ["-5+3"]])

        self.assertEqual(
            [row[0] for row in read_sheet(content)],
            ["h", "=1+1", "@SUM(A1)", "-5+3"],
        )

        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            self.assertNotIn(b"<f>", archive.read("xl/worksheets/sheet1.xml"))

    def test_xml_special_and_control_characters(self):
        content = build_xlsx([["h"], ['<a href="x">&\'</a>'], ["a\x00b\x1fc"]])

        self.assertEqual(
            [row[0] for row in read_sheet(content)][1:],
            ['<a href="x">&\'</a>', "abc"],
        )

    def test_spaces_are_kept(self):
        content = build_xlsx([["h"], ["  двойной  пробел "]])

        self.assertEqual(read_sheet(content)[1][0], "  двойной  пробел ")

    def test_freeze_and_filter(self):
        with zipfile.ZipFile(io.BytesIO(
            build_xlsx([["a", "b", "c"], [1, 2, 3]], freeze_rows=1, freeze_cols=2)
        )) as archive:
            sheet = archive.read("xl/worksheets/sheet1.xml").decode()

        self.assertIn('xSplit="2"', sheet)
        self.assertIn('ySplit="1"', sheet)
        self.assertIn('topLeftCell="C2"', sheet)
        self.assertIn('state="frozen"', sheet)
        self.assertIn('<autoFilter ref="A1:C2"/>', sheet)

    def test_no_freeze_no_filter(self):
        with zipfile.ZipFile(io.BytesIO(
            build_xlsx([["a"], [1]], freeze_rows=0)
        )) as archive:
            sheet = archive.read("xl/worksheets/sheet1.xml").decode()

        self.assertNotIn("pane", sheet)
        self.assertNotIn("autoFilter", sheet)

    def test_header_style_only_on_frozen_rows(self):
        with zipfile.ZipFile(io.BytesIO(build_xlsx([["a"], ["b"]]))) as archive:
            sheet = archive.read("xl/worksheets/sheet1.xml").decode()

        self.assertIn('<c r="A1" s="1"', sheet)
        self.assertIn('<c r="A2" t="inlineStr"', sheet)

    def test_widths(self):
        with zipfile.ZipFile(io.BytesIO(
            build_xlsx([["a", "b"]], widths=[30, 12])
        )) as archive:
            sheet = archive.read("xl/worksheets/sheet1.xml").decode()

        self.assertIn('<col min="1" max="1" width="30" customWidth="1"/>', sheet)
        self.assertIn('<col min="2" max="2" width="12" customWidth="1"/>', sheet)

    def test_empty_table_is_still_a_file(self):
        self.assertEqual(read_sheet(build_xlsx([])), [])

    def test_sheet_name_is_escaped(self):
        with zipfile.ZipFile(io.BytesIO(
            build_xlsx([["a"]], title="A & B <1>")
        )) as archive:
            workbook = archive.read("xl/workbook.xml").decode()

        self.assertIn('name="A &amp; B &lt;1&gt;"', workbook)

    def test_booleans_are_booleans(self):
        with zipfile.ZipFile(io.BytesIO(build_xlsx([["h"], [True]]))) as archive:
            self.assertIn(
                't="b"><v>1</v>', archive.read("xl/worksheets/sheet1.xml").decode()
            )
