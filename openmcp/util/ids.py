"""Kimlik üreticileri."""
from __future__ import annotations

import secrets
import time


def uuid7(ts_ms: int | None = None) -> str:
    """UUIDv7: 48 bit Unix ms + sürüm (7) + 12 bit rastgele + varyant (10) + 62 bit rastgele."""
    ms = int(time.time() * 1000) if ts_ms is None else ts_ms
    value = (ms & 0xFFFFFFFFFFFF) << 80
    value |= 0x7 << 76
    value |= secrets.randbits(12) << 64
    value |= 0b10 << 62
    value |= secrets.randbits(62)
    h = f"{value:032x}"
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"
