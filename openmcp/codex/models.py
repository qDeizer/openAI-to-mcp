"""Model adları: web adlarının Codex karşılıkları ve canlı katalog.

Web (`/backend-api/models`) ile Codex kataloğu farklı yazım kullanıyor. Web
adları `codex/responses`'ta `model_not_in_accessible_catalog` döndürüyor;
noktalı karşılıkları çalışıyor (ölçüldü).
"""
from __future__ import annotations

import threading
import time

from openmcp.auth import AuthService
from openmcp.config import DEFAULT_CHAT_MODEL
from openmcp.errors import OpenMCPError
from openmcp.transport import http
from openmcp.transport.identity import CODEX_VERSION, DESKTOP

CATALOG_URL = "https://chatgpt.com/backend-api/codex/models?client_version=0.171.0"
CATALOG_TTL = 300

WEB_TO_CODEX = {
    "gpt-5-6": "gpt-5.6-sol", "gpt-5-6-instant": "gpt-5.6-sol",
    "gpt-5-6-thinking": "gpt-5.6-sol", "gpt-5-6-mini": "gpt-5.6-luna",
    "gpt-5-6-t-mini": "gpt-5.6-luna",
    "gpt-6": "gpt-6-sol", "gpt-6-instant": "gpt-6-sol", "gpt-6-thinking": "gpt-6-sol",
    "gpt-6-mini": "gpt-6-luna", "gpt-6-t-mini": "gpt-6-luna",
    "gpt-6-2": "gpt-6.2-sol", "gpt-6-2-instant": "gpt-6.2-sol",
    "gpt-6-2-thinking": "gpt-6.2-astra",
    "gpt-6.2-sol-wm": "gpt-6.2-sol", "gpt-6.2-astra-wm": "gpt-6.2-astra",
    "gpt-6.1-sol-wm": "gpt-6.1-sol", "gpt-6.1-terra-wm": "gpt-6.1-terra",
    "gpt-6-sol-wm": "gpt-6-sol", "gpt-6-luna-wm": "gpt-6-luna", "gpt-6-astra-wm": "gpt-6-astra",
    "gpt-5.6-sol-wm": "gpt-5.6-sol", "gpt-5.6-terra-wm": "gpt-5.6-terra",
    "gpt-5.6-luna-wm": "gpt-5.6-luna",
}

FALLBACK_MODELS = (
    "gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-reserve", "gpt-6.1-sol",
    "gpt-6-astra", "gpt-6-sol", "gpt-6-luna", "gpt-5.6-sol", "gpt-5.6-terra",
    "gpt-5.6-luna", "codex-auto-review",
)


def resolve_model(name: str | None) -> str:
    """Web adını Codex karşılığına çevirir; bilinmiyorsa olduğu gibi bırakır."""
    if not name:
        return DEFAULT_CHAT_MODEL
    return WEB_TO_CODEX.get(name, name)


class ModelCatalog:
    """Codex model kataloğu; 5 dk önbellekli, ulaşılamazsa doğrulanmış listeye düşer."""

    def __init__(self, auth: AuthService):
        self._auth = auth
        self._items: list[str] = []
        self._entries: dict[str, dict] = {}
        self._fetched = 0.0
        self._lock = threading.Lock()

    def models(self, *, force: bool = False) -> list[str]:
        with self._lock:
            if force or not self._items or time.time() - self._fetched > CATALOG_TTL:
                try:
                    self._entries = self._fetch()
                    self._items = list(self._entries)
                    self._fetched = time.time()
                except OpenMCPError:
                    pass
            return list(self._items or FALLBACK_MODELS)

    def entry(self, slug: str) -> dict | None:
        """Katalogdaki tam kayıt (girdi türleri, effort seviyeleri, bağlam penceresi…)."""
        self.models()
        return self._entries.get(slug)

    def advertised(self) -> list[str]:
        """İstemcilere gösterilecek adlar: katalog + web takma adları (tekrarsız)."""
        return list(dict.fromkeys([*self.models(), *WEB_TO_CODEX]))

    def _fetch(self) -> dict[str, dict]:
        creds = self._auth.credentials()
        # Kayıttaki sıra: version, yetki, hesap, originator, user-agent, accept, encoding, cookie, host
        headers = [("version", CODEX_VERSION), *creds.auth_headers(),
                   ("originator", DESKTOP.originator), ("user-agent", DESKTOP.user_agent),
                   ("accept", "*/*"), ("accept-encoding", "zstd,gzip")]
        if creds.cookies:
            headers.append(("cookie", creds.cookie_header()))
        headers.append(("host", "chatgpt.com"))
        resp = http.request("GET", CATALOG_URL, headers, None, 30)
        if not resp.ok:
            raise OpenMCPError(f"model kataloğu alınamadı (HTTP {resp.status})")
        data = resp.json()
        items = data.get("models") or data.get("data") or []
        entries = {m.get("slug") or m.get("id"): {k: v for k, v in m.items()
                                                  if k not in ("base_instructions", "model_messages")}
                   for m in items if isinstance(m, dict) and (m.get("slug") or m.get("id"))}
        if not entries:
            raise OpenMCPError("model kataloğu boş")
        return entries
