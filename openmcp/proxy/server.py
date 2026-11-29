"""OpenAI ve Anthropic uyumlu API: Codex modellerini ve medya yeteneklerini harness'lere açar.

    GET  /v1/models                    model listesi
    POST /v1/chat/completions          OpenAI Chat Completions (akış, araçlar, görsel/dosya,
                                       reasoning_effort, max_tokens, response_format, web_search)
    POST /v1/responses                 Responses biçimi (ham geçiş)
    POST /v1/messages                  Anthropic Messages (Claude Code)
    POST /v1/messages/count_tokens     yaklaşık token sayımı
    + medya (proxy.media), arama (proxy.search), realtime (proxy.realtime),
      kullanım/hesap/ajan (proxy.account)

Kimlik etkin openMCP hesabından gelir. `OPENMCP_API_KEY` tanımlıysa istekler bu anahtarı
(`Authorization: Bearer`, `x-api-key` ya da `api-key`) taşımalıdır.
"""
from __future__ import annotations

import time
import uuid

from openmcp.codex.events import Completed, TextDelta, ToolCallReady
from openmcp.codex.models import resolve_model
from openmcp.container import Container
from openmcp.proxy import account, anthropic, media, openai_chat, realtime, search
from openmcp.proxy.common import prime, sse
from openmcp.web.http_app import Request, Response, Router, Stream

TIMEOUT = 600


def api_error(status: int, message: str) -> Response:
    # OpenAI istemcileri error.message, Anthropic istemcileri type + error.type okur.
    kind = {400: "invalid_request_error", 401: "authentication_error", 404: "not_found_error",
            429: "rate_limit_error"}.get(status, "api_error")
    return Response.json({"type": "error", "error": {"type": kind, "message": message}}, status)


def register_chat(c: Container):
    def events(request: dict):
        return c.responses.stream(request, timeout=TIMEOUT)

    def models(r: Request) -> Response:
        now = int(time.time())
        return Response.json({"object": "list", "data": [
            {"id": m, "object": "model", "created": now, "owned_by": "openai"}
            for m in c.models.advertised()]})

    def chat_completions(r: Request) -> Response | Stream:
        body = r.json()
        request = openai_chat.to_responses(body)
        model = str(body.get("model") or request["model"])
        if body.get("stream"):
            return Stream(openai_chat.stream(model, prime(events(request)),
                                             openai_chat.wants_usage(body)))
        return Response.json(openai_chat.completion(model, events(request)))

    def messages(r: Request) -> Response | Stream:
        body = r.json()
        request = anthropic.to_responses(body)
        model = str(body.get("model") or request["model"])
        if body.get("stream"):
            return Stream(anthropic.stream(model, prime(events(request))))
        return Response.json(anthropic.message(model, events(request)))

    def responses(r: Request) -> Response | Stream:
        body = r.json()
        request = {k: v for k, v in body.items() if k not in ("stream", "store", "previous_response_id")}
        request["model"] = resolve_model(body.get("model"))
        if body.get("stream"):
            raw = prime(c.responses.stream_raw(request, timeout=TIMEOUT))
            return Stream(sse(event, event=event.get("type")) for event in raw)
        return Response.json(_response_object(request["model"], events(request)))

    def register_routes(router: Router) -> None:
        router.add("GET", "/health", lambda r: Response.json({"ok": True}))
        for prefix in ("/v1", ""):
            router.add("GET", f"{prefix}/models", models)
            router.add("POST", f"{prefix}/chat/completions", chat_completions)
            router.add("POST", f"{prefix}/responses", responses)
            router.add("POST", f"{prefix}/messages", messages)
            router.add("POST", f"{prefix}/messages/count_tokens",
                       lambda r: Response.json(anthropic.count_tokens(r.json())))
    return register_routes


def build_router(c: Container, guard=None) -> Router:
    """Yalnız API rotaları (OpenAI/Anthropic biçimli hatalar)."""
    router = Router(api_error, guard)
    for module in (media, search, realtime, account):
        router.include(module.register(c))
    return router.include(register_chat(c))


def _response_object(model: str, events) -> dict:
    """Akışsız `/v1/responses` yanıtı: metin ve araç çağrıları `output` içinde."""
    output, text, done = [], [], None
    for event in events:
        if isinstance(event, TextDelta):
            text.append(event.text)
        elif isinstance(event, ToolCallReady):
            output.append({"type": "function_call", "call_id": event.call.id,
                           "name": event.call.name, "arguments": event.call.arguments_raw})
        elif isinstance(event, Completed):
            done = event
    if text:
        output.insert(0, {"type": "message", "role": "assistant",
                          "content": [{"type": "output_text", "text": "".join(text)}]})
    return {"id": (done and done.response_id) or f"resp_{uuid.uuid4().hex}", "object": "response",
            "created_at": int(time.time()), "model": model,
            "status": "incomplete" if done and done.incomplete_reason else "completed",
            "output": output, "usage": done.usage if done else {}}


def main(host: str = "127.0.0.1", port: int = 8788) -> None:
    """Geriye uyumluluk: `proxy` artık birleşik sunucuyu başlatır."""
    from openmcp.server import main as serve_all
    serve_all(host, port)
