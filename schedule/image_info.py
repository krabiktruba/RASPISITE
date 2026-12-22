"""Определение типа и размера картинки по её байтам (раунд 76).

Pillow в проекте нет, поэтому читаются только заголовки PNG, JPEG и GIF.
Тип картинки определяется по содержимому, а не по имени файла или по тому,
что прислал браузер: так в базу не попадёт ничего, кроме трёх безопасных
форматов (SVG и другие исключены намеренно).
"""

import struct

PNG, JPEG, GIF = "image/png", "image/jpeg", "image/gif"
EXTENSIONS = {PNG: "png", JPEG: "jpeg", GIF: "gif"}
MAX_SIDE = 20000


def _png(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])

        return PNG, width, height

    return None


def _gif(data):
    if data[:6] in (b"GIF87a", b"GIF89a"):
        width, height = struct.unpack("<HH", data[6:10])

        return GIF, width, height

    return None


def _jpeg(data):
    if data[:2] != b"\xff\xd8":
        return None

    index = 2
    size = len(data)

    while index + 9 < size:
        if data[index] != 0xFF:
            index += 1

            continue

        marker = data[index + 1]

        if marker == 0xFF:
            index += 1

            continue

        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            index += 2

            continue

        length = struct.unpack(">H", data[index + 2:index + 4])[0]

        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[index + 5:index + 9])

            return JPEG, width, height

        index += 2 + length

    return None


def sniff_image(data):
    """(тип, ширина, высота) или None, если это не PNG, JPEG и не GIF."""
    data = bytes(data or b"")

    for reader in (_png, _jpeg, _gif):
        try:
            found = reader(data)
        except struct.error:
            found = None

        if found and 0 < found[1] <= MAX_SIDE and 0 < found[2] <= MAX_SIDE:
            return found

    return None
