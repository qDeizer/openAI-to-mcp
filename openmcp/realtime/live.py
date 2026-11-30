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

Arka uç seçimi (`OPENMCP_LIVE_BACKEND`):
    realtime (varsayılan)  Live isteği GA Realtime WebRTC çağrısına çevrilir; devretme
                           sunucuda sideband ile yapılır (`ask_assistant` aracı). Ölçüldü:
                           ChatGPT kimliğiyle GA Live medya kanalında ICE hiç kurulmuyor,
                           GA Realtime çağrısı aynı ağda 3 sn'de bağlanıyor.
    live                   İstek `codex/live/sessions`'a olduğu gibi iletilir.
"""
from __future__ import annotations

import json
import os
import uuid

from openmcp.errors import InvalidInput, UpstreamError
from openmcp.realtime.sideband import ASSISTANT_TOOL, SidebandAgent
from openmcp.realtime.upstream import API_BASE, LIVE_SESSIONS, RealtimeUpstream

DEFAULT_LIVE_MODEL = "gpt-live-1"
DEFAULT_LIVE_VOICE = "marin"
LIVE_VOICES = ("marin", "cedar", "quartz", "ripple", "vesper", "willow", "stone", "gleam",
               "meridian", "bossa", "tempo", "beacon", "delta", "cinder")
REALTIME_MODEL = "gpt-realtime"
REALTIME_VOICES = ("alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse", "marin", "cedar")
TRANSCRIBE_MODEL = "gpt-4o-mini-transcribe"
# Telefon hoparlörden çalarken asistanın kendi sesi mikrofona dönüp server_vad'i tetikliyor ve
# yanıtı yarıda kesiyordu (mobil Hermes, 2026-11-30). semantic_vad + düşük istek, cümle bitmeden
# söz almaz; far_field gürültü azaltma hoparlör yankısını bastırır.
VOICE_INPUT = {"noise_reduction": {"type": "far_field"},
               "turn_detection": {"type": "semantic_vad", "eagerness": "low",
                                  "create_response": True, "interrupt_response": True}}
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
    def __init__(self, upstream: RealtimeUpstream, agent: SidebandAgent | None = None,
                 live_backend: str | None = None):
        self._up = upstream
        self._agent = agent
        self.live_backend = (live_backend or os.environ.get("OPENMCP_LIVE_BACKEND") or "realtime").lower()

    # ------------------------------------------------------------------ Live
    def live(self, body: dict, account: str | None = None) -> tuple[int, dict]:
        """`/v1/live/sessions`: arka uca göre doğrudan iletir ya da realtime'a çevirir."""
        if self.live_backend == "realtime":
            return self._live_via_realtime(body, account)
        return self._live_passthrough(body, account)

    def _live_via_realtime(self, body: dict, account: str | None) -> tuple[int, dict]:
        session = body.get("session") or {}
        voice = ((session.get("audio") or {}).get("output") or {}).get("voice")
        try:
            result = self.start_realtime((body.get("transport") or {}).get("sdp") or "",
                                         voice=voice, history=session.get("input"),
                                         instructions=session.get("instructions") or DEFAULT_INSTRUCTIONS,
                                         account=account)
        except UpstreamError as exc:
            return exc.status or 502, {"error": {"message": str(exc), "type": "upstream_error"}}
        return 201, {"session": {"id": result["session_id"], "object": "live.session",
                                 "backend": "realtime", "delegation": {"type": "server"}},
                     "transport": {"type": "webrtc", "sdp": result["answer"]}}

    def _live_passthrough(self, body: dict, account: str | None) -> tuple[int, dict]:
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
        status, data = self._live_passthrough({"session": session,
                                               "transport": {"type": "webrtc", "sdp": offer}}, account)
        if status >= 400:
            raise UpstreamError(f"live oturumu açılamadı (HTTP {status}): "
                                f"{_message(data)}", status)
        return {"answer": (data.get("transport") or {}).get("sdp") or "",
                "session_id": (data.get("session") or {}).get("id"),
                "model": session["model"], "voice": session["audio"]["output"]["voice"],
                "protocol": "live", "data_channel": "oai-events"}

    # ------------------------------------------------------------------ Realtime + sunucu devretmesi
    def start_realtime(self, offer: str, *, voice: str | None = None,
                       instructions: str = DEFAULT_INSTRUCTIONS, model: str = REALTIME_MODEL,
                       history: list | None = None, account: str | None = None) -> dict:
        """GA Realtime WebRTC çağrısı açar; `ask_assistant` araç çağrıları sunucuda yanıtlanır."""
        voice = voice if voice in REALTIME_VOICES else DEFAULT_LIVE_VOICE
        session = {"type": "realtime", "model": model or REALTIME_MODEL,
                   "instructions": instructions + _TOOL_POLICY,
                   "audio": {"input": {"transcription": {"model": TRANSCRIBE_MODEL}, **VOICE_INPUT},
                             "output": {"voice": voice}},
                   "tools": [ASSISTANT_TOOL], "tool_choice": "auto"}
        boundary = "openmcp" + uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"sdp\"\r\n\r\n"
                f"{normalize_sdp(offer)}\r\n--{boundary}\r\n"
                f"Content-Disposition: form-data; name=\"session\"\r\n\r\n"
                f"{json.dumps(session, ensure_ascii=False)}\r\n--{boundary}--\r\n").encode()
        status, answer, _, location = self.call(body, f"multipart/form-data; boundary={boundary}",
                                                account=account)
        if status >= 400 or not location:
            raise UpstreamError(f"realtime çağrısı açılamadı (HTTP {status}): "
                                f"{answer[:300].decode('utf-8', 'replace')}", status)
        call_id = location.rstrip("/").rsplit("/", 1)[-1]
        if self._agent:
            self._agent.attach(call_id, history, account)
        return {"answer": answer.decode("utf-8"), "session_id": call_id, "model": session["model"],
                "voice": voice, "protocol": "realtime", "delegation": "server",
                "data_channel": "oai-events"}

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


_TOOL_POLICY = (" Gerçek bilgi, güncel veri, web araması ya da bir işlem gerektiren isteklerde "
                "`ask_assistant` aracını çağır; beklerken kısaca kontrol ettiğini söyle, sonucu "
                "kendi cümlelerinle kısaca aktar. Selamlaşma ve sohbet için aracı çağırma.")


def _message(data: dict) -> str:
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict):
        return str(error.get("message") or error)[:300]
    return str(data.get("detail") if isinstance(data, dict) else data)[:300]
