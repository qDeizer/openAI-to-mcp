"""Realtime sesli oturum sinyalleşmesi (`codex app-server` üzerinden).

    tarayıcı --SDP offer--> broker --thread/realtime/start(webrtc)--> app-server
    tarayıcı <-SDP answer-- broker <--thread/realtime/sdp-----------
    ses: tarayıcı <=========== WebRTC (doğrudan) ===========> OpenAI

Broker sesi görmez; yalnızca SDP takası yapar. Parametre seti
Microck/codex-live-voice (MIT) projesinden doğrulanmıştır.
"""
from __future__ import annotations

import threading

from openmcp.codex.cli import AppServer
from openmcp.errors import InvalidInput, UpstreamError

VOICES = ("juniper", "maple", "spruce", "ember", "vale", "breeze", "arbor", "sol", "cove",
          "marin", "aube", "bubbie", "haetsal", "hanul", "himari", "leher", "miko", "neer",
          "porto", "rindo", "rio", "rivage", "selva", "sonna", "tinta", "viola")
DEFAULT_VOICE = "cove"
DEFAULT_INSTRUCTIONS = "Kısa, doğal, Türkçe konuş. İş gerektiren istekleri devret."

# app-server "unknown field" derse bu alan grupları sırayla düşürülür (eski sürümler).
_OPTIONAL_FIELD_GROUPS = (("delegationAckFiller",), ("clientManagedHandoffs",),
                          ("realtimeStartInstructions", "prompt"))
_SDP_TIMEOUT = 45
_CRLF = "\r\n"


def normalize_offer(offer: str) -> str:
    """SDP sonundaki CRLF korunmalı; yoksa sunucu `unmarshal SDP: EOF` veriyor."""
    offer = (offer or "").rstrip("\r\n")
    if not offer:
        raise InvalidInput("SDP offer gerekli")
    return offer + _CRLF


class VoiceBroker:
    def __init__(self, app_server: AppServer, *, client_handoff: bool = True):
        self._srv = app_server
        self.client_handoff = client_handoff
        self._thread_id: str | None = None
        self._lock = threading.Lock()

    def start(self, offer: str, *, voice: str = DEFAULT_VOICE,
              instructions: str = DEFAULT_INSTRUCTIONS) -> dict:
        voice = (voice or DEFAULT_VOICE).strip().lower()
        if voice not in VOICES:
            raise InvalidInput(f"Geçersiz ses: {voice}")
        offer = normalize_offer(offer)
        with self._lock:
            params = {
                "threadId": self._ensure_thread(),
                "transport": {"type": "webrtc", "sdp": offer},
                "offerSdp": offer, "sdp": offer,
                "outputModality": "audio", "version": "v3", "voice": voice,
                "prompt": instructions, "realtimeStartInstructions": instructions,
                "clientManagedHandoffs": self.client_handoff, "delegationAckFiller": True,
            }
            cursor, dropped = self._start_realtime(params)
            answer, session_id = self._await_answer(cursor)
        return {"answer": answer, "threadId": params["threadId"], "version": "v3",
                "voice": voice, "handoff": "client" if self.client_handoff else "server",
                "realtimeSessionId": session_id, "droppedFields": dropped}

    def stop(self, thread_id: str | None = None) -> None:
        target = thread_id or self._thread_id
        if not target:
            return
        try:
            self._srv.request("thread/realtime/stop", {"threadId": target}, timeout=10)
        except UpstreamError:
            pass

    def close(self) -> None:
        self._srv.close()

    # ------------------------------------------------------------------ iç
    def _ensure_thread(self) -> str:
        self._srv.ensure()
        if not self._thread_id:
            result = self._srv.request("thread/start", {"cwd": self._srv.cwd,
                                                        "modelProvider": "openai"})
            thread_id = (result.get("thread") or {}).get("id") or result.get("threadId")
            if not thread_id:
                raise UpstreamError("thread/start kimlik döndürmedi")
            self._thread_id = thread_id
        return self._thread_id

    def _start_realtime(self, params: dict) -> tuple[int, list[str]]:
        dropped: list[str] = []
        groups = list(_OPTIONAL_FIELD_GROUPS)
        recovered = False
        while True:
            cursor = self._srv.cursor()
            try:
                self._srv.request("thread/realtime/start", params, timeout=25)
                return cursor, dropped
            except UpstreamError as exc:
                message = str(exc).lower()
                if "unknown field" in message and groups:
                    for name in groups.pop(0):
                        params.pop(name, None)
                        dropped.append(name)
                elif recovered:
                    raise
                elif "thread" in message and ("not found" in message or "not loaded" in message):
                    self._thread_id = None
                    params["threadId"] = self._ensure_thread()
                    recovered = True
                elif "already" in message:
                    self.stop(params["threadId"])
                    recovered = True
                else:
                    raise

    def _await_answer(self, cursor: int) -> tuple[str, str | None]:
        wanted = ("thread/realtime/sdp", "thread/realtime/error")
        msg = self._srv.wait_notification(cursor, lambda m: m.get("method") in wanted, _SDP_TIMEOUT)
        if msg is None:
            raise UpstreamError("SDP cevabı gelmedi")
        params = msg.get("params") or {}
        if msg["method"] == "thread/realtime/error":
            raise UpstreamError("realtime: " + str(params.get("message"))[:300])
        started = self._srv.wait_notification(
            cursor, lambda m: m.get("method") == "thread/realtime/started", 0)
        session_id = ((started or {}).get("params") or {}).get("realtimeSessionId")
        return params.get("sdp") or "", session_id
