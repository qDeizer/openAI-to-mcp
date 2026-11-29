"""OpenAI GA Realtime / Live uçları (kimlik ChatGPT hesabından, protokol değişmeden).

    WS   /v1/realtime?model=gpt-realtime        Realtime WebSocket (araç çağrısı, VAD, ses)
    WS   /v1/realtime?call_id=rtc_…             WebRTC çağrısının sideband kanalı
    POST /v1/realtime/calls                     WebRTC SDP takası (application/sdp ya da multipart)
    POST /v1/realtime/calls/{id}/{action}       accept | hangup | refer | reject
    POST /v1/live/sessions                      GA Live (gpt-live, istemci devretmeli; Hermes)
"""
from __future__ import annotations

import urllib.parse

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

    def register_routes(router: Router) -> None:
        for prefix in ("/v1", ""):
            router.ws(f"{prefix}/realtime", realtime_socket)
            router.add("POST", f"{prefix}/realtime/calls", calls)
            router.add("POST", f"{prefix}/realtime/calls/{{call_id}}/{{action}}", call_action)
            router.add("POST", f"{prefix}/live/sessions", live_sessions)
    return register_routes
