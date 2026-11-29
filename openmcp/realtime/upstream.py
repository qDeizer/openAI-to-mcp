"""OpenAI realtime/live uçlarına ChatGPT kimliğiyle erişim (HTTP + WebSocket).

Ölçülen uçlar (ChatGPT/Codex token'ı ile):
    wss://api.openai.com/v1/realtime?model=…        GA Realtime (araç çağrısı dahil)
    POST https://api.openai.com/v1/realtime/calls    GA WebRTC (application/sdp ya da multipart)
    POST https://chatgpt.com/backend-api/codex/live/sessions   GA Live (istemci devretmeli)

Gerçek istemci bu bağlantılarda da `x-oai-attestation` taşır.
"""
from __future__ import annotations

from openmcp.auth import AuthService
from openmcp.codex.attestation import AttestationStrategy
from openmcp.errors import TransportUnavailable, UpstreamError
from openmcp.transport import http
from openmcp.transport.identity import CLI

API_BASE = "https://api.openai.com/v1"
REALTIME_WS = "wss://api.openai.com/v1/realtime"
LIVE_SESSIONS = "https://chatgpt.com/backend-api/codex/live/sessions"


class RealtimeUpstream:
    def __init__(self, auth: AuthService, app_session_id: str | None = None):
        self._auth = auth
        self._attestation = AttestationStrategy(app_session_id=app_session_id or "unknown-session")

    def headers(self, account: str | None = None, *, force: bool = False,
                content_type: str | None = None) -> list[tuple[str, str]]:
        creds = self._auth.credentials(account, force=force)
        headers = creds.auth_headers() + [("originator", CLI.originator),
                                          ("user-agent", CLI.user_agent)]
        if content_type:
            headers.append(("content-type", content_type))
        if creds.is_chatgpt:
            value = self._attestation.header(chatgpt_auth=True)
            if value:
                headers.append(("x-oai-attestation", value))
        if creds.cookies:
            headers.append(("cookie", creds.cookie_header()))
        return headers

    def request(self, method: str, url: str, body: bytes | None = None, *,
                content_type: str | None = None, account: str | None = None,
                timeout: float = 45) -> http.HttpResponse:
        """401/403'te token'ı bir kez yenileyip yeniden dener; durum kodunu çağırana bırakır."""
        response = None
        for attempt in range(2):
            response = http.request(method, url, self.headers(account, force=attempt > 0,
                                                              content_type=content_type),
                                    body, timeout)
            if response.status not in (401, 403) or attempt:
                return response
        return response

    def connect(self, query: str = "", account: str | None = None, *, open_timeout: float = 30):
        """GA Realtime WebSocket'i açar (`websockets` senkron istemcisi)."""
        try:
            from websockets.sync.client import connect
        except ImportError:
            raise TransportUnavailable("realtime için `pip install websockets` gerekli") from None
        url = f"{REALTIME_WS}?{query}" if query else REALTIME_WS
        try:
            return connect(url, additional_headers=self.headers(account), user_agent_header=None,
                           open_timeout=open_timeout, max_size=None, compression=None)
        except Exception as exc:  # websockets farklı türlerde el sıkışma hatası fırlatır
            raise UpstreamError(f"realtime bağlanamadı: {exc}") from None
