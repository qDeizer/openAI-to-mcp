"""Galeri deposu: görseller `out/`, meta `out/.meta/<ad>.json`, küçük resimler `out/.thumbs/<ad>.png`."""
from __future__ import annotations

import re
import secrets
import threading
import time
import urllib.parse
from pathlib import Path

from openmcp.images.gif import gif_size
from openmcp.images.raster import decode_png, png_size, thumbnail
from openmcp.util.files import read_json, write_json

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
THUMB_EDGE = 360


def slug(text: str, limit: int = 40) -> str:
    text = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return text[:limit].strip("-") or "gorsel"


class Gallery:
    def __init__(self, root: Path):
        self.root = root
        self._thumbs = root / ".thumbs"
        self._meta = root / ".meta"
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    # ------------------------------------------------------------------ adlar ve yollar
    def path(self, name: str) -> Path | None:
        """Galerideki görselin yolu; ad geçersizse ya da dosya yoksa None (yol kaçışı engellenir)."""
        name = urllib.parse.unquote(name or "")
        if (not name or name.startswith(".") or name != Path(name).name
                or Path(name).suffix.lower() not in IMAGE_SUFFIXES):
            return None
        target = self.root / name
        return target if target.is_file() else None

    def _thumb_path(self, name: str) -> Path:
        return self._thumbs / f"{name}.png"

    def _meta_path(self, name: str) -> Path:
        return self._meta / f"{name}.json"

    # ------------------------------------------------------------------ yazma
    def save(self, data: bytes, *, prompt: str, suffix: str, meta: dict,
             thumb: bytes | None = None, index: int | None = None) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        stem = f"{time.strftime('%Y%m%d-%H%M%S')}-{slug(prompt)}"
        if index is not None:
            stem += f"-{index + 1}"
        name = f"{stem}.{suffix}"
        while (self.root / name).exists():
            name = f"{stem}-{secrets.token_hex(2)}.{suffix}"
        (self.root / name).write_bytes(data)
        write_json(self._meta_path(name), {**meta, "prompt": prompt,
                                           "created": int(time.time() * 1000)}, indent=None)
        if thumb is not None:
            self._thumbs.mkdir(parents=True, exist_ok=True)
            self._thumb_path(name).write_bytes(thumb)
        elif suffix == "png":
            self.thumbnail(name)
        return name

    def delete(self, name: str) -> bool:
        target = self.path(name)
        if target is None:
            return False
        for extra in (self._thumb_path(target.name), self._meta_path(target.name)):
            extra.unlink(missing_ok=True)
        target.unlink()
        return True

    # ------------------------------------------------------------------ okuma
    def meta(self, name: str) -> dict:
        return read_json(self._meta_path(name), {}) or {}

    def thumbnail(self, name: str) -> Path | None:
        """Küçük resim yolu; PNG için yoksa üretir. Diğer biçimlerde tam görsel döner."""
        src = self.path(name)
        if src is None:
            return None
        dst = self._thumb_path(src.name)
        if self._thumb_current(src, dst):
            return dst
        if src.suffix.lower() != ".png":
            return dst if dst.is_file() else src
        with self._lock_for(src.name):
            if not self._thumb_current(src, dst):
                try:
                    data = thumbnail(decode_png(src.read_bytes()), THUMB_EDGE)
                except (ValueError, OSError):
                    return src
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
        return dst

    def prefetch_thumbnails(self) -> None:
        for path in self._files():
            if path.suffix.lower() == ".png":
                self.thumbnail(path.name)

    def items(self, limit: int = 200, query: str = "") -> list[dict]:
        query = query.strip().lower()
        out = []
        for path in self._files():
            meta = self.meta(path.name)
            prompt = meta.get("prompt", "")
            if query and query not in prompt.lower() and query not in path.name.lower():
                continue
            out.append(self._describe(path, meta))
            if len(out) >= limit:
                break
        return out

    def stats(self) -> dict:
        files = self._files()
        return {"total": len(files), "bytes": sum(p.stat().st_size for p in files)}

    # ------------------------------------------------------------------ iç
    def _files(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        files = [p for p in self.root.iterdir()
                 if p.is_file() and p.suffix.lower() in IMAGE_SUFFIXES]
        return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)

    def _describe(self, path: Path, meta: dict) -> dict:
        stat = path.stat()
        with path.open("rb") as fh:
            head = fh.read(64)
        dims = gif_size(head) or png_size(head)
        thumb = self._thumb_path(path.name)
        return {
            "name": path.name, "bytes": stat.st_size, "mtime": int(stat.st_mtime * 1000),
            "w": dims[0] if dims else None, "h": dims[1] if dims else None,
            "thumb": path.suffix.lower() != ".png" or self._thumb_current(path, thumb),
            "prompt": meta.get("prompt", ""), "size": meta.get("size", ""),
            "quality": meta.get("quality", ""),
            "format": meta.get("format", path.suffix.lstrip(".")),
            "frames": meta.get("frames"), "frame_delay": meta.get("frame_delay"),
            "seconds": meta.get("seconds"), "model": meta.get("model", ""),
            "references": meta.get("references") or [],
        }

    @staticmethod
    def _thumb_current(src: Path, dst: Path) -> bool:
        return dst.is_file() and dst.stat().st_mtime >= src.stat().st_mtime

    def _lock_for(self, name: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(name, threading.Lock())
