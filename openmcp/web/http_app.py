"""`http.server` üzerinde küçük bir yönlendirici: rotalar işlevlere, işlevler yanıtlara.

Web arayüzü, API ve MCP aynı çatıyı kullanır. Akış (SSE) yanıtları `Stream` ile,
WebSocket rotaları `Router.ws` ile kaydedilir. `Router.guard` erişim denetimidir.
"""
from __future__ import annotations

import email.parser
import email.policy
import json
import logging
import mimetypes
import re
import socket
import traceback
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from openmcp.errors import AuthError, InvalidInput, OpenMCPError, UpstreamError
from openmcp.web.websocket import WebSocket, accept_key

log = logging.getLogger("openmcp.web")


@dataclass(frozen=True)
class Part:
    """multipart/form-data parçası."""
    name: str
    filename: str | None
    content_type: str
    data: bytes

    @property
    def text(self) -> str:
        return self.data.decode("utf-8", "replace")


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes
    params: dict[str, str] = field(default_factory=dict)

    def json(self) -> dict:
        if not self.body:
            return {}
        try:
            data = json.loads(self.body.decode("utf-8"))
        except ValueError:
            raise InvalidInput("Gövde geçerli JSON değil") from None
        if not isinstance(data, dict):
            raise InvalidInput("Gövde JSON nesnesi olmalı")
        return data

    def arg(self, name: str, default: str = "") -> str:
        return (self.query.get(name) or [default])[0]

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    @property
    def is_multipart(self) -> bool:
        return self.content_type == "multipart/form-data"

    def form(self) -> dict[str, list[Part]]:
        """multipart/form-data gövdesi: alan adı → parçalar (dosya ya da düz alan)."""
        if not self.is_multipart:
            raise InvalidInput("multipart/form-data bekleniyor")
        head = f"Content-Type: {self.headers['content-type']}\r\n\r\n".encode("latin-1")
        message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + self.body)
        fields: dict[str, list[Part]] = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if name:
                fields.setdefault(name, []).append(Part(
                    name, part.get_filename(), part.get_content_type(),
                    part.get_payload(decode=True) or b""))
        return fields


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def json(cls, payload, status: int = 200, headers: dict[str, str] | None = None) -> "Response":
        return cls(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   headers=dict(headers or {}))

    @classmethod
    def file(cls, path: Path, cache: str = "private, max-age=86400") -> "Response":
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if ctype.startswith("text/"):
            ctype += "; charset=utf-8"
        return cls(200, path.read_bytes(), ctype, {"Cache-Control": cache})


@dataclass
class Stream:
    """Akış yanıtı: `chunks` üretildikçe istemciye yazılır, bağlantı sonda kapanır."""
    chunks: Iterator[bytes]
    content_type: str = "text/event-stream"
    status: int = 200


Handler = Callable[[Request], "Response | Stream"]
SocketHandler = Callable[[Request, WebSocket], None]
ErrorMapper = Callable[[int, str], Response]
Guard = Callable[[Request], "Response | None"]


def default_error(status: int, message: str) -> Response:
    return Response.json({"error": message}, status)


class Router:
    def __init__(self, error_mapper: ErrorMapper = default_error, guard: Guard | None = None):
        self._routes: list[tuple[str, re.Pattern, Handler]] = []
        self._sockets: list[tuple[re.Pattern, SocketHandler]] = []
        self.error = error_mapper
        self.guard = guard

    @staticmethod
    def _compile(pattern: str) -> re.Pattern:
        """`pattern` içindeki `{ad}` parçaları tek yol bölümüyle eşleşir."""
        return re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", pattern) + "$")

    def add(self, method: str, pattern: str, handler: Handler) -> None:
        self._routes.append((method, self._compile(pattern), handler))

    def ws(self, pattern: str, handler: SocketHandler) -> None:
        self._sockets.append((self._compile(pattern), handler))

    def include(self, register: Callable[["Router"], None]) -> "Router":
        register(self)
        return self

    def check(self, request: Request) -> Response | None:
        """Erişim denetimi; geçerse None."""
        return self.guard(request) if self.guard else None

    def socket_for(self, request: Request) -> SocketHandler | None:
        for regex, handler in self._sockets:
            match = regex.match(request.path)
            if match:
                request.params = {k: urllib.parse.unquote(v) for k, v in match.groupdict().items()}
                return handler
        return None

    def dispatch(self, request: Request) -> Response | Stream:
        denied = self.check(request)
        if denied is not None:
            return denied
        allowed = False
        for method, regex, handler in self._routes:
            match = regex.match(request.path)
            if not match:
                continue
            allowed = True
            if method != request.method and not (method == "GET" and request.method == "HEAD"):
                continue
            request.params = {k: urllib.parse.unquote(v) for k, v in match.groupdict().items()}
            return self._guarded(handler, request)
        return self.error(405 if allowed else 404, "yöntem desteklenmiyor" if allowed else "yol yok")

    def _guarded(self, handler: Handler, request: Request) -> Response | Stream:
        try:
            return handler(request)
        except InvalidInput as exc:
            return self.error(400, str(exc))
        except AuthError as exc:
            return self.error(401, str(exc))
        except UpstreamError as exc:
            status = getattr(exc, "status", None)
            return self.error(status if status in (401, 403, 404, 409, 413, 429) else 502, str(exc))
        except OpenMCPError as exc:
            return self.error(500, str(exc))
        except Exception as exc:
            log.error("%s %s\n%s", request.method, request.path, traceback.format_exc())
            return self.error(500, f"{type(exc).__name__}: {exc}")


def make_handler(router: Router, *, cors: bool = False, max_body: int = 160 * 1024 * 1024):
    class RequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "openmcp"

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.address_string(), fmt % args)

        def _handle(self) -> None:
            parts = urllib.parse.urlsplit(self.path)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if length < 0 or length > max_body:
                self.close_connection = True
                return self._write(router.error(413, "gövde çok büyük ya da geçersiz"))
            request = Request(self.command, parts.path, urllib.parse.parse_qs(parts.query),
                              {k.lower(): v for k, v in self.headers.items()},
                              self.rfile.read(length) if length else b"")
            if request.headers.get("upgrade", "").lower() == "websocket":
                return self._upgrade(request)
            result = router.dispatch(request)
            if isinstance(result, Stream):
                return self._stream(result)
            self._write(result)

        def _upgrade(self, request: Request) -> None:
            self.close_connection = True
            handler = router.socket_for(request)
            denied = router.check(request) if handler else router.error(404, "yol yok")
            key = request.headers.get("sec-websocket-key")
            if denied is None and not key:
                denied = router.error(400, "Sec-WebSocket-Key yok")
            if denied is not None:
                return self._write(denied)
            self.send_response(101, "Switching Protocols")
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept_key(key))
            offered = [p.strip() for p in request.headers.get("sec-websocket-protocol", "").split(",")
                       if p.strip()]
            if offered:  # tarayıcı OpenAI istemcisi ["realtime", "openai-insecure-api-key.…"] yollar
                self.send_header("Sec-WebSocket-Protocol",
                                 "realtime" if "realtime" in offered else offered[0])
            self.end_headers()
            self.wfile.flush()
            ws = WebSocket(self.rfile, self.wfile)
            try:
                handler(request, ws)
            except Exception:
                log.error("WS %s\n%s", request.path, traceback.format_exc())
            finally:
                ws.close()

        def _cors_headers(self) -> None:
            if cors:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Access-Control-Expose-Headers", "*")

        def _write(self, response: Response) -> None:
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            self.send_header("Content-Length", str(len(response.body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("Cache-Control", "no-store")
            for name, value in response.headers.items():
                self.send_header(name, value)
            self._cors_headers()
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(response.body)

        def _stream(self, stream: Stream) -> None:
            # Bağlantı akış sonunda kapatılır: keep-alive ile bazı istemciler
            # son olaydan sonra beklemeye devam edip zaman aşımına düşüyor (ölçüldü).
            self.close_connection = True
            self.send_response(stream.status)
            self.send_header("Content-Type", stream.content_type)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self._cors_headers()
            self.end_headers()
            try:
                for chunk in stream.chunks:
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                log.info("istemci akışı kapattı: %s", self.path)

        def do_OPTIONS(self):
            self.send_response(204)
            self._cors_headers()
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _handle

    return RequestHandler


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: aynı portu ikinci süreç alamasın
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        elif hasattr(socket, "SO_REUSEADDR"):       # POSIX: yeniden başlatmada TIME_WAIT beklenmesin
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        super().server_bind()


def serve(router: Router, host: str, port: int, *, cors: bool = False, banner: str = "") -> None:
    try:
        server = Server((host, port), make_handler(router, cors=cors))
    except OSError as exc:
        raise SystemExit(f"{host}:{port} kullanılamıyor ({exc}). Başka bir süreç açık olabilir.")
    print(banner or f"http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nkapatıldı", flush=True)
    finally:
        server.server_close()
