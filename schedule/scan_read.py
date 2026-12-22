"""Фото и сканы таблиц: ИИ с «зрением» или Tesseract (раунд 80).

Scanner.read_image(имя, байты) отдаёт [(название, строки, пометка)].
Порядок такой, как просил заказчик («ИИ сразу, и для фото тоже»):

1. если задана «зрячая» модель (AI_IMPORT_VISION_MODEL) и она отвечает —
   таблицу переписывает она;
2. иначе (или если ответ негоден) — программа Tesseract OCR;
3. если нет ни того, ни другого — понятное сообщение, что поставить.

Чтение по картинке всегда неточно, поэтому пометка («прочитано ИИ по
фото», «распознано по фото, сомнительных слов: N») попадает в название
источника и видна в предпросмотре; ничего не сохраняется без просмотра.
Модуль не зависит от Django (настройки читает scanner_from_settings).
"""

from . import ai_assist, ocr_read

MAX_IMAGES = 10


class Scanner:
    def __init__(self, ocr=None, vision=None, post=None, max_images=MAX_IMAGES):
        self.ocr = ocr
        self.vision = vision
        self.post = post
        self.max_images = max_images
        self.count = 0
        self.vision_down = False
        self.warnings = []

    @property
    def usable(self):
        return bool(self.vision) or bool(self.ocr and self.ocr.available)

    def read_image(self, filename, raw):
        """[(название, строки, пометка)]; ScanError — картинку не прочитать."""
        self.count += 1

        if self.count > self.max_images:
            raise ocr_read.ScanError(
                f"слишком много картинок за один раз (не больше "
                f"{self.max_images}): разбейте загрузку на части"
            )

        if not self.usable:
            raise ocr_read.ScanError(
                "чтобы читать фото и сканы, нужен Tesseract OCR или ИИ с "
                "поддержкой картинок (см. настройки AI_IMPORT_VISION_MODEL и "
                "OCR_TESSERACT_CMD); либо сохраните таблицу как .xlsx"
            )

        png, mime = ocr_read.prepare_image(raw)

        if self.vision and not self.vision_down:
            try:
                found = ai_assist.transcribe_image(
                    self.vision, png, mime, post=self.post
                )
            except ai_assist.AiUnavailable as exc:
                self.vision_down = True
                self.warnings.append(
                    f"ИИ для фото недоступен ({exc}): читаю программой "
                    f"Tesseract."
                )
            except ai_assist.AiError as exc:
                self.warnings.append(
                    f"{filename}: ИИ не смог прочитать фото ({exc}): "
                    f"читаю программой Tesseract."
                )
            else:
                if found:
                    return [
                        (title, rows, "прочитано ИИ по фото: проверьте")
                        for title, rows in found
                    ]

        if self.ocr is None or not self.ocr.available:
            raise ocr_read.ScanError(
                "ИИ не нашёл на фото таблицу, а Tesseract не установлен"
            )

        rows, doubtful = ocr_read.layout_rows(
            ocr_read.run_tesseract(
                png, self.ocr.path, self.ocr.languages(), self.ocr.timeout
            )
        )

        if not rows:
            raise ocr_read.ScanError("на картинке не найден текст")

        note = "распознано по фото: проверьте"

        if doubtful:
            note += f", сомнительных слов: {doubtful}"

        return [("", rows, note)]


def scanner_from_settings():
    """Scanner по настройкам сайта (OCR_*, AI_IMPORT_VISION_MODEL)."""
    from django.conf import settings

    try:
        timeout = int(str(getattr(settings, "OCR_TIMEOUT", "") or "").strip()
                      or ocr_read.DEFAULT_TIMEOUT)
    except ValueError:
        timeout = ocr_read.DEFAULT_TIMEOUT

    ocr = ocr_read.Ocr(
        getattr(settings, "OCR_TESSERACT_CMD", ""),
        getattr(settings, "OCR_LANGS", ocr_read.DEFAULT_LANGS),
        min(max(timeout, 10), 600),
    )

    return Scanner(ocr=ocr, vision=ai_assist.vision_config())


def capabilities(scanner):
    """Что умеет сайт: строки для страницы загрузки.

    {"docx": True, "pdf": bool, "photo": текст или ""}.
    """
    try:
        import pdfplumber  # noqa: F401
        pdf = True
    except ImportError:
        pdf = False

    parts = []

    if scanner.vision:
        parts.append(f"ИИ с поддержкой картинок ({scanner.vision.model})")

    if scanner.ocr is not None and scanner.ocr.available:
        try:
            parts.append(f"Tesseract ({scanner.ocr.languages()})")
        except ocr_read.ScanError:
            parts.append("Tesseract (нет нужных языков)")

    return {"docx": True, "pdf": pdf, "photo": ", ".join(parts)}
