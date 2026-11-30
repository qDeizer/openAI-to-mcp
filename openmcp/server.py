"""Birleşik sunucu: API + MCP + web arayüzü tek süreçte, tek portta.

    /v1/*  (ve önek olmadan)   OpenAI/Anthropic uyumlu API, realtime WS
    /mcp                       MCP Streamable HTTP (stdio için `python -m openmcp mcp`)
    /, /voice, /api/*          web arayüzü (galeri, hesaplar, canlı ses)

    python -m openmcp serve --host 127.0.0.1 --port 8788
"""
from __future__ import annotations

import hmac
import logging
import os
import threading

from openmcp import __version__
from openmcp.container import Container
from openmcp.mcp import http as mcp_http
from openmcp.mcp.server import build as build_mcp
from openmcp.proxy import server as api
from openmcp.web import routes as web
from openmcp.web.http_app import Request, Response, Router, Stream, serve

_WEB_PREFIXES = ("/api/", "/img/", "/thumb/")
_WEB_PATHS = ("/", "/voice", "/favicon.ico")


class ApiKeyGuard:
    """`OPENMCP_API_KEY` (virgülle birden çok) tanımlıysa API ve MCP isteklerinde anahtar ister."""

    def __init__(self, keys: list[str]):
        self._keys = [k for k in keys if k]

    @classmethod
    def from_env(cls) -> "ApiKeyGuard":
        return cls([k.strip() for k in os.environ.get("OPENMCP_API_KEY", "").split(",")])

    @property
    def enabled(self) -> bool:
        return bool(self._keys)

    def __call__(self, r: Request) -> Response | None:
        if not self._keys or r.method == "OPTIONS" or r.path == "/health":
            return None
        supplied = _supplied_key(r)
        if any(hmac.compare_digest(supplied, key) for key in self._keys):
            return None
        return api.api_error(401, "Geçersiz ya da eksik API anahtarı")


def _supplied_key(r: Request) -> str:
    auth = r.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    for name in ("x-api-key", "api-key"):
        if r.headers.get(name):
            return r.headers[name].strip()
    for proto in r.headers.get("sec-websocket-protocol", "").split(","):
        proto = proto.strip()
        if proto.startswith("openai-insecure-api-key."):   # tarayıcı OpenAI Realtime istemcisi
            return proto.split(".", 1)[1]
    return r.arg("api_key")


class Mux:
    """Yolu web ya da API yönlendiricisine verir; her biri kendi hata biçimini korur."""

    def __init__(self, web_router: Router, api_router: Router):
        self._web, self._api = web_router, api_router

    def _pick(self, path: str) -> Router:
        return self._web if path in _WEB_PATHS or path.startswith(_WEB_PREFIXES) else self._api

    def dispatch(self, r: Request) -> Response | Stream:
        return self._pick(r.path).dispatch(r)

    def socket_for(self, r: Request):
        return self._pick(r.path).socket_for(r)

    def check(self, r: Request) -> Response | None:
        return self._pick(r.path).check(r)

    def error(self, status: int, message: str) -> Response:
        return self._api.error(status, message)


def build(c: Container, guard: ApiKeyGuard | None = None) -> Mux:
    guard = guard or ApiKeyGuard.from_env()
    api_router = api.build_router(c, guard).include(mcp_http.register(build_mcp(c)))
    return Mux(web.build_router(c), api_router)


def main(host: str = "127.0.0.1", port: int = 8788) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # Yalnız loopback'te dinlerken yerel dosya yolları kabul edilir (aynı makinedeki istemciler).
    container = Container(allow_local_paths=host in ("127.0.0.1", "localhost", "::1"))
    container.telemetry.startup()
    threading.Thread(target=container.gallery.prefetch_thumbnails, daemon=True).start()
    guard = ApiKeyGuard.from_env()
    base = f"http://{host}:{port}"
    banner = (f"openMCP {__version__}\n"
              f"  API   {base}/v1   (Anthropic: {base})\n"
              f"  MCP   {base}/mcp\n"
              f"  Web   {base}/   ·   canlı ses {base}/voice\n"
              f"  Anahtar: {'zorunlu (OPENMCP_API_KEY)' if guard.enabled else 'kapalı'}")
    try:
        serve(build(container, guard), host, port, cors=True, banner=banner)
    finally:
        container.close()
