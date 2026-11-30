"""Tek tur realtime (istek/yanıt): MCP ve `/v1/realtime/turn` için kalıcı soket gerektirmeyen yol.

GA Realtime WebSocket'ini açar, geçmişi (`items`) ve yeni girdiyi (metin ya da ses) yükler,
`response.create` ile tek yanıt alır ve kapatır. Model araç çağırırsa `function_calls` döner;
çağıran sonuçları `function_call_output` öğeleri olarak `items`'a ekleyip yeniden çağırır.
Böylece realtime araç döngüsü MCP'den de yürütülebilir.
"""
from __future__ import annotations

import base64
import json
import time

from openmcp.audio.codec import SAMPLE_RATE, pcm_to_wav
from openmcp.audio.realtime import MODEL, resolve_voice
from openmcp.errors import InvalidInput, UpstreamError
from openmcp.realtime.upstream import RealtimeUpstream

_CHUNK = 4800


class RealtimeTurn:
    def __init__(self, upstream: RealtimeUpstream):
        self._up = upstream

    def run(self, *, text: str | None = None, audio_pcm: bytes | None = None,
            instructions: str | None = None, voice: str | None = None, tools: list | None = None,
            items: list | None = None, output: str = "text", model: str = MODEL,
            account: str | None = None, timeout: float = 120) -> dict:
        if not text and not audio_pcm and not items:
            raise InvalidInput("`text`, `audio` ya da `items` gerekli")
        if output not in ("text", "audio"):
            raise InvalidInput("`output` text ya da audio olmalı")
        session = {"type": "realtime", "output_modalities": [output],
                   "audio": {"input": {"format": {"type": "audio/pcm", "rate": SAMPLE_RATE},
                                       "turn_detection": None},
                             "output": {"voice": resolve_voice(voice),
                                        "format": {"type": "audio/pcm", "rate": SAMPLE_RATE}}}}
        if instructions:
            session["instructions"] = instructions
        if tools:
            session["tools"] = [_tool(t) for t in tools]
            session["tool_choice"] = "auto"
        sent = list(items or [])
        ws = self._up.connect(f"model={model}", account)
        try:
            self._expect(ws, "session.created", 30)
            ws.send(json.dumps({"type": "session.update", "session": session}))
            for item in sent:
                ws.send(json.dumps({"type": "conversation.item.create", "item": item}, ensure_ascii=False))
            if text:
                user = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}
                ws.send(json.dumps({"type": "conversation.item.create", "item": user}, ensure_ascii=False))
                sent.append(user)
            if audio_pcm:
                for i in range(0, len(audio_pcm), _CHUNK):
                    ws.send(json.dumps({"type": "input_audio_buffer.append",
                                        "audio": base64.b64encode(audio_pcm[i:i + _CHUNK]).decode()}))
                ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
            ws.send(json.dumps({"type": "response.create"}))
            return self._collect(ws, sent, timeout)
        finally:
            ws.close()

    @staticmethod
    def _expect(ws, kind: str, timeout: float) -> None:
        event = json.loads(ws.recv(timeout=timeout))
        if event.get("type") != kind:
            raise UpstreamError(f"realtime: beklenmeyen olay {event.get('type')}: {str(event)[:200]}")

    @staticmethod
    def _collect(ws, sent: list, timeout: float) -> dict:
        pcm, heard = bytearray(), ""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                event = json.loads(ws.recv(timeout=max(0.1, deadline - time.monotonic())))
            except TimeoutError:
                break
            kind = event.get("type", "")
            if kind == "error":
                raise UpstreamError("realtime: " + str((event.get("error") or {}).get("message") or event)[:300])
            if kind == "response.output_audio.delta":
                pcm.extend(base64.b64decode(event.get("delta") or ""))
            elif kind == "conversation.item.input_audio_transcription.completed":
                heard = event.get("transcript") or heard
            elif kind == "response.done":
                response = event.get("response") or {}
                output = response.get("output") or []
                text = "".join(part.get("text") or part.get("transcript") or ""
                               for item in output if item.get("type") == "message"
                               for part in item.get("content") or [])
                calls = [{"call_id": o.get("call_id"), "name": o.get("name"),
                          "arguments": o.get("arguments")} for o in output if o.get("type") == "function_call"]
                result = {"text": text.strip(), "function_calls": calls,
                          "status": response.get("status"), "usage": response.get("usage") or {},
                          "items": sent + [_replayable(o) for o in output]}
                if heard:
                    result["input_transcript"] = heard
                if pcm:
                    result["audio_wav"] = pcm_to_wav(bytes(pcm))
                    result["audio_seconds"] = round(len(pcm) / (2 * SAMPLE_RATE), 2)
                return result
        raise UpstreamError("realtime yanıtı zaman aşımına uğradı")


def _tool(tool: dict) -> dict:
    """Chat Completions biçimli araç tanımını da kabul eder."""
    fn = tool.get("function") if isinstance(tool.get("function"), dict) else tool
    if not fn.get("name"):
        raise InvalidInput("Araç tanımında `name` gerekli")
    return {"type": "function", "name": fn["name"], "description": fn.get("description") or "",
            "parameters": fn.get("parameters") or {"type": "object", "properties": {}}}


def _replayable(item: dict) -> dict:
    """Yanıt öğesini sonraki turda `conversation.item.create` ile geri yüklenebilir hale getirir."""
    if item.get("type") == "function_call":
        return {"type": "function_call", "call_id": item.get("call_id"), "name": item.get("name"),
                "arguments": item.get("arguments") or "{}"}
    content = [{"type": "output_text", "text": p.get("text") or p.get("transcript") or ""}
               for p in item.get("content") or []]
    return {"type": "message", "role": "assistant", "content": content}
