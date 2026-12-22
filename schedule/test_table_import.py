"""Чтение файлов и подбор столбцов умной загрузки (Django не нужен)."""

import io
import unittest
import zipfile

from schedule import import_map as imap
from schedule import name_match, table_read, xlsx_read
from schedule.table_read import Table, UploadProblem
from schedule.xlsx_io import build_xlsx

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def make_xlsx(sheet_xml, shared=(), styles=None, extra_sheets=(), date1904=False,
              hidden=()):
    """Маленькая книга Excel «как из Excel»: общие строки, стили, листы."""
    buffer = io.BytesIO()
    sheets = [("Лист1", sheet_xml)] + list(extra_sheets)
    book = "".join(
        f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"'
        f'{" state=\"hidden\"" if name in hidden else ""}/>'
        for i, (name, _xml) in enumerate(sheets, start=1)
    )
    rels = "".join(
        f'<Relationship Id="rId{i}" Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(sheets) + 1)
    )
    strings = "".join(f"<si><t>{text}</t></si>" for text in shared)

    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{MAIN}" xmlns:r="{REL}">'
            f'<workbookPr date1904="{1 if date1904 else 0}"/>'
            f"<sheets>{book}</sheets></workbook>",
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            f"<Relationships>{rels}</Relationships>",
        )
        archive.writestr(
            "xl/sharedStrings.xml", f'<sst xmlns="{MAIN}">{strings}</sst>'
        )

        if styles:
            archive.writestr("xl/styles.xml", styles)

        for i, (_name, xml) in enumerate(sheets, start=1):
            archive.writestr(f"xl/worksheets/sheet{i}.xml", xml)

    return buffer.getvalue()


def sheet(rows, merges=""):
    body = "".join(f'<row r="{n}">{cells}</row>' for n, cells in enumerate(rows, 1))

    return (
        f'<worksheet xmlns="{MAIN}"><sheetData>{body}</sheetData>{merges}</worksheet>'
    )


STYLES = (
    f'<styleSheet xmlns="{MAIN}">'
    '<numFmts count="1"><numFmt numFmtId="164" formatCode="hh:mm"/></numFmts>'
    '<cellXfs count="4">'
    '<xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/><xf numFmtId="1"/>'
    "</cellXfs></styleSheet>"
)


class XlsxReadTests(unittest.TestCase):
    def test_reads_what_our_own_writer_wrote(self):
        data = build_xlsx([["Группа", "Предмет"], ["ПО-107", "=1+1"]], title="Лист")

        self.assertEqual(
            xlsx_read.read_xlsx(data),
            [("Лист", [["Группа", "Предмет"], ["ПО-107", "=1+1"]])],
        )

    def test_shared_strings_numbers_dates_and_time(self):
        xml = sheet([
            '<c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>',
            '<c r="A2"><v>3</v></c><c r="B2" s="1"><v>46000</v></c>'
            '<c r="C2" s="2"><v>0.354166666666667</v></c>'
            '<c r="D2"><v>2.5</v></c><c r="E2"><v>1.0E-3</v></c>',
        ])
        data = make_xlsx(xml, shared=["Номер", "Дата"], styles=STYLES)
        [(name, rows)] = xlsx_read.read_xlsx(data)

        self.assertEqual(rows[0][:2], ["Номер", "Дата"])
        self.assertEqual(rows[1][0], "3")
        self.assertEqual(rows[1][1], "09.12.2025")
        self.assertEqual(rows[1][2], "08:30")
        self.assertEqual(rows[1][3:], ["2.5", "0.001"])

    def test_inline_and_formula_string_values(self):
        xml = sheet([
            '<c r="A1" t="inlineStr"><is><t>Привет</t></is></c>'
            '<c r="B1" t="str"><f>A1</f><v>из формулы</v></c>'
        ])
        [(_name, rows)] = xlsx_read.read_xlsx(make_xlsx(xml))

        self.assertEqual(rows, [["Привет", "из формулы"]])

    def test_merged_cells_repeat_the_top_left_value(self):
        xml = sheet(
            [
                '<c r="A1" t="inlineStr"><is><t>ПО-107</t></is></c>'
                '<c r="B1" t="inlineStr"><is><t>Математика</t></is></c>',
                '<c r="B2" t="inlineStr"><is><t>Физика</t></is></c>',
            ],
            merges='<mergeCells><mergeCell ref="A1:A2"/></mergeCells>',
        )
        [(_name, rows)] = xlsx_read.read_xlsx(make_xlsx(xml))

        self.assertEqual(rows, [["ПО-107", "Математика"], ["ПО-107", "Физика"]])

    def test_hidden_sheets_are_skipped_and_empty_ones_dropped(self):
        one = sheet(['<c r="A1" t="inlineStr"><is><t>да</t></is></c>'])
        two = sheet(['<c r="A1" t="inlineStr"><is><t>скрыт</t></is></c>'])
        empty = sheet([])
        data = make_xlsx(
            one, extra_sheets=[("Скрытый", two), ("Пустой", empty)],
            hidden=("Скрытый",),
        )

        self.assertEqual(
            [name for name, _rows in xlsx_read.read_xlsx(data)], ["Лист1"]
        )

    def test_date_system_1904(self):
        xml = sheet(['<c r="A1" s="1"><v>0</v></c>'])
        [(_name, rows)] = xlsx_read.read_xlsx(
            make_xlsx(xml, styles=STYLES, date1904=True)
        )

        self.assertEqual(rows, [["00:00"]])

    def test_old_format_and_garbage_are_explained(self):
        with self.assertRaisesRegex(xlsx_read.XlsxError, r"\.xls"):
            xlsx_read.read_xlsx(b"\xd0\xcf\x11\xe0" + b"0" * 20)

        with self.assertRaisesRegex(xlsx_read.XlsxError, "не файл Excel"):
            xlsx_read.read_xlsx(b"just text")

    def test_doctype_is_refused(self):
        xml = (
            '<!DOCTYPE x [<!ENTITY a "bbb">]>'
            f'<worksheet xmlns="{MAIN}"><sheetData/></worksheet>'
        )

        with self.assertRaisesRegex(xlsx_read.XlsxError, "недопустимую"):
            xlsx_read.read_xlsx(make_xlsx(xml))

    def test_part_that_unpacks_too_large_is_refused(self):
        old = xlsx_read.MAX_PART_BYTES
        xlsx_read.MAX_PART_BYTES = 200

        try:
            with self.assertRaises(xlsx_read.XlsxError):
                xlsx_read.read_xlsx(make_xlsx(sheet(
                    ['<c r="A1" t="inlineStr"><is><t>' + "x" * 500 + "</t></is></c>"]
                )))
        finally:
            xlsx_read.MAX_PART_BYTES = old


class TableReadTests(unittest.TestCase):
    def test_utf8_with_bom_semicolon(self):
        raw = "﻿Группа;Предмет\r\nПО-107;Математика\r\n".encode()
        [table], problems = table_read.read_files([("a.csv", raw)])

        self.assertEqual(problems, [])
        self.assertEqual(table.rows, [["Группа", "Предмет"], ["ПО-107", "Математика"]])

    def test_windows_1251_and_comma(self):
        raw = "Группа,Предмет\nПО-107,Физика\n".encode("cp1251")
        [table], _ = table_read.read_files([("b.csv", raw)])

        self.assertEqual(table.rows[1], ["ПО-107", "Физика"])

    def test_utf16_tab(self):
        raw = "Группа\tПредмет\nПО-107\tХимия\n".encode("utf-16")
        [table], _ = table_read.read_files([("c.txt", raw)])

        self.assertEqual(table.rows[1], ["ПО-107", "Химия"])

    def test_empty_rows_and_columns_are_dropped_but_lines_are_kept(self):
        raw = "\n;Группа;;Предмет\n;;;\n;ПО-107;;Математика\n".encode()
        [table], _ = table_read.read_files([("d.csv", raw)])

        self.assertEqual(table.rows, [["Группа", "Предмет"], ["ПО-107", "Математика"]])
        self.assertEqual(table.lines, [2, 4])

    def test_cells_are_cleaned_and_formula_apostrophe_is_removed(self):
        self.assertEqual(table_read.clean_cell("  а\xa0 б  "), "а б")
        self.assertEqual(table_read.clean_cell("'=1+1"), "=1+1")
        self.assertEqual(table_read.clean_cell("'text"), "'text")
        self.assertEqual(table_read.clean_cell(None), "")

    def test_xlsx_sheets_become_named_tables(self):
        one = sheet(['<c r="A1" t="inlineStr"><is><t>ФИО</t></is></c>'])
        two = sheet(['<c r="A1" t="inlineStr"><is><t>Группа</t></is></c>'])
        data = make_xlsx(one, extra_sheets=[("Группы", two)])
        tables, _ = table_read.read_files([("book.xlsx", data)])

        self.assertEqual([t.name for t in tables], ["book / Лист1", "book / Группы"])

    def test_zip_with_several_files_and_a_bad_one(self):
        buffer = io.BytesIO()

        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("one.csv", "ФИО\nИванов И. И.\n")
            archive.writestr("two.csv", "Группа;Курс\nПО-107;1\n")
            archive.writestr("scan.pdf", "%PDF")
            archive.writestr("__MACOSX/x.csv", "junk")

        tables, problems = table_read.read_files([("all.zip", buffer.getvalue())])

        self.assertEqual(len(tables), 2)
        self.assertEqual(tables[0].source, "all.zip / one.csv")
        self.assertEqual(len(problems), 1)
        self.assertIn("scan.pdf", problems[0])

    def test_zip_with_too_many_files_is_refused(self):
        buffer = io.BytesIO()

        with zipfile.ZipFile(buffer, "w") as archive:
            for number in range(table_read.MAX_ZIP_ENTRIES + 1):
                archive.writestr(f"{number}.csv", "a;b\n1;2\n")

        tables, problems = table_read.read_files([("many.zip", buffer.getvalue())])

        self.assertEqual(tables, [])
        self.assertIn("больше", problems[0])

    def test_unsupported_files_say_why(self):
        for name, word in (
            ("a.docx", "docx"), ("b.pdf", "PDF"), ("c.jpg", "фотографий"),
            ("d.xls", ".xls"), ("e.exe", "не читается"),
        ):
            with self.subTest(name=name):
                tables, problems = table_read.read_files([(name, b"data")])

                self.assertEqual(tables, [])
                self.assertIn(word, problems[0])

    def test_empty_file_and_json_roundtrip(self):
        tables, problems = table_read.read_files([("e.csv", b"")])

        self.assertEqual(tables, [])
        self.assertIn("пустой", problems[0])

        table = Table("s", "n", [["a"], ["b"]], [3, 5])
        back = table_read.tables_from_json(table_read.tables_to_json([table]))

        self.assertEqual(back, [table])

    def test_column_labels(self):
        self.assertEqual(
            [table_read.column_label(i) for i in (0, 25, 26, 27)],
            ["A", "Z", "AA", "AB"],
        )

    def test_bad_encoding_is_explained(self):
        with self.assertRaises(UploadProblem):
            table_read.decode_text(b"\x98\x98\xff\xfe\x00")


def table(rows):
    return Table("f", "t", rows, list(range(1, len(rows) + 1)))


class NameMatchTests(unittest.TestCase):
    def test_person_keys_agree(self):
        keys = {
            name_match.person_key(name) for name in (
                "Иванов Иван Иванович", "иванов и. и.", "Иванов И.И.",
            )
        }

        self.assertEqual(keys, {("иванов", "ии")})
        # Ключ у Игоря и Ивана одинаков: различает их загрузка, которая
        # сопоставляет по ключу только сокращённое имя (см. smart_import)
        self.assertEqual(
            name_match.person_key("Иванов Игорь Иванович"),
            name_match.person_key("Иванов Иван Иванович"),
        )

    def test_yo_and_case(self):
        self.assertEqual(
            name_match.exact_key("ЁЛКИН Ёж"), name_match.exact_key("елкин еж")
        )

    def test_group_keys_and_format(self):
        self.assertEqual(
            name_match.group_key("ПО-107"), name_match.group_key("по 107")
        )
        self.assertEqual(name_match.format_group_name("по 107"), "ПО-107")
        self.assertEqual(name_match.format_group_name("ПО–107"), "ПО-107")
        self.assertEqual(name_match.format_group_name("Группа А"), "Группа А")


class HeaderTests(unittest.TestCase):
    def test_norm(self):
        self.assertEqual(imap.norm("  № пары. "), "номер пары")
        self.assertEqual(imap.norm("Ёж"), "еж")

    def test_header_is_found_under_a_title(self):
        rows = [
            ["Расписание на 2026 год"], [""],
            ["Группа", "Дисциплина", "Преподаватель"],
            ["ПО-107", "Физика", "Петров П. П."],
        ]

        self.assertEqual(imap.find_header_row(rows), 2)

    def test_no_header_in_plain_data(self):
        rows = [["ПО-107", "Физика"], ["ПО-108", "Химия"]]

        self.assertIsNone(imap.find_header_row(rows))
        self.assertEqual(imap.auto_plan(table(rows))["kind"], None)

    def test_single_column_teachers(self):
        plan = imap.auto_plan(table([["ФИО"], ["Иванов И. И."]]))

        self.assertEqual(plan["kind"], "teachers")
        self.assertEqual(plan["map"], {"ФИО": 0})


class KindTests(unittest.TestCase):
    def kind(self, headers):
        return imap.guess_kind(headers)[0]

    def test_all_five_kinds_by_their_own_headers(self):
        for kind, spec in imap.SPECS.items():
            with self.subTest(kind=kind):
                self.assertEqual(self.kind(spec["headers"]), kind)

    def test_synonyms(self):
        self.assertEqual(
            self.kind(["Группа", "День", "№ пары", "Дисциплина", "ФИО преподавателя", "Ауд."]),
            "schedule",
        )
        self.assertEqual(self.kind(["Дисциплина", "Преподаватель"]), "pairs")
        self.assertEqual(self.kind(["Группа", "Курс", "Классный руководитель"]), "groups")
        self.assertEqual(self.kind(["№ пары", "Начало", "Окончание"]), "bells")
        self.assertEqual(self.kind(["Преподаватель", "Кафедра"]), "teachers")

    def test_schedule_without_a_number_is_pairs(self):
        self.assertEqual(
            self.kind(["Группа", "День недели", "Предмет", "Преподаватель"]), "pairs"
        )

    def test_unknown_table_has_no_kind(self):
        self.assertIsNone(self.kind(["Цвет", "Размер"]))

    def test_one_column_is_not_used_twice(self):
        mapping = imap.match_columns("groups", ["Группа", "Курс"])

        self.assertEqual(mapping, {"Название": 0, "Курс": 1})

    def test_exact_header_beats_a_contained_one(self):
        mapping = imap.match_columns("schedule", [
            "Группа", "День недели", "Номер", "Номер пары", "Предмет",
            "Преподаватель",
        ])

        self.assertEqual(mapping["Номер пары"], 3)

    def test_missing_required(self):
        mapping = imap.match_columns("schedule", ["Группа", "Предмет"])

        self.assertEqual(
            imap.missing_required("schedule", mapping),
            ["День недели", "Номер пары", "Преподаватель"],
        )

    def test_time_in_one_cell_replaces_start_and_end(self):
        mapping = imap.match_columns("bells", ["№ пары", "Время"])

        self.assertEqual(imap.missing_required("bells", mapping), [])

    def test_plan_for_kind_remaps(self):
        t = table([["Группа", "Предмет", "Преподаватель"], ["a", "b", "c"]])
        plan = imap.plan_for_kind(t, "pairs")

        self.assertEqual(plan["kind"], "pairs")
        self.assertEqual(plan["map"], {"Группа": 0, "Предмет": 1, "Преподаватель": 2})
        self.assertFalse(plan["auto"])


class ValueTests(unittest.TestCase):
    def test_numbers(self):
        for raw, expected in (
            ("1", "1"), ("2.0", "2"), ("3,0", "3"), ("1 пара", "1"),
            ("№3", "3"), ("II", "2"), ("2 курс", "2"), ("", ""),
            ("1-2", "1-2"), ("abc", "abc"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(imap.norm_int(raw), expected)

    def test_weekdays(self):
        for raw, expected in (
            ("пн", "1"), ("Понедельник", "1"), ("ПН.", "1"), ("вт", "2"),
            ("Среда", "3"), ("чт", "4"), ("пятница", "5"), ("Сб", "6"),
            ("2", "2"), ("Mon", "1"), ("воскресенье", "воскресенье"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(imap.norm_weekday(raw), expected)

    def test_weeks(self):
        self.assertEqual(imap.norm_week("числитель"), "верхняя")
        self.assertEqual(imap.norm_week("Знаменатель"), "нижняя")
        self.assertEqual(imap.norm_week(""), "")
        self.assertEqual(imap.norm_week("еженедельно"), "каждая")
        self.assertEqual(imap.norm_week("чётная"), "чётная")

    def test_times(self):
        for raw, expected in (
            ("8.30", "08:30"), ("8:30", "08:30"), ("08:30:00", "08:30"),
            ("0,354166666666667", "08:30"), ("25:00", "25:00"), ("abc", "abc"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(imap.norm_time(raw), expected)

    def test_time_range(self):
        self.assertEqual(imap.split_time_range("8.30-10.00"), ("08:30", "10:00"))
        self.assertEqual(imap.split_time_range("10:10 – 11:40"), ("10:10", "11:40"))
        self.assertEqual(imap.split_time_range("8:30 до 10:00"), ("08:30", "10:00"))
        self.assertIsNone(imap.split_time_range("8:30"))

    def test_bell_kind(self):
        self.assertEqual(imap.norm_bell_kind("урок"), "Пара")
        self.assertEqual(imap.norm_bell_kind("Перерыв"), "Перемена")


class ConvertTests(unittest.TestCase):
    def convert(self, rows):
        t = table(rows)
        plan = imap.auto_plan(t)

        return plan, imap.convert(t, plan)

    def test_schedule_is_normalised(self):
        plan, (rows, notes) = self.convert([
            ["Группа", "Дисциплина", "Ауд.", "День", "№ пары", "Преподаватель", "Неделя"],
            ["ПО-107", "Математика", "12", "пн", "1 пара", "Иванов И. И.", "числитель"],
        ])

        self.assertEqual(plan["kind"], "schedule")
        self.assertEqual(rows, [(2, {
            "Группа": "ПО-107", "День недели": "1", "Номер пары": "1",
            "Предмет": "Математика", "Преподаватель": "Иванов И. И.",
            "Неделя": "верхняя", "Кабинет": "12",
        })])
        self.assertEqual(notes, [])

    def test_missing_optional_columns_mean_do_not_touch(self):
        _plan, (rows, _notes) = self.convert([
            ["Группа", "День", "Пара", "Предмет", "Преподаватель"],
            ["ПО-107", "вт", "2", "Физика", "Петров П. П."],
        ])

        self.assertIsNone(rows[0][1]["Неделя"])
        self.assertIsNone(rows[0][1]["Кабинет"])

    def test_blank_group_and_day_are_filled_down(self):
        _plan, (rows, notes) = self.convert([
            ["Группа", "День", "Пара", "Предмет", "Преподаватель"],
            ["ПО-107", "пн", "1", "Физика", "Петров П. П."],
            ["", "", "2", "Химия", "Петров П. П."],
            ["", "вт", "1", "Химия", "Петров П. П."],
        ])

        self.assertEqual(
            [(r["Группа"], r["День недели"]) for _l, r in rows],
            [("ПО-107", "1"), ("ПО-107", "1"), ("ПО-107", "2")],
        )
        self.assertTrue(any("заполнено" in note for note in notes))

    def test_exact_duplicates_are_dropped_with_a_note(self):
        _plan, (rows, notes) = self.convert([
            ["Группа", "Предмет", "Преподаватель"],
            ["ПО-107", "Физика", "Петров П. П."],
            ["ПО-107", "Физика", "Петров П. П."],
        ])

        self.assertEqual(len(rows), 1)
        self.assertIn("Одинаковых строк пропущено: 1.", notes)

    def test_bells_defaults_and_time_range(self):
        _plan, (rows, notes) = self.convert([
            ["Расписание звонков"],
            ["№ пары", "Время"],
            ["1", "8.30-10.00"],
            ["2", "10:10-11:40"],
        ])

        self.assertEqual(rows[0][1], {
            "Вид": "Пара", "Смена": "1", "Номер": "1",
            "Начало": "08:30", "Конец": "10:00",
        })
        self.assertEqual(rows[0][0], 3)
        self.assertEqual(len(notes), 2)

    def test_group_course_comes_from_the_name(self):
        _plan, (rows, notes) = self.convert([
            ["Группа", "Курс"], ["ПО-107", ""], ["КС-211", "2 курс"],
        ])

        self.assertEqual([r["Курс"] for _l, r in rows], ["1", "2"])
        self.assertTrue(any("взят из названия" in note for note in notes))

    def test_groups_without_course_column(self):
        _plan, (rows, _notes) = self.convert([["Группа"], ["ПО-107"]])

        self.assertEqual(rows[0][1]["Курс"], "1")
        self.assertIsNone(rows[0][1]["Смена"])

    def test_rows_empty_in_all_used_columns_are_skipped(self):
        _plan, (rows, _notes) = self.convert([
            ["Группа", "Предмет", "Преподаватель", "Заметка"],
            ["ПО-107", "Физика", "Петров П. П.", ""],
            ["", "", "", "подпись"],
        ])

        self.assertEqual(len(rows), 1)

    def test_line_numbers_follow_the_file(self):
        t = Table("f", "t", [["ФИО"], ["Иванов И. И."]], [5, 9])
        rows, _ = imap.convert(t, imap.auto_plan(t))

        self.assertEqual(rows[0][0], 9)

    def test_personal_columns_are_reported_not_loaded(self):
        t = table([["ФИО", "ИИН", "Телефон"], ["Иванов И. И.", "1", "2"]])
        plan = imap.auto_plan(t)
        rows, _ = imap.convert(t, plan)

        self.assertEqual(imap.personal_columns(t, plan), ["ИИН", "Телефон"])
        self.assertEqual(list(rows[0][1]), ["ФИО", "Тег"])

    def test_no_plan_no_rows(self):
        self.assertEqual(imap.convert(table([["x"]]), {"kind": None}), ([], []))


if __name__ == "__main__":
    unittest.main()
