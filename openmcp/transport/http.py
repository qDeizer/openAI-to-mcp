"""Başlık sırasını ve harf büyüklüğünü koruyan küçük HTTPS istemcisi.

`urllib` başlıkları yeniden sıralar ve büyük harfe çevirir; uç noktalar
istemciyi başlıklarından tanıdığı için burada `http.client` doğrudan
kullanılır. HTTPS_PROXY / ALL_PROXY ortam değişkenleri desteklenir.
"""
from __future__ import annotations

import gzip
import http.client
import json
import os
import ssl
import urllib.parse
import zlib
from dataclasses import dataclass, field
from typing import Iterator

from openmcp.errors import UpstreamError

Headers = list[tuple[str, str]]


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes
    set_cookies: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def text(self, limit: int | None = None) -> str:
        data = self.body if limit is None else self.body[:limit]
        return data.decode("utf-8", "replace")

    def json(self):
        try:
            return json.loads(self.body.decode("utf-8"))
        except ValueError:
            raise UpstreamError(f"JSON olmayan yanıt: {self.text(300)}", self.status) from None


def proxy_url() -> str | None:
    for var in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        if os.environ.get(var):
            return os.environ[var]
    return None


def _connect(host: str, timeout: float) -> http.client.HTTPSConnection:
    ctx = ssl.create_default_context()
    proxy = proxy_url()
    if proxy:
        parts = urllib.parse.urlsplit(proxy)
        if parts.hostname:
            conn = http.client.HTTPSConnection(parts.hostname, parts.port or 8080,
                                               timeout=timeout, context=ctx)
            conn.set_tunnel(host, 443)
            return conn
    return http.client.HTTPSConnection(host, 443, timeout=timeout, context=ctx)


def _decompress(raw: bytes, encoding: str) -> bytes:
    encoding = encoding.strip().lower()
    if not encoding or encoding == "identity":
        return raw
    if encoding == "gzip":
        return gzip.decompress(raw)
    if encoding == "deflate":
        return zlib.decompress(raw)
    if encoding == "zstd":
        try:
            from compression import zstd  # Python 3.14+
        except ModuleNotFoundError:
            raise UpstreamError("Yanıt zstd sıkıştırılmış; Python 3.14+ gerekir") from None
        return zstd.decompress(raw)
    raise UpstreamError(f"Desteklenmeyen sıkıştırma: {encoding}")


def _send(method: str, url: str, headers: Headers, body: bytes | None,
          timeout: float) -> tuple[http.client.HTTPSConnection, http.client.HTTPResponse]:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    names = {name.lower() for name, _ in headers}
    final = list(headers)
    if "host" not in names:
        final.append(("host", host))
    if body is not None and "content-length" not in names:
        final.append(("content-length", str(len(body))))

    conn = _connect(host, timeout)
    try:
        conn.putrequest(method, path or "/", skip_host=True, skip_accept_encoding=True)
        for name, value in final:
            conn.putheader(name, value)
        conn.endheaders(body)
        return conn, conn.getresponse()
    except (OSError, http.client.HTTPException) as exc:
        conn.close()
        raise UpstreamError(f"{host} bağlantı hatası: {exc}") from None


def request(method: str, url: str, headers: Headers, body: bytes | None = None,
            timeout: float = 60) -> HttpResponse:
    """İsteği gönderir, yanıtı tamamen okuyup çözülmüş olarak döndürür."""
    conn, resp = _send(method, url, headers, body, timeout)
    try:
        raw = resp.read()
    except (OSError, http.client.HTTPException) as exc:
        raise UpstreamError(f"yanıt okunamadı: {exc}") from None
    finally:
        conn.close()
    hdrs = {k.lower(): v for k, v in resp.getheaders()}
    return HttpResponse(status=resp.status, headers=hdrs,
                        body=_decompress(raw, hdrs.get("content-encoding", "")),
                        set_cookies=resp.headers.get_all("Set-Cookie") or [])


def stream_lines(method: str, url: str, headers: Headers, body: bytes | None = None,
                 timeout: float = 180) -> Iterator[str]:
    """Akış yanıtını satır satır verir (SSE). 2xx dışı yanıtta UpstreamError."""
    conn, resp = _send(method, url, headers, body, timeout)
    try:
        if not 200 <= resp.status < 300:
            detail = resp.read(800).decode("utf-8", "replace")
            raise UpstreamError(f"HTTP {resp.status}: {detail}", resp.status)
        for raw in resp:
            yield raw.decode("utf-8", "replace").rstrip("\r\n")
    finally:
        conn.close()


def parse_set_cookies(lines: list[str]) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for line in lines:
        name, _, value = line.split(";", 1)[0].partition("=")
        if name.strip():
            cookies[name.strip()] = value.strip()
    return cookies
