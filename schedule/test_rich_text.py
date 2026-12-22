"""Чистка HTML, модель документа, Word-файл, размеры картинок (раунд 76).

Модули не зависят от Django, поэтому тесты обычные unittest: их можно
запускать и без базы (`python -m unittest schedule.test_rich_text`).
"""

import io
import re
import struct
import unittest
import zipfile
import zlib
from xml.etree import ElementTree

from schedule import rich_text
from schedule.docx_io import build_docx
from schedule.image_info import sniff_image
from schedule.rich_text import (
    clean_href,
    has_content,
    image_id_of,
    image_ids,
    parse,
    plain_text,
    sanitize,
    to_html,
)

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def png(width=4, height=3):
    raw = b"".join(b"\x00" + b"\x10\x20\x30" * width for _ in range(height))

    def chunk(kind, data):
        body = kind + data

        return (
            struct.pack(">I", len(data)) + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def gif(width=5, height=7):
    return b"GIF89a" + struct.pack("<HH", width, height) + b"\x00\x00\x00;"


def jpeg(width=30, height=20):
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, height, width, 1) + b"\x01\x11\x00"

    return b"\xff\xd8" + b"\xff\xe0\x00\x04\x00\x00" + sof + b"\xff\xd9"


class SanitizeTests(unittest.TestCase):
    def test_plain_paragraphs_and_inline_formats(self):
        self.assertEqual(
            sanitize("<p>Привет <b>мир</b> и <i>все</i></p>"),
            "<p>Привет <strong>мир</strong> и <em>все</em></p>",
        )

    def test_browser_divs_become_paragraphs(self):
        self.assertEqual(
            sanitize("<div>один</div><div><br></div><div>два</div>"),
            "<p>один</p><p><br></p><p>два</p>",
        )

    def test_text_without_any_tag_is_a_paragraph(self):
        self.assertEqual(sanitize("просто текст"), "<p>просто текст</p>")

    def test_implicit_paragraph_end(self):
        self.assertEqual(sanitize("<p>a<p>b"), "<p>a</p><p>b</p>")

    def test_scripts_styles_and_events_are_removed(self):
        html = (
            '<p onclick="x()">ok<script>alert(1)</script></p>'
            "<style>p{color:red}</style><iframe src='x'>t</iframe>"
            '<p style="color:red" class="MsoNormal">два</p>'
        )

        self.assertEqual(sanitize(html), "<p>ok</p><p>два</p>")

    def test_unknown_tags_keep_their_text(self):
        self.assertEqual(
            sanitize("<p><o:p>текст</o:p> <font color=red>ещё</font></p>"),
            "<p>текст ещё</p>",
        )

    def test_html_in_text_is_escaped(self):
        self.assertEqual(
            sanitize("<p>1 &lt; 2 &amp; &lt;b&gt;</p>"),
            "<p>1 &lt; 2 &amp; &lt;b&gt;</p>",
        )

    def test_only_safe_links_survive(self):
        self.assertEqual(clean_href("javascript:alert(1)"), "")
        self.assertEqual(clean_href(" java\nscript:alert(1)"), "")
        self.assertEqual(clean_href("data:text/html,x"), "")
        self.assertEqual(clean_href("https://a.kz/x?y=1"), "https://a.kz/x?y=1")
        self.assertEqual(clean_href("mailto:a@b.kz"), "mailto:a@b.kz")
        self.assertEqual(clean_href("/relative"), "")
        self.assertEqual(
            sanitize('<a href="https://a.kz">x</a><a href="javascript:1">y</a>'),
            '<p><a href="https://a.kz" rel="noopener noreferrer">x</a>y</p>',
        )

    def test_formatting_from_styles(self):
        html = (
            '<p><span style="font-weight:bold;font-style:italic">a</span>'
            '<span style="text-decoration:underline line-through">b</span>'
            '<span style="vertical-align:super">c</span>'
            '<span style="vertical-align:sub">d</span></p>'
        )

        self.assertEqual(
            sanitize(html),
            "<p><strong><em>a</em></strong><u><s>b</s></u>"
            "<sup>c</sup><sub>d</sub></p>",
        )

    def test_alignment_and_first_line_indent(self):
        html = (
            '<p align="center">a</p>'
            '<p style="text-align:justify;text-indent:35.4pt">b</p>'
            '<p style="text-align:left;text-indent:0">c</p>'
        )

        self.assertEqual(
            sanitize(html),
            '<p style="text-align:center">a</p>'
            '<p style="text-align:justify;text-indent:1.25cm">b</p>'
            "<p>c</p>",
        )

    def test_headings_are_limited_to_four_levels(self):
        self.assertEqual(
            sanitize("<h1>a</h1><h3>b</h3><h6>c</h6>"),
            "<h1>a</h1><h3>b</h3><h4>c</h4>",
        )

    def test_lists_and_nesting(self):
        html = "<ul><li>one<li>two<ul><li>in</li></ul></li></ul><ol><li>x</li></ol>"
        out = sanitize(html)

        self.assertEqual(
            out,
            "<ul><li>one</li><li><p>two</p><ul><li>in</li></ul></li></ul>"
            "<ol><li>x</li></ol>",
        )

    def test_table_with_merged_cells(self):
        html = (
            "<table><tr><th>№</th><th colspan=2>Работа</th></tr>"
            "<tr><td rowspan=2>1</td><td>a</td><td>b<br>c</td></tr>"
            "<tr><td></td><td><b>z</b></td></tr></table>"
        )

        self.assertEqual(
            sanitize(html),
            "<table><tbody><tr><th>№</th><th colspan=\"2\">Работа</th></tr>"
            "<tr><td rowspan=\"2\">1</td><td>a</td><td>b<br>c</td></tr>"
            "<tr><td><br></td><td><strong>z</strong></td></tr></tbody></table>",
        )

    def test_stray_cell_outside_a_table_is_just_text(self):
        self.assertEqual(sanitize("<td>x</td>"), "<p>x</p>")

    def test_blockquote_and_rule(self):
        self.assertEqual(
            sanitize("<blockquote>q</blockquote><hr>"),
            "<blockquote>q</blockquote><hr>",
        )

    def test_blank_paragraphs_are_dropped_but_nbsp_lines_stay(self):
        self.assertEqual(
            sanitize("<p></p><p> </p><p>&nbsp;</p><p>a</p>"),
            "<p>&nbsp;</p><p>a</p>",
        )

    def test_trailing_word_nbsp_is_removed(self):
        self.assertEqual(
            sanitize("<p>Текст<o:p>&nbsp;</o:p></p>"), "<p>Текст</p>"
        )

    def test_unclosed_formatting_does_not_leak_into_next_paragraph(self):
        out = sanitize("<p><b>жирный</p><p>обычный</p>")

        self.assertEqual(out, "<p><strong>жирный</strong></p><p>обычный</p>")

    def test_depth_is_limited(self):
        html = "<div>" * 5000 + "глубоко" + "</div>" * 5000

        self.assertEqual(sanitize(html), "<p>глубоко</p>")

    def test_result_is_stable(self):
        samples = [
            "<div>Привет <b>мир</b></div><div><br></div>",
            "<ul><li>a<ul><li>b</li></ul></li></ul>",
            "<table><tr><td>1</td><td>2</td></tr></table><p>x</p>",
            '<p style="text-align:right;text-indent:1cm">r</p>',
            "<blockquote><p>q</p><p>w</p></blockquote>",
        ]

        for sample in samples:
            once = sanitize(sample)
            self.assertEqual(sanitize(once), once, sample)

    def test_garbage_does_not_crash(self):
        for sample in ("<", "<<>>", "<p", "</p></div></td>", "<table><li><td>",
                       "<![if x]>", "<!--", "&&&;", "<ul></li></ul>", "\x00"):
            sanitize(sample)

        self.assertEqual(sanitize(None), "")
        self.assertEqual(sanitize(""), "")


class WordPasteTests(unittest.TestCase):
    def test_word_list_paragraphs_become_real_lists(self):
        html = (
            "<!--StartFragment-->"
            "<p class=MsoListParagraphCxSpFirst style='text-indent:-18.0pt;"
            "mso-list:l0 level1 lfo1'><![if !supportLists]><span "
            "style='font-family:Symbol'>·<span style='font:7.0pt \"Times New "
            "Roman\"'>&nbsp;&nbsp;&nbsp;</span></span><![endif]>Первый"
            "<o:p></o:p></p>"
            "<p class=MsoListParagraphCxSpMiddle style='mso-list:l0 level2 "
            "lfo1'><![if !supportLists]><span>o<span>&nbsp;&nbsp;</span></span>"
            "<![endif]>Вложенный</p>"
            "<p class=MsoListParagraphCxSpLast style='mso-list:l1 level1 lfo2'>"
            "<![if !supportLists]><span>1.<span>&nbsp;&nbsp;</span></span>"
            "<![endif]>Нумерованный</p><!--EndFragment-->"
        )

        self.assertEqual(
            sanitize(html),
            "<ul><li><p>Первый</p><ul><li>Вложенный</li></ul></li></ul>"
            "<ol><li>Нумерованный</li></ol>",
        )

    def test_word_list_with_comment_markers(self):
        html = (
            '<p style="mso-list:l0 level1 lfo1"><!--[if !supportLists]-->'
            "<span>1)<span>&nbsp;</span></span><!--[endif]-->Один</p>"
            '<p style="mso-list:l0 level1 lfo1"><!--[if !supportLists]-->'
            "<span>2)</span><!--[endif]-->Два</p>"
        )

        self.assertEqual(sanitize(html), "<ol><li>Один</li><li>Два</li></ol>")

    def test_word_paragraph_keeps_center_and_indent(self):
        html = (
            "<p class=MsoNormal align=center style='text-align:center;"
            "text-indent:35.4pt'>По центру<o:p>&nbsp;</o:p></p>"
        )

        self.assertEqual(
            sanitize(html),
            '<p style="text-align:center;text-indent:1.25cm">По центру</p>',
        )

    def test_word_conditional_blocks_are_ignored(self):
        html = (
            "<html><head><!--[if gte mso 9]><xml><o:OfficeDocumentSettings>"
            "</o:OfficeDocumentSettings></xml><![endif]--><style>p{}</style>"
            "</head><body><p>Текст</p></body></html>"
        )

        self.assertEqual(sanitize(html), "<p>Текст</p>")


class ImageTests(unittest.TestCase):
    def test_only_own_images_survive_by_default(self):
        html = (
            '<p><img src="/practice/image/5/" width="300">'
            '<img src="file:///C:/a.png"><img src="http://evil/x.png">'
            '<img src="data:image/png;base64,AAAA"></p>'
        )

        self.assertEqual(
            sanitize(html),
            '<p><img src="/practice/image/5/" alt="" width="300"></p>',
        )

    def test_handler_can_replace_or_drop(self):
        def handler(src):
            return "/practice/image/9/" if src == "pasted" else None

        self.assertEqual(
            sanitize('<p><img src="pasted"><img src="other"></p>', handler),
            '<p><img src="/practice/image/9/" alt=""></p>',
        )

    def test_width_is_limited(self):
        out = sanitize('<p><img src="/practice/image/1/" width="99999"></p>')

        self.assertIn('width="2000"', out)

    def test_image_helpers(self):
        self.assertEqual(image_id_of("/practice/image/12/"), 12)
        self.assertIsNone(image_id_of("/practice/image/x/"))
        self.assertIsNone(image_id_of("//evil/practice/image/1/"))
        blocks = parse(
            '<p><img src="/practice/image/3/"><img src="/practice/image/3/">'
            '</p><ul><li><img src="/practice/image/4/"></li></ul>'
        )

        self.assertEqual(image_ids(blocks), [3, 4])

    def test_sniff(self):
        self.assertEqual(sniff_image(png(4, 3)), ("image/png", 4, 3))
        self.assertEqual(sniff_image(gif(5, 7)), ("image/gif", 5, 7))
        self.assertEqual(sniff_image(jpeg(30, 20)), ("image/jpeg", 30, 20))
        self.assertIsNone(sniff_image(b"<svg xmlns='x'/>"))
        self.assertIsNone(sniff_image(b"GIF89a"))
        self.assertIsNone(sniff_image(b""))
        self.assertIsNone(sniff_image(None))
        self.assertIsNone(sniff_image(b"\x89PNG\r\n\x1a\n" + b"x" * 5))


class ContentTests(unittest.TestCase):
    def test_has_content(self):
        self.assertFalse(has_content(parse("")))
        self.assertFalse(has_content(parse("<p> </p>")))
        self.assertTrue(has_content(parse("<p>a</p>")))
        self.assertTrue(has_content(parse('<p><img src="/practice/image/1/"></p>')))
        self.assertTrue(has_content(parse("<table><tr><td></td></tr></table>")))
        self.assertTrue(has_content(parse("<hr>")))

    def test_plain_text(self):
        self.assertEqual(plain_text(parse("<p>раз</p><ul><li>два</li></ul>")), "раз два")

    def test_to_html_matches_sanitize(self):
        html = "<p>a <b>b</b></p>"

        self.assertEqual(to_html(parse(html)), sanitize(html))

    def test_module_constants(self):
        self.assertTrue(rich_text.IMAGE_URL.format(7).startswith("/practice/image/"))


SAMPLE = (
    "<h1>1. Введение</h1>"
    '<p style="text-align:justify;text-indent:1.25cm">Практика в '
    "<b>ООО «Ромашка»</b>, x<sup>2</sup> <a href=\"https://a.kz/?b=1&c=2\">ссылка</a>.</p>"
    '<p style="text-align:center"><img src="/practice/image/1/" width="200">'
    "<br>Рисунок 1</p>"
    "<ul><li>Первая<ul><li>вложенная</li></ul></li><li>Вторая</li></ul>"
    "<ol><li>Один</li><li>Два</li></ol><ol><li>Снова с единицы</li></ol>"
    "<table><tr><th>№</th><th colspan=2>Работа</th></tr>"
    "<tr><td rowspan=2>1</td><td>Монтаж</td><td>5 ч</td></tr>"
    "<tr><td>Наладка</td><td>3 ч</td></tr></table>"
    "<blockquote>Цитата</blockquote><hr><p>Конец &lt;tag&gt; &amp; текст</p>"
)


class DocxTests(unittest.TestCase):
    def build(self, html=SAMPLE, images=None, **kw):
        images = {"/practice/image/1/": (png(40, 20), "image/png")} \
            if images is None else images
        data = build_docx(parse(html), images.get, **kw)

        return zipfile.ZipFile(io.BytesIO(data))

    def test_package_is_well_formed(self):
        package = self.build(title="Отчёт", lines=[("Студент", "Иванов")])
        names = package.namelist()

        for name in ("[Content_Types].xml", "_rels/.rels", "word/document.xml",
                     "word/styles.xml", "word/numbering.xml",
                     "word/_rels/document.xml.rels", "word/media/image1.png"):
            self.assertIn(name, names)

        for name in names:
            if name.endswith((".xml", ".rels")):
                ElementTree.fromstring(package.read(name))

    def text_of(self, package):
        root = ElementTree.fromstring(package.read("word/document.xml"))

        return "".join(node.text or "" for node in root.iter(f"{W}t"))

    def test_text_title_and_header_lines(self):
        package = self.build(title="Отчёт по практике", lines=[("Студент", "Иванов")])
        text = self.text_of(package)

        self.assertIn("Отчёт по практике", text)
        self.assertIn("Студент: Иванов", text)
        self.assertIn("1. Введение", text)
        self.assertIn("Конец <tag> & текст", text)

    def test_structure_counts(self):
        package = self.build()
        root = ElementTree.fromstring(package.read("word/document.xml"))

        self.assertEqual(len(list(root.iter(f"{W}tbl"))), 1)
        self.assertEqual(len(list(root.iter(f"{W}numPr"))), 6)
        self.assertEqual(len(list(root.iter(f"{W}drawing"))), 1)
        self.assertEqual(len(list(root.iter(f"{W}hyperlink"))), 1)
        spans = [node.get(f"{W}val") for node in root.iter(f"{W}gridSpan")]
        merges = [node.get(f"{W}val") for node in root.iter(f"{W}vMerge")]

        self.assertEqual(spans, ["2"])
        self.assertEqual(merges, ["restart", None])

    def test_each_ordered_list_restarts(self):
        package = self.build()
        numbering = ElementTree.fromstring(package.read("word/numbering.xml"))
        ids = [num.get(f"{W}numId") for num in numbering.iter(f"{W}num")]

        self.assertEqual(ids, ["1", "3", "4"])

    def test_picture_size_is_limited_to_the_page(self):
        big = {"/practice/image/1/": (png(3000, 100), "image/png")}
        html = '<p><img src="/practice/image/1/"></p>'
        package = self.build(html, big)
        text = package.read("word/document.xml").decode("utf-8")
        marker = '<wp:extent cx="'
        cx = int(text.split(marker)[1].split('"')[0])

        self.assertLessEqual(cx, 624 * 9525)

    def test_missing_picture_gets_a_note(self):
        package = self.build(images={})

        self.assertIn("[картинка недоступна]", self.text_of(package))
        self.assertNotIn("word/media/image1.png", package.namelist())

    def test_xml_unsafe_characters_do_not_break_the_file(self):
        package = self.build("<p>a\x01b\x0bc &lt;&amp;</p>")

        self.assertEqual(self.text_of(package), "abc <&")

    def test_empty_document_still_opens(self):
        package = self.build("")

        ElementTree.fromstring(package.read("word/document.xml"))

    def test_table_rows_are_padded(self):
        package = self.build(
            "<table><tr><td>1</td><td>2</td><td>3</td></tr><tr><td>a</td></tr></table>"
        )
        root = ElementTree.fromstring(package.read("word/document.xml"))
        rows = list(root.iter(f"{W}tr"))

        def width(row):
            total = 0

            for cell in row.iter(f"{W}tc"):
                span = cell.find(f"{W}tcPr/{W}gridSpan")
                total += 1 if span is None else int(span.get(f"{W}val"))

            return total

        self.assertEqual([width(row) for row in rows], [3, 3])

    def test_table_column_widths_follow_the_weights(self):
        table = rich_text.Block("table", widths=[1, 3], rows=[[
            rich_text.Cell(blocks=[rich_text.Block(
                "p", runs=[rich_text.Run("text", text="a")])]),
            rich_text.Cell(blocks=[rich_text.Block(
                "p", runs=[rich_text.Run("text", text="b")])]),
        ]])
        data = build_docx([table])
        xml = zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml").decode()
        grid = [int(n) for n in re.findall(r'<w:gridCol w:w="(\d+)"/>', xml)]

        self.assertEqual(len(grid), 2)
        self.assertAlmostEqual(grid[1] / grid[0], 3, delta=0.01)
        self.assertIn(f'<w:tcW w:w="{grid[1]}" w:type="dxa"/>', xml)

    def test_page_break_block(self):
        blocks = parse("<p>раз</p>")
        blocks.append(rich_text.Block("pagebreak"))
        blocks += parse("<p>два</p>")
        xml = zipfile.ZipFile(io.BytesIO(build_docx(blocks))).read(
            "word/document.xml"
        ).decode()

        self.assertLess(xml.index("раз"), xml.index('w:type="page"'))
        self.assertLess(xml.index('w:type="page"'), xml.index("два"))
        self.assertEqual(sanitize("<p>x</p>"), to_html(parse("<p>x</p>")))


if __name__ == "__main__":
    unittest.main()
