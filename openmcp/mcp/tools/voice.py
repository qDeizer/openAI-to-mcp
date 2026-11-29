"""Sesli oturum araçları: oturum aç, devredilen işi yap, ses listesi.

Akış (ChatGPT'deki sesli mod gibi): istemci WebRTC offer üretir → `voice_session` answer
döndürür → ses istemci↔OpenAI arasında akar.
    mode=realtime (varsayılan)  devretme sunucuda: ses modeli `ask_assistant` aracını çağırır,
                                sunucu sideband'de LLM'e (web araması açık) yaptırıp konuşturur.
    mode=live                   GA Live: veri kanalında `session.delegation.created` gelince
                                istemci `voice_delegate` ile işi yaptırır ve
                                `session.commentary.append` ile konuşturur.
"""
from __future__ import annotations

from openmcp.container import Container
from openmcp.errors import InvalidInput
from openmcp.mcp.protocol import Tool, schema
from openmcp.realtime.live import (DEFAULT_INSTRUCTIONS, DEFAULT_LIVE_MODEL, DEFAULT_LIVE_VOICE,
                                   LIVE_VOICES, REALTIME_VOICES)

PROTOCOL = {
    "data_channel": "oai-events",
    "delegation_event": "session.delegation.created",
    "reply_event": {"type": "session.commentary.append", "delegation_id": "<id>", "content": "<metin>"},
    "transcripts": ["session.input_transcript.delta", "session.output_transcript.delta"],
    "close_event": {"type": "session.close"},
}


def tools(c: Container) -> list[Tool]:
    def session(args: dict) -> dict:
        common = {"voice": args.get("voice") or DEFAULT_LIVE_VOICE, "history": args.get("history"),
                  "instructions": args.get("instructions") or DEFAULT_INSTRUCTIONS,
                  "account": args.get("account")}
        if args.get("mode") == "live":
            result = c.voice.start_live(str(args.get("offer") or ""),
                                        model=args.get("model") or DEFAULT_LIVE_MODEL, **common)
            return {"ok": True, **result, "events": PROTOCOL}
        return {"ok": True, **c.voice.start_realtime(str(args.get("offer") or ""), **common)}

    def delegate(args: dict) -> dict:
        request = str(args.get("request") or "").strip()
        if not request:
            raise InvalidInput("`request` gerekli")
        return {"ok": True, "text": c.delegation.run(
            request, session=str(args.get("session") or "default"),
            context=str(args.get("context") or ""), model=args.get("model"))}

    return [
        Tool("voice_session", "Canlı sesli oturum açar: WebRTC SDP offer → answer. Varsayılan "
             "`realtime` modunda araç işleri sunucuda yapılır; `live` modunda istemci "
             "`voice_delegate` ile yapar.",
             schema({"offer": {"type": "string", "description": "WebRTC SDP offer"},
                     "mode": {"type": "string", "enum": ["realtime", "live"], "default": "realtime"},
                     "voice": {"type": "string", "default": DEFAULT_LIVE_VOICE,
                               "description": "realtime: " + ", ".join(REALTIME_VOICES)},
                     "model": {"type": "string", "default": DEFAULT_LIVE_MODEL},
                     "instructions": {"type": "string"},
                     "history": {"type": "array", "items": {"type": "object"},
                                 "description": "Önceki sohbet: [{type: message, role, content}]"},
                     "account": {"type": "string"}}, ["offer"]),
             session),
        Tool("voice_delegate", "Sesli oturumdan devredilen işi LLM'e (web araması açık) yaptırır; "
             "sesli okunacak kısa düz metin döndürür. Aynı `session` bağlamı korur.",
             schema({"request": {"type": "string"},
                     "context": {"type": "string", "description": "Son konuşulanlar"},
                     "session": {"type": "string"}, "model": {"type": "string"}}, ["request"]),
             delegate),
        Tool("voices", "Sesli oturum ve TTS ses listeleri.", schema({}),
             lambda args: {"realtime": list(REALTIME_VOICES), "live": list(LIVE_VOICES),
                           "default": DEFAULT_LIVE_VOICE, "tts": "speak aracının `voice` listesi"}),
    ]
