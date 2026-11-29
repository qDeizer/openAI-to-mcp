"""Saf standart kütüphane raster işlemleri: PNG çözme/yazma, küçültme, palet üretimi.

Görsel, kanal başına bir `bytearray` olan düzlemlerle temsil edilir:
`Image(width, height, planes)`; planes = [R, G, B] ya da [R, G, B, A].
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

PNG_SIG = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}  # gri, RGB, palet, gri+alfa, RGBA


@dataclass
class Image:
    width: int
    height: int
    planes: list[bytearray]

    @property
    def has_alpha(self) -> bool:
        return len(self.planes) > 3


# ---------------------------------------------------------------------- PNG çözme

def _unfilter(raw: bytes, width: int, height: int, bpp: int) -> bytearray:
    stride = width * bpp
    out = bytearray(stride * height)
    prev = bytearray(stride)
    pos = 0
    for y in range(height):
        ftype = raw[pos]
        line = bytearray(raw[pos + 1:pos + 1 + stride])
        pos += 1 + stride
        if ftype == 1:      # Sub
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif ftype == 2:    # Up
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:    # Average
            for i in range(bpp):
                line[i] = (line[i] + (prev[i] >> 1)) & 0xFF
            for i in range(bpp, stride):
                line[i] = (line[i] + ((line[i - bpp] + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:    # Paeth — sıcak döngü: ilk piksel ayrı, dalsız kıyas
            for i in range(bpp):
                line[i] = (line[i] + prev[i]) & 0xFF
            for i in range(bpp, stride):
                a, b, c = line[i - bpp], prev[i], prev[i - bpp]
                pa, pb, pc = b - c, a - c, a + b - c - c
                pa, pb, pc = (pa if pa >= 0 else -pa), (pb if pb >= 0 else -pb), (pc if pc >= 0 else -pc)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 0xFF
        elif ftype != 0:
            raise ValueError(f"bilinmeyen PNG filtresi: {ftype}")
        out[y * stride:(y + 1) * stride] = line
        prev = line
    return out


def decode_png(data: bytes) -> Image:
    """8 bit, geçmeli olmayan PNG'yi çözer."""
    if not data.startswith(PNG_SIG):
        raise ValueError("PNG imzası yok")
    pos, header, palette, trns, idat = 8, None, None, None, bytearray()
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        tag, chunk = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", chunk)
        elif tag == b"PLTE":
            palette = chunk
        elif tag == b"tRNS":
            trns = chunk
        elif tag == b"IDAT":
            idat += chunk
        elif tag == b"IEND":
            break
    if header is None:
        raise ValueError("IHDR yok")
    width, height, depth, ctype, _, _, interlace = header
    if depth != 8 or interlace or ctype not in _CHANNELS:
        raise ValueError(f"desteklenmeyen PNG (derinlik={depth}, tür={ctype}, geçmeli={interlace})")

    raw = zlib.decompress(bytes(idat))
    if ctype == 3:
        if palette is None:
            raise ValueError("palet yok")
        idx = _unfilter(raw, width, height, 1)
        planes = [bytearray(palette[v * 3 + c] for v in idx) for c in range(3)]
        if trns:
            planes.append(bytearray(trns[v] if v < len(trns) else 255 for v in idx))
        return Image(width, height, planes)

    channels = _CHANNELS[ctype]
    flat = _unfilter(raw, width, height, channels)
    if channels == 1:
        return Image(width, height, [flat, bytearray(flat), bytearray(flat)])
    if channels == 2:
        grey = bytearray(flat[0::2])
        return Image(width, height, [grey, bytearray(grey), bytearray(grey), bytearray(flat[1::2])])
    return Image(width, height, [bytearray(flat[c::channels]) for c in range(channels)])


def png_size(head: bytes) -> tuple[int, int] | None:
    """Yalnızca IHDR'dan boyut; tam çözme yapmaz."""
    if not head.startswith(PNG_SIG) or len(head) < 24:
        return None
    return struct.unpack(">II", head[16:24])


# ---------------------------------------------------------------------- dönüşümler

def flatten(image: Image, background: int = 255) -> Image:
    """Alfa kanalını düz renk zemine bindirir; RGB görsel döndürür."""
    if not image.has_alpha:
        return image
    r, g, b, a = image.planes
    out = [bytearray(len(a)) for _ in range(3)]
    for i, alpha in enumerate(a):
        inv = (255 - alpha) * background
        out[0][i] = (r[i] * alpha + inv) // 255
        out[1][i] = (g[i] * alpha + inv) // 255
        out[2][i] = (b[i] * alpha + inv) // 255
    return Image(image.width, image.height, out)


def crop(image: Image, x0: int, y0: int, width: int, height: int) -> Image:
    planes = []
    for plane in image.planes:
        cell = bytearray(width * height)
        for y in range(height):
            src = (y0 + y) * image.width + x0
            cell[y * width:(y + 1) * width] = plane[src:src + width]
        planes.append(cell)
    return Image(width, height, planes)


def _bounds(src: int, dst: int) -> list[tuple[int, int]]:
    return [(i * src // dst, max(i * src // dst + 1, (i + 1) * src // dst)) for i in range(dst)]


def shrink(image: Image, max_edge: int) -> Image:
    """Alan ortalamasıyla en uzun kenarı `max_edge`e küçültür; büyütmez."""
    longest = max(image.width, image.height)
    if longest <= max_edge:
        return image
    factor = longest / max_edge
    ow, oh = max(1, round(image.width / factor)), max(1, round(image.height / factor))
    hb, vb = _bounds(image.width, ow), _bounds(image.height, oh)
    planes = []
    for plane in image.planes:
        tmp = bytearray(ow * image.height)
        for y in range(image.height):
            row = plane[y * image.width:(y + 1) * image.width]
            for ox, (a, b) in enumerate(hb):
                tmp[y * ow + ox] = sum(row[a:b]) // (b - a)
        out = bytearray(ow * oh)
        for oy, (a, b) in enumerate(vb):
            acc = list(tmp[a * ow:(a + 1) * ow])
            for sy in range(a + 1, b):
                seg = tmp[sy * ow:(sy + 1) * ow]
                for i in range(ow):
                    acc[i] += seg[i]
            n = b - a
            for i in range(ow):
                out[oy * ow + i] = acc[i] // n
        planes.append(out)
    return Image(ow, oh, planes)


# ---------------------------------------------------------------------- palet

def _key(r: int, g: int, b: int) -> int:
    return ((r >> 3) << 10) | ((g >> 3) << 5) | (b >> 3)


def _median_cut(buckets: list[list[int]], size: int) -> list[tuple[int, int, int]]:
    """Ağırlıklı medyan kesme; kova = [adet, toplam_r, toplam_g, toplam_b]."""
    def spread(box, ch):
        values = [b[ch + 1] / b[0] for b in box]
        return max(values) - min(values)

    boxes = [buckets]
    while len(boxes) < size:
        splittable = [(max(spread(box, ch) for ch in range(3)) * len(box) ** 0.5, i)
                      for i, box in enumerate(boxes) if len(box) >= 2]
        if not splittable:
            break
        box = boxes.pop(max(splittable)[1])
        channel = max(range(3), key=lambda ch: spread(box, ch))
        box.sort(key=lambda b: b[channel + 1] / b[0])
        total, acc, split = sum(b[0] for b in box), 0, 1
        for k, bucket in enumerate(box):
            acc += bucket[0]
            if acc * 2 >= total:
                split = min(max(k + 1, 1), len(box) - 1)
                break
        boxes += [box[:split], box[split:]]

    colors = []
    for box in boxes:
        count = sum(b[0] for b in box)
        if count:
            colors.append(tuple(sum(b[c] for b in box) // count for c in (1, 2, 3)))
    return colors


class Palette:
    """Bir ya da daha çok görselden ortak palet ve 15 bit kova → dizin tablosu."""

    def __init__(self, images: list[Image], size: int = 256, sample_step: int = 1):
        hist: dict[int, list[int]] = {}
        for image in images:
            r, g, b = image.planes[:3]
            for i in range(0, image.width * image.height, sample_step):
                key = _key(r[i], g[i], b[i])
                entry = hist.get(key)
                if entry is None:
                    hist[key] = [1, r[i], g[i], b[i]]
                else:
                    entry[0] += 1
                    entry[1] += r[i]
                    entry[2] += g[i]
                    entry[3] += b[i]
        self.colors = _median_cut(list(hist.values()), size)
        self._lut = {key: self._nearest(key) for key in hist}

    def _nearest(self, key: int) -> int:
        pr, pg, pb = ((key >> 10) & 31) * 8 + 4, ((key >> 5) & 31) * 8 + 4, (key & 31) * 8 + 4
        return min(range(len(self.colors)),
                   key=lambda j: (pr - self.colors[j][0]) ** 2 + (pg - self.colors[j][1]) ** 2
                   + (pb - self.colors[j][2]) ** 2)

    def index(self, image: Image) -> bytearray:
        r, g, b = image.planes[:3]
        lut, out = self._lut, bytearray(image.width * image.height)
        for i in range(len(out)):
            key = _key(r[i], g[i], b[i])
            value = lut.get(key)
            if value is None:
                value = lut[key] = self._nearest(key)
            out[i] = value
        return out


# ---------------------------------------------------------------------- PNG yazma

def _chunk(tag: bytes, payload: bytes) -> bytes:
    return (struct.pack(">I", len(payload)) + tag + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))


def encode_indexed_png(width: int, height: int, indices: bytearray,
                       colors: list[tuple[int, int, int]]) -> bytes:
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw += indices[y * width:(y + 1) * width]
    palette = b"".join(bytes(c) for c in colors)
    return (PNG_SIG + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 3, 0, 0, 0))
            + _chunk(b"PLTE", palette) + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + _chunk(b"IEND", b""))


def thumbnail(image: Image, max_edge: int = 360, colors: int = 192) -> bytes:
    """Küçük resim: zemine bindir, küçült, palete indir, paletli PNG olarak kodla."""
    small = shrink(flatten(image), max_edge)
    palette = Palette([small], colors)
    return encode_indexed_png(small.width, small.height, palette.index(small), palette.colors)
