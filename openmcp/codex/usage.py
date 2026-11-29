"""Plan, kota pencereleri ve kredi durumu (`GET /backend-api/wham/usage`)."""
from __future__ import annotations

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
    return {
        "used_percent": used,
        "left_percent": None if used is None else max(0, 100 - used),
        "window_hours": round(seconds / 3600, 1) if seconds else None,
        "reset_after_seconds": raw.get("reset_after_seconds"),
        "resets_at": raw.get("reset_at"),
    }


def parse_usage(raw: dict) -> dict:
    limits = raw.get("rate_limit") or {}
    credits = raw.get("credits") or {}
    return {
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


class UsageService:
    def __init__(self, auth: AuthService):
        self._auth = auth

    def usage(self, account: str | None = None) -> dict:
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
