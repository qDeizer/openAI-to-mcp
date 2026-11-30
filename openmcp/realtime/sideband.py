"""Sunucu tarafı devretme: WebRTC realtime çağrısının sideband kanalında araç döngüsü.

OpenAI'nin ses ajanı kalıbı (Realtime + function tools + sideband): istemci yalnızca sesi
taşır; ses modeli iş gerektiren istekte `ask_assistant` aracını çağırır, sunucu bunu
`wss://…/v1/realtime?call_id=` kanalında yakalar, LLM'e (araçlar/web araması) yaptırır ve
`function_call_output` + `response.create` ile sonucu konuşturur. ChatGPT sesli modundaki
"ses + LLM aynı sohbette" deneyimi, istemcide hiçbir mantık gerektirmeden.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter
from collections.abc import Callable

from openmcp.realtime.upstream import RealtimeUpstream

log = logging.getLogger("openmcp.sideband")

ASSISTANT_TOOL = {
    "type": "function", "name": "ask_assistant",
    "description": ("Bilgi, güncel veri, web araması, hesap, araştırma ya da bir işlem gerektiren "
                    "her istekte çağır. Arka plandaki asistan işi yapar ve sonucu döndürür."),
    "parameters": {"type": "object", "properties": {
        "request": {"type": "string", "description": "Kullanıcının isteği, bağlamıyla birlikte tam cümle"}},
        "required": ["request"]},
}

Delegate = Callable[[str, str], str]   # (istek, oturum) -> sesli okunacak sonuç

# Teşhis: oturum sonunda sayılır (kesilme = asistanın sözü yarıda kaldı).
_WATCHED = {"input_audio_buffer.speech_started": "konuşma", "conversation.item.truncated": "kesilme",
            "response.done": "yanıt", "response.function_call_arguments.done": "araç",
            "error": "hata"}


def history_items(history: list | None) -> list[dict]:
    """Live/Chat biçimli geçmiş → realtime `conversation.item.create` öğeleri."""
    items = []
    for message in history or []:
        if not isinstance(message, dict):
            continue
        role = "assistant" if message.get("role") == "assistant" else "user"
        content = message.get("content")
        text = content if isinstance(content, str) else " ".join(
            str(p.get("text") or "") for p in content or [] if isinstance(p, dict))
        if text.strip():
            items.append({"type": "message", "role": role, "content": [
                {"type": "output_text" if role == "assistant" else "input_text", "text": text}]})
    return items


class SidebandAgent:
    def __init__(self, upstream: RealtimeUpstream, delegate: Delegate):
        self._up = upstream
        self._delegate = delegate

    def attach(self, call_id: str, history: list | None = None, account: str | None = None) -> None:
        threading.Thread(target=self._run, args=(call_id, history, account), daemon=True,
                         name=f"sideband-{call_id[-8:]}").start()

    def _run(self, call_id: str, history: list | None, account: str | None) -> None:
        stats: Counter = Counter()
        started = time.monotonic()
        try:
            with self._up.connect(f"call_id={call_id}", account) as ws:
                for item in history_items(history):
                    ws.send(json.dumps({"type": "conversation.item.create", "item": item}))
                for raw in ws:
                    event = json.loads(raw)
                    kind = event.get("type", "")
                    if kind in _WATCHED:
                        stats[_WATCHED[kind]] += 1
                    if kind == "error":
                        log.info("sideband %s hata: %s", call_id[-8:], str(event.get("error"))[:200])
                    if (kind == "response.function_call_arguments.done"
                            and event.get("name") == ASSISTANT_TOOL["name"]):
                        threading.Thread(target=self._answer, args=(ws, call_id, event),
                                         daemon=True).start()
        except Exception as exc:  # çağrı kapanınca kanal da kapanır; olağan
            log.debug("sideband %s kanal: %s", call_id, exc)
        log.info("sesli oturum %s bitti: %d sn, %s", call_id[-8:], int(time.monotonic() - started),
                 ", ".join(f"{k}={v}" for k, v in sorted(stats.items())) or "olay yok")

    def _answer(self, ws, call_id: str, event: dict) -> None:
        try:
            request = str(json.loads(event.get("arguments") or "{}").get("request") or "").strip()
        except ValueError:
            request = ""
        started = time.monotonic()
        try:
            result = self._delegate(request, call_id) if request else "İstek anlaşılamadı."
        except Exception as exc:
            result = f"Görev başarısız oldu: {exc}"
        log.info("sesli oturum %s araç %.1f sn: %s", call_id[-8:], time.monotonic() - started,
                 request[:80])
        try:
            ws.send(json.dumps({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": event.get("call_id"),
                "output": result[:6000]}}, ensure_ascii=False))
            ws.send(json.dumps({"type": "response.create"}))
        except Exception as exc:
            log.info("sideband %s yanıt gönderilemedi: %s", call_id, exc)
