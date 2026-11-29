"""Sesli oturumlar: OpenAI GA Live (devretmeli) ve GA Realtime WebRTC SDP takası.

Live sözleşmesi (developers.openai.com/api/docs/guides/live, live-delegation):

    POST /v1/live/sessions
      {"session": {"model", "instructions", "audio": {"output": {"voice"}},
                   "delegation": {"type": "client"}, "input": [...]},
       "transport": {"type": "webrtc", "sdp": "<offer>"}}
    → 201 {"session": {"id"}, "transport": {"type": "webrtc", "sdp": "<answer>"}}

Ses istemci ↔ OpenAI arasında doğrudan akar; sunucu yalnızca SDP takasını yapar.
Veri kanalı (`oai-events`) olayları: `session.delegation.created` → istemci işi
yapar → `session.commentary.append` ile sonucu konuşturur.
"""
from __future__ import annotations

import json

from openmcp.errors import InvalidInput, UpstreamError
from openmcp.realtime.upstream import API_BASE, LIVE_SESSIONS, RealtimeUpstream

DEFAULT_LIVE_MODEL = "gpt-live-1"
DEFAULT_LIVE_VOICE = "marin"
LIVE_VOICES = ("marin", "cedar", "quartz", "ripple", "vesper", "willow", "stone", "gleam",
               "meridian", "bossa", "tempo", "beacon", "delta", "cinder")
DEFAULT_INSTRUCTIONS = ("Kısa, doğal ve sıcak konuş; kullanıcının dilinde yanıt ver. Bilgi, "
                        "araştırma, hesap ya da bir işlem gerektiren her isteği backend'e devret; "
                        "sonucu beklerken kısaca kontrol ettiğini söyle, tahmin yürütme.")


def normalize_sdp(sdp: str) -> str:
    """SDP sonundaki CRLF korunmalı; yoksa sunucu `unmarshal SDP: EOF` veriyor."""
    sdp = (sdp or "").replace("\r\n", "\n").rstrip("\n")
    if not sdp.startswith("v=0"):
        raise InvalidInput("Geçerli bir WebRTC SDP offer gerekli")
    return sdp.replace("\n", "\r\n") + "\r\n"


class VoiceSessions:
    def __init__(self, upstream: RealtimeUpstream):
        self._up = upstream

    # ------------------------------------------------------------------ Live
    def live(self, body: dict, account: str | None = None) -> tuple[int, dict]:
        """`/v1/live/sessions` gövdesini olduğu gibi iletir; (durum, JSON) döner."""
        transport = body.get("transport") or {}
        if transport.get("type", "webrtc") != "webrtc":
            raise InvalidInput("Yalnızca transport.type=webrtc destekleniyor")
        session = dict(body.get("session") or {})
        session.setdefault("model", DEFAULT_LIVE_MODEL)
        payload = {**body, "session": session,
                   "transport": {**transport, "type": "webrtc",
                                 "sdp": normalize_sdp(transport.get("sdp") or "")}}
        resp = self._up.request("POST", LIVE_SESSIONS, json.dumps(payload).encode(),
                                content_type="application/json", account=account)
        try:
            data = resp.json()
        except ValueError:
            data = {"error": {"message": resp.text(600)}}
        return resp.status, data

    def start_live(self, offer: str, *, voice: str = DEFAULT_LIVE_VOICE,
                   instructions: str = DEFAULT_INSTRUCTIONS, model: str = DEFAULT_LIVE_MODEL,
                   history: list | None = None, account: str | None = None) -> dict:
        """Kısa yol: offer → answer. Devretme istemcide (`delegation.type=client`)."""
        session = {"model": model or DEFAULT_LIVE_MODEL, "instructions": instructions,
                   "audio": {"output": {"voice": voice or DEFAULT_LIVE_VOICE}},
                   "delegation": {"type": "client"}}
        if history:
            session["input"] = history
        status, data = self.live({"session": session,
                                  "transport": {"type": "webrtc", "sdp": offer}}, account)
        if status >= 400:
            raise UpstreamError(f"live oturumu açılamadı (HTTP {status}): "
                                f"{_message(data)}", status)
        return {"answer": (data.get("transport") or {}).get("sdp") or "",
                "session_id": (data.get("session") or {}).get("id"),
                "model": session["model"], "voice": session["audio"]["output"]["voice"],
                "protocol": "live", "data_channel": "oai-events"}

    # ------------------------------------------------------------------ Realtime WebRTC
    def call(self, body: bytes, content_type: str, query: str = "",
             account: str | None = None) -> tuple[int, bytes, str, str | None]:
        """`/v1/realtime/calls` geçişi: (durum, gövde, içerik türü, Location)."""
        if not body:
            raise InvalidInput("SDP offer gerekli")
        url = f"{API_BASE}/realtime/calls" + (f"?{query}" if query else "")
        resp = self._up.request("POST", url, body, content_type=content_type or "application/sdp",
                                account=account)
        return (resp.status, resp.body, resp.headers.get("content-type", "application/sdp"),
                resp.headers.get("location"))

    def call_action(self, call_id: str, action: str, body: bytes = b"",
                    account: str | None = None) -> tuple[int, bytes]:
        """`/v1/realtime/calls/{id}/{accept|hangup|refer|reject}` geçişi."""
        if action not in ("accept", "hangup", "refer", "reject"):
            raise InvalidInput(f"bilinmeyen eylem: {action}")
        resp = self._up.request("POST", f"{API_BASE}/realtime/calls/{call_id}/{action}",
                                body or b"{}", content_type="application/json", account=account)
        return resp.status, resp.body


def _message(data: dict) -> str:
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error)[:300]
    return str(data.get("detail") if isinstance(data, dict) else data)[:300]
