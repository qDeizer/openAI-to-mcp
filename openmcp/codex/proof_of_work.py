"""Sentinel proof-of-work: uygulamanın `h()` fonksiyonunun birebir karşılığı.

`chat-requirements` yanıtı `proofofwork: {required, seed, difficulty}` döner.
Çözüm: `gAAAAAB` + base64(parmak izi vektörü) + "~S"; vektörün 3. ve 9. alanları
(nonce, geçen ms) güncellenip base64(JSON) FNV-1a öneki `difficulty`'den küçük
olana kadar aranır. ~12 ms'de çözülür.

Bu modül **saf fonksiyonlardan** oluşur (yan etki yok), bağımsız test edilir.
"""
from __future__ import annotations

import base64
import json
import os
import random
import time

WEBVIEW_UA = ("CodexBrowser Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")
_SCREEN_SUM = 1920 + 1080


def fnv1a(text: str) -> str:
    """FNV-1a 32-bit + karıştırma; uygulamanın hash'i (8 hane hex)."""
    value = 0x811c9dc5
    for ch in text:
        value ^= ord(ch)
        value = (value * 0x1000193) & 0xFFFFFFFF
    value ^= value >> 16
    value = (value * 0x85ebca6b) & 0xFFFFFFFF
    value ^= value >> 13
    value = (value * 0xc2b2ae35) & 0xFFFFFFFF
    value ^= value >> 16
    return f"{value:08x}"


def b64_json(value) -> str:
    """JSON → UTF-8 → standart base64."""
    raw = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def fingerprint_vector() -> list:
    """PoW parmak izi vektörü — uygulamanın `m()` alan düzeni.

    Gerçek bir tarayıcı yok; bilinmeyen alanlar null/boş. Sunucu yalnız
    vektörün base64'ünün FNV-1a önekini denetler.
    """
    return [
        _SCREEN_SUM,
        time.strftime("%a %b %d %Y %H:%M:%S GMT%z"),
        None,
        random.random(),
        WEBVIEW_UA,
        None,
        "",
        "tr-TR",
        "tr-TR,tr",
        random.random(),
        "hardwareConcurrency−" + str(_os_cpu_count()),
        "length",
        "length",
        0.0,
        0,
        "",
        _os_cpu_count(),
        time.time() * 1000,
        0, 0, 0, 0, 0, 0, 0,
    ]


def solve(proof_of_work: dict, *, max_nonce: int = 500_000) -> str | None:
    """`{seed, difficulty}` → çözüm dizgesi; çözülemezse None."""
    seed = str(proof_of_work.get("seed") or "")
    difficulty = str(proof_of_work.get("difficulty") or "")
    if not seed or not difficulty:
        return None
    try:
        vector = fingerprint_vector()
        start = time.perf_counter()
        for nonce in range(max_nonce):
            vector[3] = nonce
            vector[9] = round((time.perf_counter() - start) * 1000)
            payload = b64_json(vector)
            if fnv1a(f"{seed}{payload}")[:len(difficulty)] <= difficulty:
                return "gAAAAAB" + payload + "~S"
    except (ValueError, TypeError, IndexError):
        return None
    return None


def prepare_token() -> str:
    """`prepare` gövdesindeki `p` token'ı: `gAAAAAC` + base64(vektör)."""
    return "gAAAAAC" + b64_json(fingerprint_vector())


def _os_cpu_count() -> int:
    return os.cpu_count() or 8
