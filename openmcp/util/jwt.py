"""İmza doğrulamadan JWT yükü okuma — yalnızca süre ve profil gösterimi için."""
from __future__ import annotations

import base64
import json
import time


def claims(token: str | None) -> dict:
    """JWT yükünü çözer; biçim bozuksa boş sözlük döner."""
    if not token or token.count(".") != 2:
        return {}
    try:
        body = token.split(".")[1]
        body += "=" * (-len(body) % 4)
        data = json.loads(base64.urlsafe_b64decode(body))
    except (ValueError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def expiry(token: str | None) -> int:
    """`exp` alanı (Unix saniye); yoksa 0."""
    exp = claims(token).get("exp")
    return int(exp) if isinstance(exp, (int, float)) else 0


def is_fresh(token: str | None, margin: int = 0) -> bool:
    """Token'ın süresi `margin` saniyeden daha uzun süre geçerliyse True."""
    exp = expiry(token)
    return bool(exp) and exp - margin > time.time()
