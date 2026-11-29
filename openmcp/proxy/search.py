"""Web araması ve derin araştırma uçları (9router `/v1/search` biçimi).

    POST /v1/search     {query, max_results, search_type: "web"|"deep", model}
                        → {provider, query, results: [{title, url, display_url, snippet,
                           position}], answer, usage, metrics, errors}
    POST /v1/research   {query, depth: deep|quick, model, stream}
                        → aynı biçim; `answer` kaynakçalı rapor. `stream: true` ise
                          SSE `research.delta` olayları ve sonda `research.completed`.
"""
from __future__ import annotations

import queue
import threading
import time

from openmcp.config import DEFAULT_CHAT_MODEL
from openmcp.container import Container
from openmcp.errors import InvalidInput
from openmcp.proxy.common import sse
from openmcp.web.http_app import Request, Response, Router, Stream


def _research_payload(query: str, result: dict, elapsed_ms: int) -> dict:
    results = result.get("results") or []
    return {"provider": "openai-deep-research", "query": query, "results": results,
            "answer": result.get("text") or None, "model": result.get("model"),
            "sources": result.get("sources") or [],
            "usage": {"queries_used": 1, "search_cost_usd": 0, **(result.get("usage") or {})},
            "metrics": {"response_time_ms": elapsed_ms, "upstream_latency_ms": elapsed_ms,
                        "total_results_available": len(results)},
            "errors": []}


def register(c: Container):
    def search(r: Request) -> Response:
        body = r.json()
        query = str(body.get("query") or body.get("q") or "").strip()
        if not query:
            raise InvalidInput("`query` gerekli")
        if body.get("search_type") == "deep" or body.get("depth") == "deep":
            return research(r)
        try:
            limit = max(1, min(20, int(body.get("max_results") or 5)))
        except (TypeError, ValueError):
            raise InvalidInput("`max_results` sayı olmalı") from None
        kwargs = {"max_results": limit, "account": body.get("account")}
        if body.get("model"):
            kwargs["model"] = str(body["model"])
        return Response.json(c.chat.search(query, **kwargs))

    def research(r: Request) -> Response | Stream:
        body = r.json()
        query = str(body.get("query") or body.get("q") or "").strip()
        if not query:
            raise InvalidInput("`query` gerekli")
        depth = "quick" if body.get("depth") == "quick" else "deep"
        model = str(body.get("model") or DEFAULT_CHAT_MODEL)
        started = time.monotonic()

        def run(on_delta=None) -> dict:
            result = c.chat.research(query, depth=depth, model=model, account=body.get("account"),
                                     on_delta=on_delta)
            return _research_payload(query, result, int((time.monotonic() - started) * 1000))

        if not body.get("stream"):
            return Response.json(run())
        return Stream(_stream_research(run))

    def register_routes(router: Router) -> None:
        for prefix in ("/v1", ""):
            router.add("POST", f"{prefix}/search", search)
            router.add("POST", f"{prefix}/web/search", search)
            router.add("POST", f"{prefix}/research", research)
    return register_routes


def _stream_research(run):
    """Araştırmayı arka planda çalıştırır, metin parçalarını SSE olarak akıtır."""
    events: queue.Queue = queue.Queue()

    def worker() -> None:
        try:
            events.put(("done", run(lambda text: events.put(("delta", text)))))
        except Exception as exc:
            events.put(("error", str(exc)))

    threading.Thread(target=worker, daemon=True, name="research").start()
    while True:
        try:
            kind, value = events.get(timeout=15)
        except queue.Empty:
            yield b": keep-alive\n\n"
            continue
        if kind == "delta":
            yield sse({"type": "research.delta", "delta": value}, event="research.delta")
        elif kind == "done":
            yield sse({"type": "research.completed", **value}, event="research.completed")
            return
        else:
            yield sse({"type": "error", "error": {"message": value}}, event="error")
            return
