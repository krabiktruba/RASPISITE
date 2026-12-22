"""Чтение Word, PDF, фото и сканов (раунд 80). Django не нужен."""

import io
import json
import os
import struct
import unittest
import zipfile
import zlib
from unittest import mock

from schedule import (
    ai_assist,
    docx_read,
    import_map,
    ocr_read,
    pdf_read,
    scan_read,
    table_read,
)

try:
    import pdfplumber  # noqa: F401
    HAVE_PLUMBER = True
except ImportError:
    HAVE_PLUMBER = False

try:
    from PIL import Image, ImageDraw, ImageFont
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

try:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas as rl_canvas
    HAVE_REPORTLAB = True
except ImportError:
    HAVE_REPORTLAB = False

NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def para(text):
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def cell(text, span=1, vmerge=None):
    props = ""

    if span > 1:
        props += f'<w:gridSpan w:val="{span}"/>'

    if vmerge == "restart":
        props += '<w:vMerge w:val="restart"/>'
    elif vmerge == "continue":
        props += "<w:vMerge/>"

    return f"<w:tc><w:tcPr>{props}</w:tcPr>{para(text) if text else '<w:p/>'}</w:tc>"


def table(*rows):
    body = "".join(f"<w:tr>{''.join(row)}</w:tr>" for row in rows)

    return f"<w:tbl><w:tblPr/>{body}</w:tbl>"


def make_docx(body, extra=""):
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f"{extra}<w:document {NS}><w:body>{body}</w:body></w:document>"
    )
    buffer = io.BytesIO()

    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", xml)

    return buffer.getvalue()


class DocxTests(unittest.TestCase):
    def test_a_simple_table_with_the_heading_before_it(self):
        raw = make_docx(
            para("Преподаватели")
            + table(
                [cell("ФИО"), cell("Кафедра")],
                [cell("Иванов И. И."), cell("Математики")],
            )
        )
        found = docx_read.read_docx(raw)

        self.assertEqual(found, [("Преподаватели", [
            ["ФИО", "Кафедра"], ["Иванов И. И.", "Математики"],
        ])])

    def test_horizontal_and_vertical_merges_are_filled(self):
        raw = make_docx(table(
            [cell("Группа"), cell("День"), cell("Предмет")],
            [cell("ПО-107", vmerge="restart"), cell("Пн"), cell("Алгебра")],
            [cell("", vmerge="continue"), cell("Вт"), cell("Физика")],
            [cell("Общее", span=3)],
        ))
        rows = docx_read.read_docx(raw)[0][1]

        self.assertEqual(rows[2], ["ПО-107", "Вт", "Физика"])
        self.assertEqual(rows[3], ["Общее", "Общее", "Общее"])

    def test_several_tables_and_empty_ones(self):
        raw = make_docx(
            para("Первая") + table([cell("a"), cell("b")])
            + table([cell("")]) + table([cell("c")])
        )
        found = docx_read.read_docx(raw)

        self.assertEqual([title for title, _rows in found], ["Первая", ""])

    def test_text_is_collected_from_runs_tabs_and_content_controls(self):
        xml = (
            "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Ива</w:t></w:r>"
            "<w:r><w:t>нов</w:t></w:r><w:r><w:tab/></w:r>"
            "<w:r><w:t>И. И.</w:t></w:r>"
            "<w:del><w:r><w:delText>старое</w:delText></w:r></w:del></w:p></w:tc></w:tr></w:tbl>"
        )
        raw = make_docx(f"<w:sdt><w:sdtContent>{xml}</w:sdtContent></w:sdt>")

        self.assertEqual(docx_read.read_docx(raw)[0][1], [["Иванов И. И."]])

    def test_rows_of_different_length_are_padded(self):
        raw = make_docx(table([cell("a"), cell("b"), cell("c")], [cell("d")]))

        self.assertEqual(
            docx_read.read_docx(raw)[0][1], [["a", "b", "c"], ["d", "", ""]]
        )

    def test_doctype_and_entities_are_refused(self):
        raw = make_docx(
            table([cell("a")]),
            extra='<!DOCTYPE x [<!ENTITY e "boom">]>',
        )

        with self.assertRaises(docx_read.DocxError):
            docx_read.read_docx(raw)

    def test_a_huge_part_is_refused(self):
        raw = make_docx(table([cell("a")]))

        with mock.patch.object(docx_read, "MAX_PART", 50):
            with self.assertRaises(docx_read.DocxError):
                docx_read.read_docx(raw)

    def test_broken_files_are_explained(self):
        for raw in (b"not a zip", make_docx("<w:p>"), b"PK\x03\x04junk"):
            with self.subTest(raw=raw[:12]):
                with self.assertRaises(docx_read.DocxError):
                    docx_read.read_docx(raw)

    def test_is_docx_looks_inside_the_archive(self):
        self.assertTrue(docx_read.is_docx(make_docx(para("x"))))
        self.assertFalse(docx_read.is_docx(b"hello"))
        buffer = io.BytesIO()

        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("xl/workbook.xml", "<x/>")

        self.assertFalse(docx_read.is_docx(buffer.getvalue()))

    def test_through_the_common_reader_names_and_sources(self):
        raw = make_docx(
            para("Звонки") + table([cell("Номер"), cell("Начало")], [cell("1"), cell("8:00")])
            + para("Группы") + table([cell("Группа"), cell("Курс")], [cell("ПО-107"), cell("1")])
        )

        for filename in ("plan.docx", "plan.bin"):
            with self.subTest(filename=filename):
                tables, problems = table_read.read_files([(filename, raw)])

                self.assertEqual(problems, [])
                self.assertEqual(
                    [t.name for t in tables], ["plan / Звонки", "plan / Группы"]
                )
                self.assertEqual(tables[0].rows[1], ["1", "8:00"])

    def test_a_document_without_tables_says_so(self):
        tables, problems = table_read.read_files(
            [("text.docx", make_docx(para("Просто текст")))]
        )

        self.assertEqual(tables, [])
        self.assertIn("нет таблиц", problems[0])

    def test_old_word_formats_are_explained(self):
        for name in ("a.doc", "b.rtf", "c.odt"):
            with self.subTest(name=name):
                tables, problems = table_read.read_files([(name, b"\xd0\xcf\x11\xe0xx")])

                self.assertEqual(tables, [])
                self.assertIn(".docx", problems[0])

    def test_inside_a_zip(self):
        buffer = io.BytesIO()

        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("a/plan.docx", make_docx(table([cell("ФИО")], [cell("Иванов И. И.")])))

        tables, problems = table_read.read_files([("all.zip", buffer.getvalue())])

        self.assertEqual(problems, [])
        self.assertEqual(tables[0].source, "all.zip / a/plan.docx")


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

def make_pdf(pages):
    """pages — [[строки таблицы]] латиницей; у каждой страницы своя сетка."""
    buffer = io.BytesIO()
    pdf = rl_canvas.Canvas(buffer, pagesize=A4)

    for rows in pages:
        x0, y0, cw, ch = 50, 780, 120, 24
        width = max(len(row) for row in rows)

        for r, row in enumerate(rows):
            for c in range(width):
                pdf.rect(x0 + c * cw, y0 - (r + 1) * ch, cw, ch)

                if c < len(row):
                    pdf.drawString(x0 + c * cw + 4, y0 - (r + 1) * ch + 8, row[c])

        pdf.showPage()

    pdf.save()

    return buffer.getvalue()


def tiny_png(width=4, height=4, gray=200):
    def chunk(kind, data):
        body = kind + data

        return (
            struct.pack(">I", len(data)) + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    raw = b"".join(b"\x00" + bytes([gray]) * width for _ in range(height))

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


@unittest.skipUnless(HAVE_PLUMBER and HAVE_REPORTLAB, "нужны pdfplumber и reportlab")
class PdfTests(unittest.TestCase):
    def test_a_ruled_table_is_read(self):
        raw = make_pdf([[["Group", "Day"], ["PO-107", "Mon"], ["PO-108", "Tue"]]])
        items, problems = pdf_read.read_pdf(raw)

        self.assertEqual(problems, [])
        self.assertEqual(items[0][1], [
            ["Group", "Day"], ["PO-107", "Mon"], ["PO-108", "Tue"],
        ])

    def test_a_table_continued_on_the_next_page_is_glued(self):
        raw = make_pdf([
            [["Group", "Day"], ["A", "Mon"]],
            [["Group", "Day"], ["B", "Tue"]],
        ])
        items, _problems = pdf_read.read_pdf(raw)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0][1], [["Group", "Day"], ["A", "Mon"], ["B", "Tue"]])

    def test_tables_with_different_widths_stay_apart(self):
        raw = make_pdf([[["a", "b"], ["1", "2"]], [["a", "b", "c"], ["1", "2", "3"]]])
        items, _problems = pdf_read.read_pdf(raw)

        self.assertEqual(len(items), 2)

    def test_too_many_pages_are_refused(self):
        raw = make_pdf([[["a", "b"], ["1", "2"]]] * 2)

        with mock.patch.object(pdf_read, "MAX_PAGES", 1):
            with self.assertRaises(pdf_read.PdfError):
                pdf_read.read_pdf(raw)

    def test_garbage_is_explained(self):
        with self.assertRaises(pdf_read.PdfError):
            pdf_read.read_pdf(b"%PDF-1.4 garbage")

    def test_through_the_common_reader(self):
        raw = make_pdf([[["Group", "Day"], ["PO-107", "Mon"]]])
        tables, problems = table_read.read_files([("plan.pdf", raw)])

        self.assertEqual(problems, [])
        self.assertEqual(tables[0].name, "plan")
        self.assertEqual(tables[0].rows[1], ["PO-107", "Mon"])

    def test_a_pdf_without_tables_is_reported(self):
        buffer = io.BytesIO()
        pdf = rl_canvas.Canvas(buffer, pagesize=A4)
        pdf.drawString(50, 780, "just a line of text")
        pdf.save()
        tables, problems = table_read.read_files([("t.pdf", buffer.getvalue())])

        self.assertEqual(tables, [])
        self.assertIn("не найдено таблиц", problems[0])

    @unittest.skipUnless(HAVE_PIL, "нужен Pillow")
    def test_a_scanned_page_goes_to_the_scanner(self):
        buffer = io.BytesIO()
        pdf = rl_canvas.Canvas(buffer, pagesize=A4)
        image = Image.new("L", (200, 100), 255)
        path = io.BytesIO()
        image.save(path, format="PNG")
        path.seek(0)

        from reportlab.lib.utils import ImageReader
        pdf.drawImage(ImageReader(path), 50, 500, width=200, height=100)
        pdf.save()
        seen = []

        class FakeScanner:
            def read_image(self, name, raw):
                seen.append((name, raw[:4]))

                return [("", [["Group", "Day"], ["A", "Mon"]], "распознано по фото: проверьте")]

        items, problems = pdf_read.read_pdf(buffer.getvalue(), "s.pdf", FakeScanner())

        self.assertEqual(problems, [])
        self.assertEqual(seen, [("s.pdf стр. 1", b"\x89PNG")])
        self.assertEqual(items[0][0], "стр. 1")

        _items, without = pdf_read.read_pdf(buffer.getvalue(), "s.pdf", None)
        self.assertIn("скан", without[0])


# ---------------------------------------------------------------------------
# Картинки: подготовка и сборка таблицы из слов
# ---------------------------------------------------------------------------

def w(text, left, top, width=70, height=20, conf=90.0):
    return {"left": left, "top": top, "width": width, "height": height,
            "conf": conf, "text": text}


class LayoutTests(unittest.TestCase):
    def test_a_table_is_rebuilt_from_words(self):
        words = [
            w("Группа", 10, 10), w("Предмет", 200, 10, 90), w("Кабинет", 420, 10),
            w("ПО-107", 10, 50), w("Алгебра", 200, 52, 80), w("12", 420, 51, 30),
            w("ПО-108", 10, 90), w("Физика", 200, 90, 70),
            w("Лаб.", 420, 91, 40),
        ]
        rows, doubtful = ocr_read.layout_rows(words)

        self.assertEqual(doubtful, 0)
        self.assertEqual(rows, [
            ["Группа", "Предмет", "Кабинет"],
            ["ПО-107", "Алгебра", "12"],
            ["ПО-108", "Физика", "Лаб."],
        ])

    def test_words_of_one_cell_are_joined(self):
        words = [
            w("Иванов", 10, 10, 80), w("И.", 100, 10, 20), w("И.", 130, 11, 20),
            w("Алгебра", 300, 10, 80),
            w("Петров", 10, 50, 80), w("П.", 100, 50, 20), w("П.", 130, 50, 20),
            w("Физика", 300, 50, 70),
        ]
        rows, _doubtful = ocr_read.layout_rows(words)

        self.assertEqual(rows, [["Иванов И. И.", "Алгебра"], ["Петров П. П.", "Физика"]])

    def test_an_empty_cell_stays_empty(self):
        words = [
            w("a", 10, 10), w("b", 200, 10), w("c", 400, 10),
            w("d", 10, 50), w("f", 400, 50),
            w("g", 10, 90), w("h", 200, 90), w("i", 400, 90),
        ]
        rows, _doubtful = ocr_read.layout_rows(words)

        self.assertEqual(rows[1], ["d", "", "f"])

    def test_a_wide_heading_does_not_merge_the_columns(self):
        words = [
            w("Расписание", 10, 10, 200), w("первого", 220, 10, 100),
            w("курса", 330, 10, 100), w("на", 440, 10, 40), w("осень", 490, 10, 80),
            w("a", 10, 60), w("b", 250, 60), w("c", 500, 60),
            w("d", 10, 100), w("e", 250, 100), w("f", 500, 100),
        ]
        rows, _doubtful = ocr_read.layout_rows(words)

        self.assertEqual(rows[1:], [["a", "b", "c"], ["d", "e", "f"]])

    def test_doubtful_words_are_counted(self):
        words = [w("a", 10, 10, conf=30), w("b", 200, 10, conf=95), w("c", 10, 50, conf=59)]
        _rows, doubtful = ocr_read.layout_rows(words)

        self.assertEqual(doubtful, 2)

    def test_no_words_no_rows(self):
        self.assertEqual(ocr_read.layout_rows([]), ([], 0))

    def test_tsv_is_parsed_and_junk_skipped(self):
        text = "\n".join([
            "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
            "1\t1\t0\t0\t0\t0\t0\t0\t500\t500\t-1\t",
            "5\t1\t1\t1\t1\t1\t10\t20\t30\t15\t96.5\tПривет",
            "5\t1\t1\t1\t1\t2\t50\t20\t30\t15\t88\t   ",
            "5\t1\t1\t1\t1\t3\tx\t20\t30\t15\t88\tплохо",
            "short",
        ])
        words = ocr_read.parse_tsv(text)

        self.assertEqual(len(words), 1)
        self.assertEqual(words[0]["text"], "Привет")
        self.assertEqual(words[0]["left"], 10)

    def test_language_choice(self):
        self.assertEqual(ocr_read.choose_languages("rus+eng", {"rus", "eng"}), "rus+eng")
        self.assertEqual(ocr_read.choose_languages("eng", {"rus", "eng"}), "eng")

        with self.assertRaises(ocr_read.ScanError):
            ocr_read.choose_languages("rus+eng", {"eng"})

        with self.assertRaises(ocr_read.ScanError):
            ocr_read.choose_languages("rus", {"deu"})


class ImageTests(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(ocr_read.image_kind(tiny_png()), "image/png")
        self.assertEqual(ocr_read.image_kind(b"\xff\xd8\xff\xe0xxxx"), "image/jpeg")
        self.assertEqual(ocr_read.image_kind(b"RIFF\x00\x00\x00\x00WEBPxxxx"), "image/webp")
        self.assertIsNone(ocr_read.image_kind(b"hello"))

    def test_heic_and_garbage_are_explained(self):
        heic = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 20

        with self.assertRaisesRegex(ocr_read.ScanError, "HEIC"):
            ocr_read.prepare_image(heic)

        with self.assertRaisesRegex(ocr_read.ScanError, "не картинка"):
            ocr_read.prepare_image(b"hello world")

    @unittest.skipUnless(HAVE_PIL, "нужен Pillow")
    def test_prepare_scales_up_and_returns_png(self):
        png, mime = ocr_read.prepare_image(tiny_png(40, 20))
        image = Image.open(io.BytesIO(png))

        self.assertEqual(mime, "image/png")
        self.assertEqual(image.size[0], ocr_read.TARGET_WIDTH)

    @unittest.skipUnless(HAVE_PIL, "нужен Pillow")
    def test_a_huge_picture_is_refused(self):
        with mock.patch.object(ocr_read, "MAX_PIXELS", 10):
            with self.assertRaisesRegex(ocr_read.ScanError, "слишком большая"):
                ocr_read.prepare_image(tiny_png(8, 8))

    @unittest.skipUnless(HAVE_PIL, "нужен Pillow")
    def test_a_broken_picture_is_explained(self):
        with self.assertRaisesRegex(ocr_read.ScanError, "повреждена"):
            ocr_read.prepare_image(b"\x89PNG\r\n\x1a\n" + b"junk" * 10)


# ---------------------------------------------------------------------------
# Scanner: ИИ с «зрением», затем Tesseract
# ---------------------------------------------------------------------------

VISION = ai_assist.parse_config("http://localhost:11434/v1", "vl")
GRID = {"tables": [{"title": "Звонки", "rows": [["Номер", "Начало"], ["1", "8:00"]]}]}


def vision_post(reply, calls=None):
    def post(url, payload, headers, timeout):
        if calls is not None:
            calls.append(payload)

        content = reply if isinstance(reply, str) else json.dumps(reply)

        return {"choices": [{"message": {"content": content}}]}

    return post


class FakeOcr:
    available = True
    path = "tesseract"
    timeout = 5

    def languages(self):
        return "rus+eng"


class ScannerTests(unittest.TestCase):
    def test_vision_model_reads_the_picture(self):
        calls = []
        scanner = scan_read.Scanner(vision=VISION, post=vision_post(GRID, calls))
        found = scanner.read_image("f.png", tiny_png())

        self.assertEqual(found[0][0], "Звонки")
        self.assertEqual(found[0][1], [["Номер", "Начало"], ["1", "8:00"]])
        self.assertIn("ИИ", found[0][2])

        content = calls[0]["messages"][0]["content"]
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/"))

    def test_without_vision_or_tesseract_it_says_what_to_install(self):
        scanner = scan_read.Scanner()

        with self.assertRaisesRegex(ocr_read.ScanError, "Tesseract"):
            scanner.read_image("f.png", tiny_png())

    def test_a_dead_vision_server_falls_back_to_tesseract_once(self):
        words = [w("a", 10, 10), w("b", 200, 10), w("c", 10, 50), w("d", 200, 50)]

        def dead(*args):
            raise ai_assist.AiUnavailable("не отвечает")

        scanner = scan_read.Scanner(ocr=FakeOcr(), vision=VISION, post=dead)

        with mock.patch.object(ocr_read, "run_tesseract", return_value=words) as run:
            first = scanner.read_image("1.png", tiny_png())
            second = scanner.read_image("2.png", tiny_png())

        self.assertEqual(first[0][1], [["a", "b"], ["c", "d"]])
        self.assertIn("Tesseract", first[0][2] + " ".join(scanner.warnings))
        self.assertEqual(run.call_count, 2)
        self.assertEqual(len(scanner.warnings), 1)  # про недоступный ИИ — один раз
        self.assertTrue(second)

    def test_a_nonsense_vision_answer_falls_back(self):
        words = [w("a", 10, 10), w("b", 200, 10)]
        scanner = scan_read.Scanner(
            ocr=FakeOcr(), vision=VISION, post=vision_post("не знаю")
        )

        with mock.patch.object(ocr_read, "run_tesseract", return_value=words):
            found = scanner.read_image("1.png", tiny_png())

        self.assertEqual(found[0][1], [["a", "b"]])
        self.assertIn("не смог", scanner.warnings[0])

    def test_vision_finding_no_table_falls_back_to_tesseract(self):
        words = [w("a", 10, 10)]
        scanner = scan_read.Scanner(
            ocr=FakeOcr(), vision=VISION, post=vision_post({"tables": []})
        )

        with mock.patch.object(ocr_read, "run_tesseract", return_value=words):
            self.assertEqual(scanner.read_image("1.png", tiny_png())[0][1], [["a"]])

    def test_a_remote_vision_server_never_gets_the_picture(self):
        remote = ai_assist.parse_config(
            "https://api.example.com/v1", "vl", allow_remote=True
        )
        calls = []
        scanner = scan_read.Scanner(
            vision=remote, post=vision_post(GRID, calls), ocr=FakeOcr()
        )

        with mock.patch.object(ocr_read, "run_tesseract", return_value=[w("a", 1, 1)]):
            scanner.read_image("1.png", tiny_png())

        self.assertEqual(calls, [])
        self.assertIn("локальный", scanner.warnings[0])

    def test_no_text_on_the_picture(self):
        scanner = scan_read.Scanner(ocr=FakeOcr())

        with mock.patch.object(ocr_read, "run_tesseract", return_value=[]):
            with self.assertRaisesRegex(ocr_read.ScanError, "не найден текст"):
                scanner.read_image("1.png", tiny_png())

    def test_doubtful_words_are_mentioned(self):
        scanner = scan_read.Scanner(ocr=FakeOcr())
        words = [w("a", 10, 10, conf=20), w("b", 200, 10)]

        with mock.patch.object(ocr_read, "run_tesseract", return_value=words):
            note = scanner.read_image("1.png", tiny_png())[0][2]

        self.assertIn("сомнительных слов: 1", note)

    def test_too_many_pictures_in_one_upload(self):
        scanner = scan_read.Scanner(vision=VISION, post=vision_post(GRID), max_images=2)
        scanner.read_image("1.png", tiny_png())
        scanner.read_image("2.png", tiny_png())

        with self.assertRaisesRegex(ocr_read.ScanError, "слишком много"):
            scanner.read_image("3.png", tiny_png())


class VisionReplyTests(unittest.TestCase):
    def test_reply_is_cleaned_and_limited(self):
        data = {"tables": [
            {"title": " Расписание \n", "rows": [["а", None, 5], ["б"]]},
            {"title": "пустая", "rows": [[""], []]},
            "мусор",
            {"rows": "нет"},
        ]}
        found = ai_assist.tables_from_reply(data)

        self.assertEqual(found, [("Расписание", [["а", "", "5"], ["б", "", ""]])])

    def test_limits(self):
        big = {"tables": [{"title": "", "rows": [["x" * 500] * 100] * 600}] * 9}
        found = ai_assist.tables_from_reply(big)

        self.assertEqual(len(found), ai_assist.VISION_MAX_TABLES)
        self.assertEqual(len(found[0][1]), ai_assist.VISION_MAX_ROWS)
        self.assertEqual(len(found[0][1][0]), ai_assist.VISION_MAX_COLUMNS)
        self.assertEqual(len(found[0][1][0][0]), ai_assist.VISION_CELL_CHARS)

    def test_bad_shape(self):
        with self.assertRaises(ai_assist.AiError):
            ai_assist.tables_from_reply({"tables": "x"})


class RecognitionTests(unittest.TestCase):
    """Прочитанное из Word и с фото узнаётся тем же разбором, что и Excel."""

    def test_a_word_schedule_with_a_title_row_is_recognized(self):
        raw = make_docx(table(
            [cell("Расписание на осень", span=5)],
            [cell("Группа"), cell("День"), cell("№ пары"), cell("Предмет"), cell("Преподаватель")],
            [cell("ПО-107"), cell("пн"), cell("1 пара"), cell("Алгебра"), cell("Иванов И. И.")],
        ))
        tables, _problems = table_read.read_files([("s.docx", raw)])
        plan = import_map.auto_plan(tables[0])

        self.assertEqual(plan["kind"], "schedule")
        self.assertEqual(plan["header_row"], 1)

    def test_a_photo_table_with_a_misread_header_still_goes_to_manual_choice(self):
        scanner = scan_read.Scanner(vision=VISION, post=vision_post({"tables": [
            {"title": "", "rows": [["Гр", "Дн"], ["ПО-107", "пн"]]},
        ]}))
        tables, _problems = table_read.read_files([("p.png", tiny_png())], scanner)

        self.assertIsNone(import_map.auto_plan(tables[0])["kind"])


class CommonReaderTests(unittest.TestCase):
    def test_a_photo_without_a_scanner_is_explained(self):
        tables, problems = table_read.read_files([("p.jpg", b"\xff\xd8\xff\xe0data")])

        self.assertEqual(tables, [])
        self.assertIn("фотографий", problems[0])

    def test_a_photo_through_the_scanner_gets_a_note_in_the_source(self):
        scanner = scan_read.Scanner(vision=VISION, post=vision_post(GRID))
        tables, problems = table_read.read_files([("bells.png", tiny_png())], scanner)

        self.assertEqual(problems, [])
        self.assertEqual(tables[0].name, "bells / Звонки")
        self.assertIn("прочитано ИИ по фото", tables[0].source)

    def test_a_failed_photo_does_not_stop_the_other_files(self):
        scanner = scan_read.Scanner()
        tables, problems = table_read.read_files(
            [("p.png", tiny_png()), ("t.csv", "ФИО\nИванов И. И.\n".encode())],
            scanner,
        )

        self.assertEqual(len(tables), 1)
        self.assertEqual(len(problems), 1)
        self.assertIn("p.png", problems[0])

    def test_a_csv_named_like_an_image_is_still_csv(self):
        tables, _problems = table_read.read_files([("t.csv", b"a;b\n1;2\n")])

        self.assertEqual(len(tables), 1)

    def test_image_without_an_extension_is_recognized(self):
        scanner = scan_read.Scanner(vision=VISION, post=vision_post(GRID))
        tables, _problems = table_read.read_files([("photo", tiny_png())], scanner)

        self.assertEqual(len(tables), 1)


@unittest.skipUnless(HAVE_PIL, "нужен Pillow")
class RealTesseractTests(unittest.TestCase):
    """Настоящий Tesseract (если он есть) читает нарисованную таблицу."""

    @classmethod
    def setUpClass(cls):
        cls.ocr = ocr_read.Ocr("", "eng")

        if not cls.ocr.available:
            raise unittest.SkipTest("Tesseract не установлен")

        try:
            cls.ocr.languages()
        except ocr_read.ScanError:
            raise unittest.SkipTest("у Tesseract нет языка eng") from None

        cls.font = None

        for path in (
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "/Library/Fonts/Arial.ttf",
        ):
            if os.path.exists(path):
                cls.font = ImageFont.truetype(path, 28)
                break

        if cls.font is None:
            raise unittest.SkipTest("нет подходящего шрифта")

    def test_a_drawn_table_is_read(self):
        grid = [
            ["Group", "Subject", "Room"],
            ["PO107", "Algebra", "12"],
            ["PO108", "Physics", "14"],
        ]
        image = Image.new("L", (1000, 260), 255)
        draw = ImageDraw.Draw(image)

        for r, row in enumerate(grid):
            for c, text in enumerate(row):
                draw.text((30 + c * 330, 30 + r * 70), text, fill=0, font=self.font)

        out = io.BytesIO()
        image.save(out, format="PNG")
        rows, _doubtful = self.ocr.read(out.getvalue())

        self.assertEqual(len(rows), 3)
        self.assertEqual(len(rows[0]), 3)
        self.assertEqual(rows[1][1], "Algebra")
        self.assertEqual(rows[2][0], "PO108")


if __name__ == "__main__":
    unittest.main()
