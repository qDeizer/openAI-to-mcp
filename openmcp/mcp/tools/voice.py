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

from openmcp.audio import codec
from openmcp.audio.realtime import VOICE_ALIASES
from openmcp.audio.realtime import VOICES as TTS_VOICES
from openmcp.container import Container
from openmcp.errors import InvalidInput
from openmcp.mcp.protocol import Tool, ToolResult, schema
from openmcp.mcp.tools.media import _audio_source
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

    def realtime(args: dict) -> ToolResult:
        audio = None
        if args.get("audio"):
            data, name = _audio_source(str(args["audio"]))
            audio = codec.to_pcm(data, name)[0]
        result = c.realtime_turn.run(text=args.get("text"), audio_pcm=audio,
                                     instructions=args.get("instructions"), voice=args.get("voice"),
                                     tools=args.get("tools"), items=args.get("items"),
                                     output=args.get("output") or "text",
                                     model=args.get("model") or "gpt-realtime")
        wav = result.pop("audio_wav", None)
        out = ToolResult.json(result)
        return out.binary("audio", wav, "audio/wav") if wav else out

    def with_audio(result: dict) -> ToolResult:
        wav = result.pop("audio_wav", None)
        out = ToolResult.json(result)
        return out.binary("audio", wav, "audio/wav") if wav else out

    def rt_open(args: dict) -> ToolResult:
        return with_audio(c.realtime_sessions.open(
            model=args.get("model") or "gpt-realtime", instructions=args.get("instructions"),
            voice=args.get("voice"), tools=args.get("tools"), output=args.get("output") or "text",
            account=args.get("account")))

    def rt_send(args: dict) -> ToolResult:
        audio = None
        if args.get("audio"):
            data, name = _audio_source(str(args["audio"]))
            audio = codec.to_pcm(data, name)[0]
        return with_audio(c.realtime_sessions.send(
            str(args["session_id"]), text=args.get("text"), audio_pcm=audio,
            function_outputs=args.get("function_outputs"), events=args.get("events"),
            respond=args.get("respond", True), wait_for=args.get("wait_for", "response.done"),
            timeout=float(args.get("timeout") or 90)))

    return [
        Tool("realtime_open", "Kalıcı realtime oturumu açar (sunucu WebSocket'i açık tutar; bağlam "
             "çağrılar boyunca korunur, 10 dk boşta kalınca kapanır). `session_id` döner.",
             schema({"instructions": {"type": "string"}, "voice": {"type": "string"},
                     "tools": {"type": "array", "items": {"type": "object"},
                               "description": "[{name, description, parameters}]"},
                     "output": {"type": "string", "enum": ["text", "audio"], "default": "text"},
                     "model": {"type": "string"}, "account": {"type": "string"}}),
             rt_open),
        Tool("realtime_send", "Açık realtime oturumuna metin, ses, araç sonucu ya da ham GA olayları "
             "yollar; `wait_for` olayı (varsayılan response.done) gelene dek yanıtı toplar: metin, "
             "ses, function_calls, transkript.",
             schema({"session_id": {"type": "string"}, "text": {"type": "string"},
                     "audio": {"type": "string", "description": "Ses: yol, data URL ya da base64"},
                     "function_outputs": {"type": "array", "items": {"type": "object"},
                                          "description": "[{call_id, output}]"},
                     "events": {"type": "array", "items": {"type": "object"},
                                "description": "Ham GA istemci olayları (session.update vb.)"},
                     "respond": {"type": "boolean", "default": True},
                     "wait_for": {"type": "string", "default": "response.done"},
                     "timeout": {"type": "number", "default": 90}}, ["session_id"]),
             rt_send),
        Tool("realtime_close", "Realtime oturumunu kapatır.",
             schema({"session_id": {"type": "string"}}, ["session_id"]),
             lambda args: c.realtime_sessions.close(str(args["session_id"]))),
        Tool("realtime", "Realtime modelle tek tur (istek/yanıt): metin ya da ses girdisi, isteğe "
             "bağlı araçlar. Model araç çağırırsa `function_calls` döner; sonuçları "
             "{type: function_call_output, call_id, output} olarak dönen `items`'a ekleyip yeniden "
             "çağır. `output: audio` sesi de döndürür.",
             schema({"text": {"type": "string"},
                     "audio": {"type": "string", "description": "Ses: yol, data URL ya da base64"},
                     "instructions": {"type": "string"},
                     "tools": {"type": "array", "items": {"type": "object"},
                               "description": "[{name, description, parameters}]"},
                     "items": {"type": "array", "items": {"type": "object"},
                               "description": "Önceki turun `items`'ı + function_call_output'lar"},
                     "output": {"type": "string", "enum": ["text", "audio"], "default": "text"},
                     "voice": {"type": "string"}, "model": {"type": "string"}}),
             realtime),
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
        Tool("voice_hangup", "voice_session ile açılan realtime çağrısını kapatır (session_id = rtc_…).",
             schema({"session_id": {"type": "string"}}, ["session_id"]),
             lambda args: {"status": c.voice.call_action(str(args["session_id"]), "hangup")[0]}),
        Tool("voices", "Sesli oturum ve TTS ses listeleri.", schema({}),
             lambda args: {"realtime": list(REALTIME_VOICES), "live": list(LIVE_VOICES),
                           "default": DEFAULT_LIVE_VOICE, "tts": list(TTS_VOICES),
                           "tts_aliases": VOICE_ALIASES, "tts_formats": list(codec.OUTPUT_FORMATS)}),
    ]
