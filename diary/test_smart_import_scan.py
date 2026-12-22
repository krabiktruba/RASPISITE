"""Умная загрузка, раунд 80: Word, PDF, фото через страницу загрузки."""

import json
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from schedule import ocr_read, scan_read, smart_import
from schedule.models import (
    IMPORT_APPLIED,
    Day,
    Group,
    ImportBatch,
    Pair,
    Teacher,
)
from schedule.test_scan_read import VISION, cell, make_docx, table, tiny_png

from .test_smart_import import SmartBase, csv_file


def docx_file(name, body):
    return SimpleUploadedFile(name, make_docx(body))


def vision_scanner(reply):
    content = reply if isinstance(reply, str) else json.dumps(reply)

    def post(url, payload, headers, timeout):
        return {"choices": [{"message": {"content": content}}]}

    return scan_read.Scanner(vision=VISION, post=post)


def with_scanner(scanner):
    return mock.patch.object(scan_read, "scanner_from_settings", return_value=scanner)


SCHEDULE_ROWS = [
    ["Группа", "День", "№ пары", "Предмет", "Преподаватель"],
    ["А-01", "вт", "2 пара", "Химия", "Иванов И. И."],
]


class WordUploadTests(SmartBase):
    def test_a_word_table_goes_through_preview_and_loads(self):
        body = table(*[[cell(text) for text in row] for row in SCHEDULE_ROWS])
        self.login()
        response = self.client.post(
            reverse("import_home"), {"files": [docx_file("plan.docx", body)]}
        )
        batch = ImportBatch.objects.order_by("-batch_id").first()

        self.assertRedirects(
            response, self.preview_url(batch), fetch_redirect_response=False
        )
        page = self.client.get(self.preview_url(batch))

        self.assertContains(page, "plan.docx")
        self.assertContains(page, "Химия")

        self.apply(batch)
        batch.refresh_from_db()

        self.assertEqual(batch.status, IMPORT_APPLIED)
        self.assertTrue(
            Day.objects.filter(group=self.group, weekday_id=2, pair_number=2).exists()
        )

    def test_a_document_without_tables_is_explained_and_nothing_is_created(self):
        self.login()
        response = self.client.post(
            reverse("import_home"),
            {"files": [docx_file("text.docx", "<w:p><w:r><w:t>Текст</w:t></w:r></w:p>")]},
        )

        self.assertRedirects(
            response, reverse("import_home"), fetch_redirect_response=False
        )
        self.assertIn("нет таблиц", " ".join(self.texts(response)))
        self.assertEqual(ImportBatch.objects.count(), 0)

    def test_word_and_excel_style_files_can_be_mixed(self):
        body = table(
            [cell("ФИО")], [cell("Козлов К. К.")],
        )
        self.login()
        self.client.post(
            reverse("import_home"),
            {"files": [docx_file("t.docx", body), csv_file("g.csv", "Группа;Курс\nПО-107;1\n")]},
        )
        batch = ImportBatch.objects.order_by("-batch_id").first()

        self.assertEqual(len(batch.payload), 2)
        self.apply(batch)

        self.assertTrue(Teacher.objects.filter(teacher_name="Козлов К. К.").exists())
        self.assertTrue(Group.objects.filter(group_name="ПО-107").exists())


class PhotoUploadTests(SmartBase):
    def upload_photo(self, scanner, name="photo.png"):
        self.login()

        with with_scanner(scanner):
            return self.client.post(
                reverse("import_home"),
                {"files": [SimpleUploadedFile(name, tiny_png())]},
            )

    def test_a_photo_read_by_the_ai_goes_through_preview_with_a_warning(self):
        scanner = vision_scanner({"tables": [{"title": "Расписание", "rows": SCHEDULE_ROWS}]})
        response = self.upload_photo(scanner)
        batch = ImportBatch.objects.order_by("-batch_id").first()

        self.assertRedirects(
            response, self.preview_url(batch), fetch_redirect_response=False
        )
        self.assertIn("прочитано ИИ по фото", batch.payload[0]["source"])

        page = self.client.get(self.preview_url(batch))

        self.assertContains(page, "прочитано ИИ по фото")
        self.assertContains(page, "Химия")
        self.assertFalse(Pair.objects.filter(pair_name="Химия").exists())

    def test_a_misread_unknown_teacher_is_a_question_not_a_new_teacher(self):
        rows = [row[:] for row in SCHEDULE_ROWS]
        rows[1][4] = "Иваноа И. И."  # ошибка распознавания
        self.upload_photo(vision_scanner({"tables": [{"title": "", "rows": rows}]}))
        batch = ImportBatch.objects.order_by("-batch_id").first()
        page = self.client.get(self.preview_url(batch))

        self.assertContains(page, "Нужны ваши ответы")
        self.assertContains(page, "Иваноа И. И.")

        self.apply(batch)
        batch.refresh_from_db()
        self.assertNotEqual(batch.status, IMPORT_APPLIED)
        self.assertFalse(Teacher.objects.filter(teacher_name="Иваноа И. И.").exists())

    def test_without_any_reader_the_upload_says_what_to_install(self):
        response = self.upload_photo(scan_read.Scanner())

        self.assertRedirects(
            response, reverse("import_home"), fetch_redirect_response=False
        )
        joined = " ".join(self.texts(response))

        self.assertIn("Tesseract", joined)
        self.assertEqual(ImportBatch.objects.count(), 0)

    def test_a_dead_ai_for_photos_is_reported_and_tesseract_is_used(self):
        class Ocr:
            available = True
            path = "t"
            timeout = 5

            def languages(self):
                return "eng"

        def dead(*args):
            from schedule import ai_assist
            raise ai_assist.AiUnavailable("не отвечает")

        scanner = scan_read.Scanner(ocr=Ocr(), vision=VISION, post=dead)
        words = [
            {"left": 10, "top": 10, "width": 70, "height": 20, "conf": 90, "text": "ФИО"},
            {"left": 10, "top": 50, "width": 90, "height": 20, "conf": 90, "text": "Козлов"},
        ]

        with mock.patch.object(ocr_read, "run_tesseract", return_value=words):
            response = self.upload_photo(scanner)

        batch = ImportBatch.objects.order_by("-batch_id").first()

        self.assertRedirects(
            response, self.preview_url(batch), fetch_redirect_response=False
        )
        self.assertTrue(any("Tesseract" in t for t in self.texts(response)))
        self.assertIn("распознано по фото", batch.payload[0]["source"])

    def test_only_staff_can_upload_photos(self):
        self.client.force_login(self.teacher_user)
        response = self.client.post(
            reverse("import_home"),
            {"files": [SimpleUploadedFile("p.png", tiny_png())]},
        )

        self.assertEqual(response.status_code, 403)


class HomePageTests(SmartBase):
    def test_page_shows_what_can_be_read(self):
        self.login()

        with with_scanner(scan_read.Scanner()):
            page = self.client.get(reverse("import_home"))

        self.assertContains(page, "Word:")
        self.assertContains(page, ".docx")
        self.assertContains(page, "Фото и сканы:")
        self.assertContains(page, "не читаются")

    def test_page_names_the_vision_model_and_tesseract(self):
        class Ocr:
            available = True

            def languages(self):
                return "rus+eng"

        self.login()
        scanner = scan_read.Scanner(ocr=Ocr(), vision=VISION)

        with with_scanner(scanner):
            page = self.client.get(reverse("import_home"))

        self.assertContains(page, "ИИ с поддержкой картинок (vl)")
        self.assertContains(page, "Tesseract (rus+eng)")

    @override_settings(AI_IMPORT_VISION_MODEL="", OCR_TESSERACT_CMD="/no/such/tesseract")
    def test_settings_without_tools_do_not_break_the_page(self):
        self.login()

        self.assertEqual(self.client.get(reverse("import_home")).status_code, 200)

    def test_batches_survive_a_missing_scanner_module_state(self):
        # start_batch берёт настройки сайта: страница работает и без патчей
        self.login()
        response = self.client.post(
            reverse("import_home"), {"files": [csv_file("t.csv", "ФИО\nКозлов К. К.\n")]}
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(smart_import.MAX_UPLOAD_BYTES, 30 * 1024 * 1024)
