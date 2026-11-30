"""Kalıcı realtime oturumları (MCP için): sunucu GA Realtime WebSocket'ini açık tutar.

MCP istek/yanıt protokolüdür; sürekli soket tutamaz. Bu yönetici soketi sunucuda saklar,
gelen olayları kuyruğa alır; her `send` çağrısı olay yollar ve beklenen olay (varsayılan
`response.done`) gelene dek biriken olayları özetleyerek döndürür. Böylece bağlam, VAD
dışı ses girdisi ve araç döngüsü birden çok MCP çağrısı boyunca aynı oturumda sürer.
Boşta kalan oturumlar `idle_timeout` sonra kapanır.
"""
from __future__ import annotations

import base64
import json
import queue
import threading
import time
import uuid
from dataclasses import dataclass, field

from openmcp.audio.codec import SAMPLE_RATE, pcm_to_wav
from openmcp.audio.realtime import MODEL
from openmcp.errors import InvalidInput, UpstreamError
from openmcp.realtime.turn import _tool
from openmcp.realtime.upstream import RealtimeUpstream

MAX_SESSIONS = 16
_CHUNK = 4800


@dataclass
class _Session:
    ws: object
    events: queue.Queue = field(default_factory=queue.Queue)
    used: float = field(default_factory=time.monotonic)
    lock: threading.Lock = field(default_factory=threading.Lock)
    closed: bool = False


class RealtimeSessions:
    def __init__(self, upstream: RealtimeUpstream, idle_timeout: float = 600):
        self._up = upstream
        self._idle = idle_timeout
        self._sessions: dict[str, _Session] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ yaşam döngüsü
    def open(self, *, model: str = MODEL, instructions: str | None = None, voice: str | None = None,
             tools: list | None = None, output: str = "text", account: str | None = None) -> dict:
        self._reap()
        with self._lock:
            if len(self._sessions) >= MAX_SESSIONS:
                raise InvalidInput(f"En fazla {MAX_SESSIONS} açık realtime oturumu")
        ws = self._up.connect(f"model={model}", account)
        session = _Session(ws)
        threading.Thread(target=self._reader, args=(session,), daemon=True, name="rt-session").start()
        sid = "rts_" + uuid.uuid4().hex[:16]
        with self._lock:
            self._sessions[sid] = session
        config = {"type": "realtime", "output_modalities": [output],
                  "audio": {"input": {"format": {"type": "audio/pcm", "rate": SAMPLE_RATE},
                                      "turn_detection": None},
                            "output": {"format": {"type": "audio/pcm", "rate": SAMPLE_RATE}}}}
        if voice:
            config["audio"]["output"]["voice"] = voice
        if instructions:
            config["instructions"] = instructions
        if tools:
            config["tools"] = [_tool(t) for t in tools]
            config["tool_choice"] = "auto"
        result = self.send(sid, events=[{"type": "session.update", "session": config}],
                           wait_for="session.updated", timeout=30)
        return {"session_id": sid, "model": model, **result}

    def close(self, sid: str) -> dict:
        with self._lock:
            session = self._sessions.pop(sid, None)
        if session is None:
            raise InvalidInput(f"Oturum yok: {sid}")
        session.closed = True
        try:
            session.ws.close()
        except Exception:
            pass
        return {"ok": True, "closed": sid}

    def list(self) -> list[dict]:
        now = time.monotonic()
        with self._lock:
            return [{"session_id": k, "idle_seconds": round(now - s.used)} for k, s in self._sessions.items()]

    # ------------------------------------------------------------------ alışveriş
    def send(self, sid: str, *, text: str | None = None, audio_pcm: bytes | None = None,
             function_outputs: list | None = None, events: list | None = None,
             respond: bool = True, wait_for: str | None = "response.done",
             timeout: float = 90) -> dict:
        session = self._get(sid)
        outgoing = list(events or [])
        for out in function_outputs or []:
            outgoing.append({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": out.get("call_id"),
                "output": out["output"] if isinstance(out.get("output"), str)
                else json.dumps(out.get("output"), ensure_ascii=False)}})
        if text:
            outgoing.append({"type": "conversation.item.create", "item": {
                "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}})
        if audio_pcm:
            outgoing += [{"type": "input_audio_buffer.append",
                          "audio": base64.b64encode(audio_pcm[i:i + _CHUNK]).decode()}
                         for i in range(0, len(audio_pcm), _CHUNK)]
            outgoing.append({"type": "input_audio_buffer.commit"})
        if respond and (text or audio_pcm or function_outputs):
            outgoing.append({"type": "response.create"})
        with session.lock:
            session.used = time.monotonic()
            for event in outgoing:
                session.ws.send(json.dumps(event, ensure_ascii=False))
            return self._drain(session, wait_for, timeout)

    # ------------------------------------------------------------------ iç
    def _get(self, sid: str) -> _Session:
        self._reap()
        with self._lock:
            session = self._sessions.get(sid)
        if session is None or session.closed:
            raise InvalidInput(f"Oturum yok ya da kapandı: {sid}")
        return session

    def _reap(self) -> None:
        now = time.monotonic()
        with self._lock:
            stale = [k for k, s in self._sessions.items() if s.closed or now - s.used > self._idle]
        for sid in stale:
            try:
                self.close(sid)
            except InvalidInput:
                pass

    @staticmethod
    def _reader(session: _Session) -> None:
        try:
            for raw in session.ws:
                session.events.put(json.loads(raw))
        except Exception:
            pass
        session.closed = True
        session.events.put({"type": "session.closed"})

    @staticmethod
    def _drain(session: _Session, wait_for: str | None, timeout: float) -> dict:
        """Kuyruktaki olayları `wait_for` gelene dek toplar; ses parçalarını birleştirir."""
        kinds, pcm, text, calls, transcript, errors = [], bytearray(), [], [], "", []
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic() if wait_for else 0.3
            try:
                event = session.events.get(timeout=max(0.05, remaining))
            except queue.Empty:
                if wait_for:
                    errors.append(f"{wait_for} {timeout} sn içinde gelmedi")
                break
            kind = event.get("type", "")
            kinds.append(kind)
            if kind == "response.output_audio.delta":
                pcm.extend(base64.b64decode(event.get("delta") or ""))
            elif kind in ("response.output_text.delta", "response.output_audio_transcript.delta"):
                text.append(event.get("delta") or "")
            elif kind == "conversation.item.input_audio_transcription.completed":
                transcript = event.get("transcript") or transcript
            elif kind == "response.function_call_arguments.done":
                calls.append({"call_id": event.get("call_id"), "name": event.get("name"),
                              "arguments": event.get("arguments")})
            elif kind == "error":
                errors.append(str((event.get("error") or {}).get("message") or event)[:300])
            if kind == "session.closed" or (wait_for and kind == wait_for) or (
                    kind == "error" and wait_for):
                break
        if session.closed and not kinds:
            raise UpstreamError("realtime oturumu kapandı")
        result = {"text": "".join(text).strip(), "function_calls": calls,
                  "event_types": list(dict.fromkeys(kinds)), "errors": errors}
        if transcript:
            result["input_transcript"] = transcript
        if pcm:
            result["audio_wav"] = pcm_to_wav(bytes(pcm))
            result["audio_seconds"] = round(len(pcm) / (2 * SAMPLE_RATE), 2)
        return result
