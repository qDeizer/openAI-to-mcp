"""Realtime sesli oturum araçları: oturum aç, iş devret, kapat."""
from __future__ import annotations

from openmcp.container import Container
from openmcp.errors import InvalidInput
from openmcp.mcp.protocol import Tool, schema
from openmcp.voice.broker import DEFAULT_INSTRUCTIONS, DEFAULT_VOICE, VOICES


def tools(c: Container) -> list[Tool]:
    def session(args: dict) -> dict:
        return {"ok": True, **c.voice.start(str(args.get("offer") or ""),
                                            voice=args.get("voice") or DEFAULT_VOICE,
                                            instructions=args.get("instructions") or DEFAULT_INSTRUCTIONS)}

    def delegate(args: dict) -> dict:
        request = str(args.get("request") or "").strip()
        if not request:
            raise InvalidInput("`request` gerekli")
        return {"ok": True, "text": c.delegation.run(request)}

    def stop(args: dict) -> dict:
        c.voice.stop(str(args.get("threadId") or "").strip() or None)
        return {"ok": True}

    return [
        Tool("voice_session", "Realtime sesli oturum açar. İstemci WebRTC SDP offer üretir, dönen "
             "`answer` ile bağlanır; ses istemci↔OpenAI arasında doğrudan akar.",
             schema({"offer": {"type": "string", "description": "WebRTC SDP offer"},
                     "voice": {"type": "string", "enum": list(VOICES), "default": DEFAULT_VOICE},
                     "instructions": {"type": "string"}}, ["offer"]),
             session),
        Tool("voice_delegate", "Sesli oturumdan devredilen işi modele yaptırır; sonucu sesli "
             "okunacak düz metin olarak döndürür.",
             schema({"request": {"type": "string"}}, ["request"]), delegate),
        Tool("voice_stop", "Sesli oturumu kapatır.",
             schema({"threadId": {"type": "string"}}), stop),
        Tool("voices", "Sesli oturum ses listesi.", schema({}),
             lambda args: {"voices": list(VOICES), "default": DEFAULT_VOICE}),
    ]
