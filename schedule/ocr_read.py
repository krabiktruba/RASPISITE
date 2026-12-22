"""Распознавание таблиц на фотографиях и сканах (раунд 80).

Используется программа Tesseract OCR (бесплатная, работает на этом же
компьютере, в интернет ничего не уходит). Python-библиотека для неё не
нужна: программа запускается обычной командой (subprocess), без оболочки,
с ограничением по времени. Pillow (если установлен) только выпрямляет и
увеличивает картинку; без него Tesseract читает файл как есть.

Tesseract отдаёт слова с координатами, а таблицу из них собирает
layout_rows: слова склеиваются в строки по высоте, в ячейки — по
небольшим промежуткам, а столбцы находятся по тому, что ячейки разных
строк стоят друг под другом. Результат — всегда лишь предположение:
в предпросмотре человек видит и правит, что получилось.

Модуль не зависит от Django.
"""

import io
import os
import shutil
import statistics
import subprocess
import tempfile

try:  # Pillow необязателен
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover - зависит от окружения
    Image = None
    ImageOps = None

MAX_PIXELS = 60_000_000
TARGET_WIDTH = 2000          # узкие снимки увеличиваются до такой ширины
MAX_WIDTH = 4200             # слишком большие уменьшаются
DEFAULT_LANGS = "rus+eng"
DEFAULT_TIMEOUT = 90
DOUBTFUL_CONFIDENCE = 60

_MAGIC = (
    (b"\x89PNG", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"II*\x00", "image/tiff"),
    (b"MM\x00*", "image/tiff"),
    (b"BM", "image/bmp"),
)


class ScanError(Exception):
    """Картинку или программу распознавания использовать нельзя (текст
    понятен человеку)."""


def image_kind(raw):
    """MIME-тип по началу файла или None, если это не картинка."""
    head = raw[:16]

    for magic, mime in _MAGIC:
        if head.startswith(magic):
            return mime

    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"

    return None


def is_heic(raw):
    return raw[4:8] == b"ftyp" and raw[8:12] in (
        b"heic", b"heix", b"hevc", b"mif1", b"msf1",
    )


def prepare_image(raw):
    """Картинка для распознавания: (PNG-байты или исходные, MIME).

    С Pillow: поворот по метаданным, оттенки серого, подбор размера,
    контраст. Слишком большие снимки отвергаются.
    """
    kind = image_kind(raw)

    if kind is None:
        if is_heic(raw):
            raise ScanError(
                "формат HEIC не читается: сохраните фото как JPG "
                "(на iPhone: «Настройки → Камера → Форматы → Наиболее совместимый»)"
            )

        raise ScanError("это не картинка (нужны JPG, PNG, TIFF, BMP или WEBP)")

    if Image is None:
        if kind == "image/webp":
            raise ScanError("для WEBP нужен пакет Pillow (pip install Pillow)")

        return raw, kind

    try:
        image = Image.open(io.BytesIO(raw))
        width, height = image.size

        if width * height > MAX_PIXELS:
            raise ScanError("картинка слишком большая: уменьшите снимок")

        image = ImageOps.exif_transpose(image)
        image.load()
    except ScanError:
        raise
    except (OSError, ValueError, Image.DecompressionBombError):
        raise ScanError("картинка повреждена") from None

    image = image.convert("L")
    width, height = image.size

    if width < TARGET_WIDTH:
        scale = TARGET_WIDTH / width
        image = image.resize(
            (TARGET_WIDTH, max(1, round(height * scale))), Image.LANCZOS
        )
    elif width > MAX_WIDTH:
        scale = MAX_WIDTH / width
        image = image.resize(
            (MAX_WIDTH, max(1, round(height * scale))), Image.LANCZOS
        )

    image = ImageOps.autocontrast(image, cutoff=1)
    out = io.BytesIO()
    image.save(out, format="PNG")

    return out.getvalue(), "image/png"


# ---------------------------------------------------------------------------
# Tesseract
# ---------------------------------------------------------------------------

def find_command(command=""):
    """Путь к tesseract или None."""
    command = (command or "tesseract").strip()

    if os.path.sep in command or (os.path.altsep and os.path.altsep in command):
        return command if os.path.isfile(command) else None

    return shutil.which(command)


def _run(args, timeout):
    try:
        return subprocess.run(  # команда без оболочки, пути свои
            args, capture_output=True, timeout=timeout, check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        raise ScanError(
            "распознавание заняло слишком много времени: уменьшите снимок "
            "или разбейте на части"
        ) from None
    except OSError:
        raise ScanError("не удалось запустить Tesseract") from None


def installed_languages(command, timeout=20):
    """Языки, для которых у Tesseract есть данные."""
    result = _run([command, "--list-langs"], timeout)
    lines = result.stdout.decode("utf-8", "replace").splitlines()

    return {line.strip() for line in lines[1:] if line.strip()}


def choose_languages(wanted, installed):
    """«rus+eng» -> то, что установлено («eng»); ScanError, если ничего."""
    chosen = [name for name in wanted.split("+") if name in installed]

    if not chosen:
        raise ScanError(
            "для Tesseract не установлены нужные языки "
            f"({wanted.replace('+', ', ')}); поставьте русский: "
            "Linux — пакет tesseract-ocr-rus, Windows — отметьте Russian "
            "при установке"
        )

    if "rus" in wanted.split("+") and "rus" not in chosen:
        raise ScanError(
            "не установлен русский язык Tesseract: Linux — пакет "
            "tesseract-ocr-rus, Windows — отметьте Russian при установке"
        )

    return "+".join(chosen)


def run_tesseract(png, command, langs, timeout=DEFAULT_TIMEOUT):
    """Слова с координатами: [{left, top, width, height, conf, text}]."""
    with tempfile.TemporaryDirectory(prefix="ocr-") as folder:
        path = os.path.join(folder, "page.png")

        with open(path, "wb") as handle:
            handle.write(png)

        result = _run(
            [command, path, "stdout", "-l", langs, "--psm", "6", "tsv"],
            timeout,
        )

    if result.returncode != 0:
        raise ScanError("Tesseract не смог прочитать картинку")

    return parse_tsv(result.stdout.decode("utf-8", "replace"))


def parse_tsv(text):
    lines = text.splitlines()
    words = []

    for line in lines[1:]:
        parts = line.split("\t")

        if len(parts) < 12 or parts[0] != "5":
            continue

        word = parts[11].strip()

        if not word:
            continue

        try:
            words.append({
                "left": int(parts[6]), "top": int(parts[7]),
                "width": int(parts[8]), "height": int(parts[9]),
                "conf": float(parts[10]), "text": word,
            })
        except ValueError:
            continue

    return words


# ---------------------------------------------------------------------------
# Из слов в таблицу
# ---------------------------------------------------------------------------

LINE_TOLERANCE = 0.6      # доля высоты слова: допустимый разброс по вертикали
CELL_GAP = 1.2            # доля высоты слова: больше — уже другая ячейка
COLUMN_MARGIN = 0.3       # доля высоты слова: ячейки ближе — один столбец
WIDE_CELL_SHARE = 0.5     # ячейка шире — заголовок над таблицей, не столбец


def _lines(words, height):
    ordered = sorted(words, key=lambda w: (w["top"] + w["height"] / 2, w["left"]))
    lines = []

    for word in ordered:
        center = word["top"] + word["height"] / 2

        if lines and abs(center - lines[-1]["center"]) <= height * LINE_TOLERANCE:
            line = lines[-1]
            line["words"].append(word)
            line["center"] = statistics.fmean(
                w["top"] + w["height"] / 2 for w in line["words"]
            )
        else:
            lines.append({"center": center, "words": [word]})

    return lines


def _cells(line, height):
    cells = []

    for word in sorted(line["words"], key=lambda w: w["left"]):
        right = word["left"] + word["width"]

        if cells and word["left"] - cells[-1]["right"] <= height * CELL_GAP:
            cell = cells[-1]
            cell["text"] += " " + word["text"]
            cell["right"] = max(cell["right"], right)
            cell["conf"] = min(cell["conf"], word["conf"])
        else:
            cells.append({
                "left": word["left"], "right": right,
                "text": word["text"], "conf": word["conf"],
            })

    return cells


def _columns(all_cells, height, total_width):
    """Границы столбцов: объединение пересекающихся отрезков ячеек."""
    spans = sorted(
        (cell["left"], cell["right"]) for cell in all_cells
        if cell["right"] - cell["left"] <= total_width * WIDE_CELL_SHARE
        or len(all_cells) < 4
    )
    margin = height * COLUMN_MARGIN
    merged = []

    for left, right in spans:
        if merged and left <= merged[-1][1] + margin:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])

    return merged


def layout_rows(words):
    """(строки, число сомнительных слов) из слов, найденных Tesseract."""
    if not words:
        return [], 0

    height = statistics.median(word["height"] for word in words) or 1
    lines = [_cells(line, height) for line in _lines(words, height)]
    flat = [cell for line in lines for cell in line]
    low = min(word["left"] for word in words)
    high = max(word["left"] + word["width"] for word in words)
    columns = _columns(flat, height, high - low)

    if not columns:
        return [], 0

    rows = []
    doubtful = 0

    for line in lines:
        row = [""] * len(columns)

        for cell in line:
            center = (cell["left"] + cell["right"]) / 2
            index = min(
                range(len(columns)),
                key=lambda i: 0 if columns[i][0] <= center <= columns[i][1]
                else min(abs(center - columns[i][0]), abs(center - columns[i][1])),
            )
            row[index] = (row[index] + " " + cell["text"]).strip()

        rows.append(row)

    for word in words:
        if word["conf"] < DOUBTFUL_CONFIDENCE:
            doubtful += 1

    return rows, doubtful


class Ocr:
    """Tesseract с настройками сайта."""

    def __init__(self, command="", langs=DEFAULT_LANGS, timeout=DEFAULT_TIMEOUT):
        self.path = find_command(command)
        self.wanted = langs or DEFAULT_LANGS
        self.timeout = timeout
        self._langs = None

    @property
    def available(self):
        return self.path is not None

    def languages(self):
        if self._langs is None:
            self._langs = choose_languages(
                self.wanted, installed_languages(self.path)
            )

        return self._langs

    def read(self, raw):
        """(строки, число сомнительных слов) для картинки в байтах."""
        if not self.available:
            raise ScanError(
                "Tesseract не установлен, а он нужен для чтения фото и "
                "сканов (Linux: tesseract-ocr, tesseract-ocr-rus; Windows: "
                "установщик UB-Mannheim; путь можно задать в OCR_TESSERACT_CMD)"
            )

        png, _mime = prepare_image(raw)
        words = run_tesseract(png, self.path, self.languages(), self.timeout)

        return layout_rows(words)
