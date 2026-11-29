"""Görsel üretim kullanım senaryoları: doğrulama → referans çözme → üretim → galeriye kayıt.

Web arayüzü, MCP araçları ve CLI aynı `ImageService.produce()` yolunu kullanır.
"""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from openmcp.config import DEFAULT_IMAGE_MODEL
from openmcp.errors import InvalidInput
from openmcp.images import gif
from openmcp.images.client import ImageClient, ImageRequest, Reference
from openmcp.images.gallery import Gallery
from openmcp.util.media import decode_data_url, image_mime, is_data_url

QUALITIES = ("low", "medium", "high", "auto")
FORMATS = ("png", "jpeg", "webp", "gif")
BACKGROUNDS = ("opaque", "transparent", "auto")
MAX_PROMPT = 32_000
MAX_VARIANTS = 4
# Uç 17 referansı da kabul ediyor; 16'da süre ~1 dk, 24'te 10 dk'yı aşıyor (ölçüldü).
MAX_REFERENCES = 16
MAX_REFERENCE_BYTES = 64 * 1024 * 1024
_SIZE = re.compile(r"[1-9]\d{1,3}x[1-9]\d{1,3}")


@dataclass
class ImageSpec:
    prompt: str
    size: str = "auto"
    quality: str = "auto"
    format: str = "png"
    background: str = "opaque"
    n: int = 1
    compression: int | None = None
    frames: int = 9
    frame_delay: int = gif.DEFAULT_DELAY_MS
    references: list[Reference] = field(default_factory=list)
    account: str | None = None

    @property
    def is_gif(self) -> bool:
        return self.format == "gif"


def _int(value, default: int, message: str) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        raise InvalidInput(message) from None


class ReferenceResolver:
    """Referansları çözer: galeri adı, data URL ya da (yerel kullanım için) mutlak dosya yolu."""

    def __init__(self, gallery: Gallery, *, allow_paths: bool):
        self._gallery = gallery
        self._allow_paths = allow_paths

    def resolve(self, items) -> list[Reference]:
        if items in (None, ""):
            return []
        if not isinstance(items, list):
            raise InvalidInput("`references` liste olmalı")
        if len(items) > MAX_REFERENCES:
            raise InvalidInput(f"En fazla {MAX_REFERENCES} referans görsel eklenebilir")
        refs = [self._one(item) for item in items]
        if sum(len(r.data) for r in refs) > MAX_REFERENCE_BYTES:
            raise InvalidInput("Referanslar toplamda 64 MB'ı aşıyor")
        return refs

    def _one(self, item) -> Reference:
        if isinstance(item, Reference):
            return item
        if not isinstance(item, str) or not item.strip():
            raise InvalidInput("Geçersiz referans")
        if is_data_url(item):
            data, _ = decode_data_url(item)
            return Reference(data, image_mime(data), "yükleme")
        path = self._gallery.path(item)
        if path is None and self._allow_paths:
            candidate = Path(item).expanduser()
            path = candidate if candidate.is_absolute() and candidate.is_file() else None
        if path is None:
            raise InvalidInput(f"Referans bulunamadı: {item}")
        data = path.read_bytes()
        return Reference(data, image_mime(data), path.name)


class ImageService:
    def __init__(self, client: ImageClient, gallery: Gallery, *, allow_paths: bool = False):
        self._client = client
        self.gallery = gallery
        self._references = ReferenceResolver(gallery, allow_paths=allow_paths)

    def build_spec(self, body: dict) -> ImageSpec:
        """İstemci gövdesini doğrular. Hata → InvalidInput."""
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            raise InvalidInput("İstem boş olamaz")
        if len(prompt) > MAX_PROMPT:
            raise InvalidInput(f"İstem çok uzun (en fazla {MAX_PROMPT} karakter)")
        spec = ImageSpec(
            prompt=prompt,
            size=str(body.get("size") or "auto"),
            quality=str(body.get("quality") or "auto"),
            format=str(body.get("format") or body.get("output_format") or "png"),
            background=str(body.get("background") or "opaque"),
            n=max(1, min(MAX_VARIANTS, _int(body.get("n"), 1, "Geçersiz adet"))),
            compression=(_int(body.get("compression"), 0, "Geçersiz sıkıştırma")
                         if body.get("compression") not in (None, "") else None),
            frames=_int(body.get("frames"), 9, "Geçersiz kare sayısı"),
            frame_delay=max(20, min(2000, _int(body.get("frame_delay"),
                                                gif.DEFAULT_DELAY_MS, "Geçersiz kare süresi"))),
            references=self._references.resolve(body.get("references")),
            account=(str(body.get("account") or "").strip() or None),
        )
        if spec.size != "auto" and not _SIZE.fullmatch(spec.size):
            raise InvalidInput(f"Geçersiz boyut: {spec.size} (auto ya da GENxYUK)")
        for value, allowed, label in ((spec.quality, QUALITIES, "kalite"),
                                      (spec.format, FORMATS, "biçim"),
                                      (spec.background, BACKGROUNDS, "arka plan")):
            if value not in allowed:
                raise InvalidInput(f"Geçersiz {label}: {value} ({', '.join(allowed)})")
        if spec.is_gif:
            gif.layout(spec.frames)
        return spec

    def produce(self, spec: ImageSpec) -> dict:
        """Üretir, galeriye kaydeder → {files: [{name, bytes}], seconds}."""
        started = time.time()
        sheet_layout = gif.layout(spec.frames) if spec.is_gif else None
        request = ImageRequest(
            prompt=spec.prompt + (sheet_layout.directive() if sheet_layout else ""),
            references=spec.references,
            size=sheet_layout.size if sheet_layout else spec.size,
            quality=spec.quality, background=spec.background,
            output_format="png" if sheet_layout else spec.format,
            output_compression=spec.compression,
        )
        # Uç `n`i yok sayıp tek görsel döndürüyor; varyasyonlar paralel ayrı isteklerdir.
        with ThreadPoolExecutor(max_workers=spec.n) as pool:
            batches = list(pool.map(lambda _: self._client.create(request, account=spec.account),
                                    range(spec.n)))
        images = [image for batch in batches for image in batch]
        seconds = round(time.time() - started, 1)

        base_meta = {"size": request.size, "quality": spec.quality, "format": spec.format,
                     "model": DEFAULT_IMAGE_MODEL, "seconds": seconds,
                     "references": [r.label for r in spec.references]}
        files = []
        for i, data in enumerate(images):
            index = i if len(images) > 1 else None
            if sheet_layout:
                anim = gif.animate_sheet(data, sheet_layout, delay_ms=spec.frame_delay)
                meta = {**base_meta, "frames": anim.frames, "edge": anim.edge,
                        "frame_delay": spec.frame_delay, "size": f"{anim.edge}x{anim.edge}"}
                name = self.gallery.save(anim.gif, prompt=spec.prompt, suffix="gif", meta=meta,
                                         thumb=anim.thumbnail, index=index)
                files.append({"name": name, "bytes": len(anim.gif)})
            else:
                name = self.gallery.save(data, prompt=spec.prompt, suffix=spec.format,
                                         meta=base_meta, index=index)
                files.append({"name": name, "bytes": len(data)})
        return {"files": files, "seconds": seconds}
