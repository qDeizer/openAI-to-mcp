"""Testler için ortak yardımcılar: sahte JWT, sentetik PNG, GIF çözücü."""
from __future__ import annotations

import base64
import json
import struct
import time
import zlib

from openmcp.images.raster import PNG_SIG


def fake_jwt(**claims) -> str:
    def part(obj) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()
    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


def token(expires_in: int = 3600, email: str = "a@b.c", plan: str = "plus", account: str = "acc-1234") -> str:
    return fake_jwt(exp=int(time.time()) + expires_in,
                    **{"https://api.openai.com/profile": {"email": email},
                       "https://api.openai.com/auth": {"chatgpt_plan_type": plan,
                                                       "chatgpt_account_id": account}})


def rgb_png(width: int, height: int, pixel) -> bytes:
    """`pixel(x, y) -> (r, g, b)` ile RGB PNG (filtre 0)."""
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw += bytes(pixel(x, y))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    return (PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


def lzw_decode(data: bytes, min_code_size: int = 8) -> bytes:
    """GIF LZW çözücü — kodlayıcıyı doğrulamak için."""
    clear, end = 1 << min_code_size, (1 << min_code_size) + 1
    pos, acc, nbits, size = 0, 0, 0, min_code_size + 1
    table, prev, out = None, None, bytearray()

    def reset():
        return {i: bytes([i]) for i in range(clear)}
    table = reset()
    while True:
        while nbits < size:
            acc |= data[pos] << nbits
            pos += 1
            nbits += 8
        code = acc & ((1 << size) - 1)
        acc >>= size
        nbits -= size
        if code == clear:
            table, size, prev = reset(), min_code_size + 1, None
            continue
        if code == end:
            return bytes(out)
        if code in table:
            entry = table[code]
        elif prev is not None and code == len(table) + 2:
            entry = prev + prev[:1]
        else:
            raise ValueError(f"geçersiz kod {code}")
        out += entry
        if prev is not None:
            table[len(table) + 2] = prev + entry[:1]
            if len(table) + 2 == (1 << size) and size < 12:
                size += 1
        prev = entry


def gif_frames(data: bytes) -> list[bytes]:
    """Animasyonlu GIF'in kare dizinlerini çözer (yalnızca bizim kodladığımız yapı)."""
    assert data[:6] == b"GIF89a"
    pos = 13 + 3 * 256
    frames = []
    while data[pos] != 0x3B:
        if data[pos] == 0x21:
            pos += 2
            while data[pos]:
                pos += data[pos] + 1
            pos += 1
        elif data[pos] == 0x2C:
            pos += 10
            code_size = data[pos]
            pos += 1
            blob = bytearray()
            while data[pos]:
                blob += data[pos + 1:pos + 1 + data[pos]]
                pos += data[pos] + 1
            pos += 1
            frames.append(lzw_decode(bytes(blob), code_size))
        else:
            raise ValueError("beklenmeyen blok")
    return frames
