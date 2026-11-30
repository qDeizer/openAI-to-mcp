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


def content_part(source: str, *, allow_paths: bool = False) -> dict:
    """Ek → Responses içerik parçası: görsel `input_image`, diğerleri `input_file`.

    Kabul: http(s) URL, data URL, (izin varsa) yerel dosya yolu."""
    import mimetypes
    from pathlib import Path
    source = (source or "").strip()
    if source.startswith(("http://", "https://")):
        mime = mimetypes.guess_type(source.split("?")[0])[0] or ""
        if mime.startswith("image/") or not mime:
            return {"type": "input_image", "image_url": source}
        return {"type": "input_file", "file_url": source}
    if is_data_url(source):
        data, mime = decode_data_url(source)
        name = "document"
    else:
        path = Path(source).expanduser()
        if not (allow_paths and path.is_absolute() and path.is_file()):
            raise InvalidInput(f"Ek bulunamadı ya da yerel yol kapalı: {source[:120]}")
        data, name = path.read_bytes(), path.name
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    if mime.startswith("image/"):
        return {"type": "input_image", "image_url": encode_data_url(data, image_mime(data))}
    if "." not in name:
        name += mimetypes.guess_extension(mime) or ".bin"
    return {"type": "input_file", "filename": name, "file_data": encode_data_url(data, mime)}
