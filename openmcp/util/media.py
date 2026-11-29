"""Medya türü tespiti ve data URL işlemleri."""
from __future__ import annotations

import base64
import binascii
import re

from openmcp.errors import InvalidInput

_DATA_URL = re.compile(r"^data:([\w/+.-]+)?(;[\w=-]+)*;base64,(.*)$", re.S)

_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def image_mime(data: bytes) -> str:
    """Görselin MIME türünü ilk baytlardan belirler (bildirilen türe güvenilmez)."""
    for signature, mime in _SIGNATURES:
        if data.startswith(signature):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise InvalidInput("Desteklenmeyen görsel biçimi (PNG/JPEG/WEBP/GIF olmalı)")


def is_data_url(value: str) -> bool:
    return value.startswith("data:")


def decode_data_url(value: str) -> tuple[bytes, str]:
    """`data:<mime>;base64,<veri>` → (baytlar, bildirilen MIME)."""
    match = _DATA_URL.match(value.strip())
    if not match:
        raise InvalidInput("Geçersiz data URL")
    try:
        data = base64.b64decode(re.sub(r"\s+", "", match.group(3)), validate=True)
    except (binascii.Error, ValueError):
        raise InvalidInput("data URL base64 çözülemedi") from None
    return data, match.group(1) or "application/octet-stream"


def encode_data_url(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"
