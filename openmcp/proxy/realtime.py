"""OpenAI GA Realtime / Live uçları (kimlik ChatGPT hesabından, protokol değişmeden).

    WS   /v1/realtime?model=gpt-realtime        Realtime WebSocket (araç çağrısı, VAD, ses)
    WS   /v1/realtime?call_id=rtc_…             WebRTC çağrısının sideband kanalı
    POST /v1/realtime/calls                     WebRTC SDP takası (application/sdp ya da multipart)
    POST /v1/realtime/calls/{id}/{action}       accept | hangup | refer | reject
    POST /v1/live/sessions                      GA Live (gpt-live, istemci devretmeli; Hermes)
    POST /v1/realtime/turn                      tek tur (istek/yanıt): metin/ses + araçlar → yanıt
"""
from __future__ import annotations

import base64
import urllib.parse

from openmcp.audio import codec
from openmcp.container import Container
from openmcp.web.http_app import Request, Response, Router
from openmcp.web.websocket import WebSocket


def register(c: Container):
    def realtime_socket(r: Request, ws: WebSocket) -> None:
        c.relay.run(ws, r.query, account=r.arg("account") or None)

    def calls(r: Request) -> Response:
        status, body, ctype, location = c.voice.call(
            r.body, r.headers.get("content-type", "application/sdp"),
            urllib.parse.urlencode({k: v[0] for k, v in r.query.items() if k == "model"}))
        headers = {"Location": location} if location else {}
        return Response(status, body, ctype, headers)

    def call_action(r: Request) -> Response:
        status, body = c.voice.call_action(r.params["call_id"], r.params["action"], r.body)
        return Response(status, body or b"{}", "application/json")

    def live_sessions(r: Request) -> Response:
        status, data = c.voice.live(r.json())
        return Response.json(data, status)

    def turn(r: Request) -> Response:
        body = r.json()
        audio = None
        if body.get("audio"):
            raw = str(body["audio"])
            pcm, _ = codec.to_pcm(base64.b64decode(raw.split(",", 1)[-1]), body.get("audio_filename"))
            audio = pcm
        result = c.realtime_turn.run(text=body.get("text"), audio_pcm=audio,
                                     instructions=body.get("instructions"), voice=body.get("voice"),
                                     tools=body.get("tools"), items=body.get("items"),
                                     output=body.get("output") or "text",
                                     model=body.get("model") or "gpt-realtime")
        wav = result.pop("audio_wav", None)
        if wav:
            result["audio"] = {"format": "wav", "data": base64.b64encode(wav).decode()}
        return Response.json(result)

    def register_routes(router: Router) -> None:
        for prefix in ("/v1", ""):
            router.ws(f"{prefix}/realtime", realtime_socket)
            router.add("POST", f"{prefix}/realtime/calls", calls)
            router.add("POST", f"{prefix}/realtime/calls/{{call_id}}/{{action}}", call_action)
            router.add("POST", f"{prefix}/live/sessions", live_sessions)
            router.add("POST", f"{prefix}/realtime/turn", turn)
    return register_routes
