"""Sprite sheet'ten animasyonlu GIF.

Codex görsel ucu `output_format: "gif"`i yapısal olarak tanıyor ama hesap yetkisi
olmadan `400 GIF output is not enabled` dönüyor. Bu yüzden model tek bir sprite
sheet çizer; bu modül hücreleri keser, ortak palete indirir ve LZW ile kodlar.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

from openmcp.errors import InvalidInput
from openmcp.images.raster import Image, Palette, crop, decode_png, flatten, shrink, thumbnail

DEFAULT_DELAY_MS = 120
MAX_FRAME_EDGE = 512
_MIN_CODE_SIZE = 8
_WHITE = 236


@dataclass(frozen=True)
class SheetLayout:
    """Kare sayısı → ızgara ve tuval. Tuvaller gpt-image-2 kurallarına uyar
    (16'nın katı, oran ≤ 3:1, 0,65–8,29 MP)."""
    frames: int
    cols: int
    rows: int
    width: int
    height: int

    @property
    def size(self) -> str:
        return f"{self.width}x{self.height}"

    def directive(self) -> str:
        """İstemin sonuna eklenen sprite sheet yönergesi."""
        return (
            f"\n\n[Çıktı biçimi — sprite sheet] Tek bir görsel üret: {self.cols} sütun × "
            f"{self.rows} satır, toplam {self.frames} eşit karelik düzenli bir ızgara. Her hücre "
            "aynı sahnenin animasyon dizisindeki bir sonraki karesini göstersin; kamera, kadraj, "
            "ışık, arka plan, renkler ve ölçek bütün hücrelerde birebir aynı kalsın, yalnızca konu "
            "hareket etsin. Hücreler birbirine tam yapışık olsun: arada boşluk, çizgi, çerçeve, "
            f"gölge bandı, etiket veya yazı olmasın. {self.frames}. kare 1. kareye kesintisiz "
            "bağlanacak şekilde döngüye uysun."
        )


LAYOUTS = {spec[0]: SheetLayout(*spec) for spec in (
    (2, 2, 1, 1280, 640), (4, 2, 2, 1024, 1024), (6, 3, 2, 1536, 1024),
    (8, 4, 2, 2048, 1024), (9, 3, 3, 1536, 1536), (12, 4, 3, 2048, 1536),
    (16, 4, 4, 2048, 2048),
)}


def layout(frames: int) -> SheetLayout:
    try:
        return LAYOUTS[int(frames)]
    except (KeyError, TypeError, ValueError):
        raise InvalidInput(f"Kare sayısı şunlardan biri olmalı: {sorted(LAYOUTS)}") from None


@dataclass(frozen=True)
class Animation:
    gif: bytes
    thumbnail: bytes
    frames: int
    edge: int


# ---------------------------------------------------------------------- hücreler

def _white_margin(cell: Image) -> tuple[int, int, int, int]:
    """Hücre kenarlarındaki beyaz ayırıcı payı (üst, alt, sol, sağ)."""
    r, g, b = cell.planes[:3]
    w, h = cell.width, cell.height
    limit = max(2, min(w, h) // 20)

    def white(i: int) -> bool:
        return r[i] >= _WHITE and g[i] >= _WHITE and b[i] >= _WHITE

    def row(y: int) -> bool:
        return all(white(y * w + x) for x in range(0, w, 3))

    def col(x: int) -> bool:
        return all(white(y * w + x) for y in range(0, h, 3))

    def measure(test, index) -> int:
        n = 0
        while n < limit and test(index(n)):
            n += 1
        return n

    return (measure(row, lambda n: n), measure(row, lambda n: h - 1 - n),
            measure(col, lambda n: n), measure(col, lambda n: w - 1 - n))


def slice_sheet(sheet: Image, cols: int, rows: int) -> list[Image]:
    """Eşit hücrelere böler. Model hücre arasına ince beyaz çizgi çizdiyse bütün
    hücrelerden aynı payı kırpar; kareler eşit boyutta kalır, animasyon zıplamaz."""
    cw, ch = sheet.width // cols, sheet.height // rows
    if cw < 16 or ch < 16:
        raise InvalidInput(f"hücre çok küçük: {cw}×{ch}")
    cells = [crop(sheet, c * cw, r * ch, cw, ch) for r in range(rows) for c in range(cols)]
    margins = [m for m in map(_white_margin, cells) if max(m)]
    if not margins:
        return cells
    top, bottom, left, right = (max(m[i] for m in margins) for i in range(4))
    w, h = cw - left - right, ch - top - bottom
    if w < 16 or h < 16:
        return cells
    return [crop(cell, left, top, w, h) for cell in cells]


# ---------------------------------------------------------------------- LZW

def lzw_encode(indices: bytes, min_code_size: int = _MIN_CODE_SIZE) -> bytes:
    clear, end = 1 << min_code_size, (1 << min_code_size) + 1
    out, acc, nbits = bytearray(), 0, 0
    code_size, next_code, table = min_code_size + 1, end + 1, {}

    def write(code: int) -> None:
        nonlocal acc, nbits
        acc |= code << nbits
        nbits += code_size
        while nbits >= 8:
            out.append(acc & 0xFF)
            acc >>= 8
            nbits -= 8

    write(clear)
    if indices:
        prefix = indices[0]
        for k in indices[1:]:
            key = (prefix << 8) | k
            found = table.get(key)
            if found is not None:
                prefix = found
                continue
            write(prefix)
            if next_code < 4096:
                table[key] = next_code
                next_code += 1
                if next_code > (1 << code_size) and code_size < 12:
                    code_size += 1
            else:
                write(clear)
                table.clear()
                next_code, code_size = end + 1, min_code_size + 1
            prefix = k
        write(prefix)
    write(end)
    if nbits:
        out.append(acc & 0xFF)
    return bytes(out)


def _sub_blocks(data: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(data), 255):
        chunk = data[i:i + 255]
        out += bytes((len(chunk),)) + chunk
    return bytes(out + b"\x00")


def encode_gif(frames: list[bytearray], colors: list[tuple[int, int, int]], width: int,
               height: int, delay_ms: int = DEFAULT_DELAY_MS, loop: int = 0) -> bytes:
    if not frames:
        raise InvalidInput("kare yok")
    table = b"".join(bytes(colors[i]) if i < len(colors) else b"\0\0\0" for i in range(256))
    delay = max(2, min(65535, round(delay_ms / 10)))
    out = bytearray(b"GIF89a" + struct.pack("<HH", width, height) + b"\xF7\x00\x00" + table)
    out += b"\x21\xFF\x0BNETSCAPE2.0\x03\x01" + struct.pack("<H", loop) + b"\x00"
    for indices in frames:
        out += b"\x21\xF9\x04\x04" + struct.pack("<H", delay) + b"\x00\x00"
        out += b"\x2C" + struct.pack("<HHHH", 0, 0, width, height) + b"\x00"
        out += bytes((_MIN_CODE_SIZE,)) + _sub_blocks(lzw_encode(indices))
    return bytes(out + b"\x3B")


def gif_size(head: bytes) -> tuple[int, int] | None:
    if len(head) < 10 or head[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    return struct.unpack("<HH", head[6:10])


# ---------------------------------------------------------------------- dış arayüz

def animate_sheet(sheet_png: bytes, sheet_layout: SheetLayout, *, delay_ms: int = DEFAULT_DELAY_MS,
                  max_edge: int = MAX_FRAME_EDGE, thumb_edge: int = 360) -> Animation:
    sheet = flatten(decode_png(sheet_png))
    cells = [shrink(cell, max_edge) for cell in slice_sheet(sheet, sheet_layout.cols, sheet_layout.rows)]
    palette = Palette(cells, 256, sample_step=2)
    data = encode_gif([palette.index(c) for c in cells], palette.colors,
                      cells[0].width, cells[0].height, delay_ms)
    return Animation(gif=data, thumbnail=thumbnail(cells[0], thumb_edge),
                     frames=len(cells), edge=cells[0].width)
