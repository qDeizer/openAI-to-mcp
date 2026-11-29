"""Sesli oturum araçları (OpenAI GA Live): oturum aç, devredilen işi yap, ses listesi.

Akış (ChatGPT'deki sesli mod gibi): istemci WebRTC offer üretir → `voice_session` answer
döndürür → ses istemci↔OpenAI arasında akar. Veri kanalında `session.delegation.created`
gelince istemci `voice_delegate` ile işi LLM'e (web araması açık) yaptırır ve sonucu
`session.commentary.append` ile ses modeline konuşturur.
"""
from __future__ import annotations

from openmcp.container import Container
from openmcp.errors import InvalidInput
from openmcp.mcp.protocol import Tool, schema
from openmcp.realtime.live import DEFAULT_INSTRUCTIONS, DEFAULT_LIVE_MODEL, DEFAULT_LIVE_VOICE, LIVE_VOICES

PROTOCOL = {
    "data_channel": "oai-events",
    "delegation_event": "session.delegation.created",
    "reply_event": {"type": "session.commentary.append", "delegation_id": "<id>", "content": "<metin>"},
    "transcripts": ["session.input_transcript.delta", "session.output_transcript.delta"],
    "close_event": {"type": "session.close"},
}


def tools(c: Container) -> list[Tool]:
    def session(args: dict) -> dict:
        result = c.voice.start_live(str(args.get("offer") or ""),
                                    voice=args.get("voice") or DEFAULT_LIVE_VOICE,
                                    instructions=args.get("instructions") or DEFAULT_INSTRUCTIONS,
                                    model=args.get("model") or DEFAULT_LIVE_MODEL,
                                    history=args.get("history"), account=args.get("account"))
        return {"ok": True, **result, "protocol": PROTOCOL}

    def delegate(args: dict) -> dict:
        request = str(args.get("request") or "").strip()
        if not request:
            raise InvalidInput("`request` gerekli")
        return {"ok": True, "text": c.delegation.run(
            request, session=str(args.get("session") or "default"),
            context=str(args.get("context") or ""), model=args.get("model"))}

    return [
        Tool("voice_session", "Canlı sesli oturum (GA Live) açar: WebRTC SDP offer → answer. "
             "Devredilen işler istemcide `voice_delegate` ile yapılır.",
             schema({"offer": {"type": "string", "description": "WebRTC SDP offer"},
                     "voice": {"type": "string", "enum": list(LIVE_VOICES), "default": DEFAULT_LIVE_VOICE},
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
             lambda args: {"live": list(LIVE_VOICES), "live_default": DEFAULT_LIVE_VOICE,
                           "tts": "speak aracının `voice` listesi"}),
    ]
