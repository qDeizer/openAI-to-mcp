"""Plan, kota pencereleri ve kredi durumu (`GET /backend-api/wham/usage`)."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from openmcp.auth import AuthService
from openmcp.errors import UpstreamError
from openmcp.transport import http
from openmcp.transport.identity import CLI, CODEX_VERSION

USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"


def _window(raw: dict | None) -> dict | None:
    if not raw:
        return None
    seconds = int(raw.get("limit_window_seconds") or 0)
    used = raw.get("used_percent")
    reset_at = raw.get("reset_at")
    after = raw.get("reset_after_seconds")
    return {
        "used_percent": used,
        "left_percent": None if used is None else max(0, 100 - used),
        "window_hours": round(seconds / 3600, 1) if seconds else None,
        "reset_after_seconds": after,
        "resets_at": reset_at,
        "resets_at_iso": (datetime.fromtimestamp(reset_at, timezone.utc).isoformat()
                          if isinstance(reset_at, (int, float)) else None),
        "resets_in": _duration(after),
    }


def _duration(seconds) -> str | None:
    if not isinstance(seconds, (int, float)) or seconds < 0:
        return None
    days, rem = divmod(int(seconds), 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    parts = [f"{days}g" if days else "", f"{hours}s" if hours else "", f"{minutes}dk"]
    return " ".join(p for p in parts if p)


def summary(usage: dict) -> str:
    """Tek satır özet: "plus · 5 saatlik %84 kaldı (2s 10dk) · haftalık %70 kaldı (3g 4s)"."""
    parts = [str(usage.get("plan") or "?")]
    for key, label in (("primary", "5 saatlik"), ("secondary", "haftalık")):
        window = usage.get(key) or {}
        if window.get("left_percent") is not None:
            reset = f" ({window['resets_in']} sonra yenilenir)" if window.get("resets_in") else ""
            parts.append(f"{label} %{window['left_percent']:g} kaldı{reset}")
    if usage.get("limit_reached"):
        parts.append("LİMİT DOLDU")
    return " · ".join(parts)


def parse_usage(raw: dict) -> dict:
    limits = raw.get("rate_limit") or {}
    credits = raw.get("credits") or {}
    out = {
        "plan": raw.get("plan_type"),
        "email": raw.get("email"),
        "allowed": limits.get("allowed"),
        "limit_reached": limits.get("limit_reached"),
        "primary": _window(limits.get("primary_window")),       # 5 saatlik
        "secondary": _window(limits.get("secondary_window")),   # haftalık
        "credits": {k: credits.get(k) for k in
                    ("has_credits", "unlimited", "balance", "overage_limit_reached")},
        "models": raw.get("model_usage") or {},
        "reached_type": raw.get("rate_limit_reached_type"),
    }
    lefts = [w["left_percent"] for w in (out["primary"], out["secondary"])
             if w and w.get("left_percent") is not None]
    out["remaining_percent"] = min(lefts) if lefts else None
    out["summary"] = summary(out)
    return out


class UsageService:
    """Kota sorgusu; aynı hesap için `ttl` saniye içindeki tekrarlar önbellekten döner."""

    def __init__(self, auth: AuthService, ttl: float = 20):
        self._auth = auth
        self._ttl = ttl
        self._cache: dict[str | None, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def usage(self, account: str | None = None, *, fresh: bool = False) -> dict:
        with self._lock:
            hit = self._cache.get(account)
        if hit and not fresh and time.monotonic() - hit[0] < self._ttl:
            return hit[1]
        value = self._fetch(account)
        with self._lock:
            self._cache[account] = (time.monotonic(), value)
        return value

    def _fetch(self, account: str | None) -> dict:
        for attempt in range(2):
            creds = self._auth.credentials(account, force=attempt > 0)
            headers = creds.auth_headers() + [("originator", CLI.originator),
                                              ("user-agent", CLI.user_agent),
                                              ("version", CODEX_VERSION),
                                              ("accept", "application/json")]
            if creds.cookies:
                headers.append(("cookie", creds.cookie_header()))
            resp = http.request("GET", USAGE_URL, headers, None, 60)
            if resp.status in (401, 403) and not attempt:
                continue
            if not resp.ok:
                raise UpstreamError(f"kota alınamadı (HTTP {resp.status})", resp.status)
            return parse_usage(resp.json())
        raise UpstreamError("kota alınamadı (kimlik reddedildi)", 401)
