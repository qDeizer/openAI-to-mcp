"""MCP Streamable HTTP taşıması (spec 2025-06-18): `POST /mcp` JSON-RPC, yanıt JSON.

Sunucu akış (SSE) başlatmaz; `GET /mcp` 405 döner, istemciler bunu "sunucu bildirimi yok"
olarak yorumlar. `initialize` yanıtı `Mcp-Session-Id` taşır; oturum durumsuzdur.
"""
from __future__ import annotations

import json
import uuid

from openmcp.mcp.protocol import McpServer
from openmcp.web.http_app import Request, Response, Router


def register(server: McpServer, path: str = "/mcp"):
    def post(r: Request) -> Response:
        try:
            payload = json.loads(r.body.decode("utf-8") or "null")
        except ValueError:
            return Response.json({"jsonrpc": "2.0", "id": None,
                                  "error": {"code": -32700, "message": "geçersiz JSON"}}, 400)
        messages = payload if isinstance(payload, list) else [payload]
        replies = [reply for m in messages if isinstance(m, dict)
                   for reply in [server.handle(m)] if reply is not None]
        headers = {}
        if any(isinstance(m, dict) and m.get("method") == "initialize" for m in messages):
            headers["Mcp-Session-Id"] = r.headers.get("mcp-session-id") or uuid.uuid4().hex
        if not replies:
            return Response(202, b"", "application/json", headers)
        return Response.json(replies if isinstance(payload, list) else replies[0], headers=headers)

    def register_routes(router: Router) -> None:
        router.add("POST", path, post)
        router.add("GET", path, lambda r: Response.json(
            {"error": "SSE akışı yok; JSON-RPC için POST kullanın"}, 405, {"Allow": "POST, DELETE"}))
        router.add("DELETE", path, lambda r: Response(200, b"", "application/json"))
    return register_routes
