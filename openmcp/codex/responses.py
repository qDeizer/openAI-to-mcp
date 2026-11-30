"""Codex Responses ucu (`/backend-api/codex/responses`) istemcisi.

İki taşıma vardır ve ikisi de aynı ham olayları üretir:
- WebSocket: masaüstü uygulamasının kullandığı yol (`openai-beta: responses_websockets`).
- SSE: HTTP akışı (Codex CLI yolu).

`transport="auto"` önce WebSocket'i dener; hiçbir olay gelmeden başarısız
olursa SSE'ye düşer. 401/403'te token zorla yenilenip bir kez daha denenir.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from openmcp.auth import AuthService, Credentials
from openmcp.codex.attestation import AttestationStrategy
from openmcp.codex.environment import CodexEnvironment, SessionIds
from openmcp.codex.events import (TERMINAL_EVENTS, Citation, Completed, EventParser, ReasoningDelta,
                                  StreamEvent, TextDelta, ToolCall, ToolCallReady)
from openmcp.errors import InvalidInput, TransportUnavailable, UpstreamError
from openmcp.transport import http
from openmcp.transport.identity import CLI, CODEX_VERSION, DESKTOP, RESPONSES_WS_BETA
from openmcp.util.ids import uuid7

if TYPE_CHECKING:
    from openmcp.codex.tracker import TelemetryTracker

HTTP_URL = "https://chatgpt.com/backend-api/codex/responses"
WS_URL = "wss://chatgpt.com/backend-api/codex/responses"
TRANSPORTS = ("auto", "ws", "sse")


class _AuthRejected(Exception):
    """Uç 401/403 döndü; token yenilenip yeniden denenebilir."""


@dataclass
class ChatResult:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    response_id: str | None = None
    transport: str | None = None
    citations: list[Citation] = field(default_factory=list)
    reasoning: str = ""

    def to_dict(self) -> dict:
        out = {"text": self.text, "response_id": self.response_id,
               "usage": self.usage, "transport": self.transport}
        if self.tool_calls:
            out["tool_calls"] = [c.to_dict() for c in self.tool_calls]
        if self.citations:
            out["citations"] = [c.to_dict() for c in self.citations]
        if self.reasoning:
            out["reasoning"] = self.reasoning
        return out


class Transport(Protocol):
    name: str

    attestation: "AttestationStrategy | None"

    def events(self, request: dict, creds: Credentials, session_id: str,
               timeout: float) -> Iterator[dict]: ...


def _attestation_header(transport, creds: Credentials) -> tuple[str, str] | None:
    """`x-oai-attestation` başlığını üretir; her sohbet isteğine eklenir.

    Rust çekirdeği bu başlığı yalnız ChatGPT (OAuth plan) kimliğinde üretir
    (`ModelProvider::supports_attestation`); ham API anahtarında hiç eklenmez.
    Değer, kapı açıkken native DeviceCheck'in bulunmadığı platformlarda gerçek
    istemci gibi `error_code` zarfına düşer — biçimsel olarak geçerli kalır.
    """
    strategy = getattr(transport, "attestation", None)
    if strategy is None or not creds.is_chatgpt:
        return None
    value = strategy.header(chatgpt_auth=True)
    return ("x-oai-attestation", value) if value else None


# ---------------------------------------------------------------------- taşımalar

class SseTransport:
    name = "sse"

    def __init__(self, attestation: "AttestationStrategy | None" = None):
        self.attestation = attestation

    def events(self, request: dict, creds: Credentials, session_id: str,
               timeout: float) -> Iterator[dict]:
        headers = creds.auth_headers() + [
            ("content-type", "application/json"),
            ("accept", "text/event-stream"),
            ("originator", CLI.originator),
            ("user-agent", CLI.user_agent),
            ("version", CODEX_VERSION),
        ]
        attestation = _attestation_header(self, creds)
        if attestation:
            headers.append(attestation)
        if creds.cookies:
            headers.append(("cookie", creds.cookie_header()))
        body = json.dumps({**request, "stream": True}, ensure_ascii=False).encode("utf-8")
        terminal_seen = False
        try:
            for line in http.stream_lines("POST", HTTP_URL, headers, body, timeout):
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    event = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict) and event.get("type") in TERMINAL_EVENTS:
                    terminal_seen = True
                yield event
        except UpstreamError as exc:
            if exc.status in (401, 403):
                raise _AuthRejected() from exc
            raise
        if not terminal_seen:
            raise UpstreamError("stream ended without terminal event")


@dataclass
class _LiveConversation:
    """Açık tutulan konuşma bağlantısı; sunucu son yanıtın durumunu bu bağlantıda saklar."""
    ws: object
    input: list
    response_id: str
    used: float = field(default_factory=time.monotonic)
    lock: threading.Lock = field(default_factory=threading.Lock)


_ECHO_ITEMS = ("function_call", "custom_tool_call", "reasoning")


def _has_files(items: list) -> bool:
    return any(part.get("type") == "input_file"
               for item in items if isinstance(item.get("content"), list)
               for part in item["content"] if isinstance(part, dict))


def _delta(previous: list, current: list) -> list | None:
    """Önceki turun girdisinden ve modelin geri yansıtılan çıktısından sonra gelen yeni öğeler.

    Geçmiş önceki girdiyle aynı başlamıyorsa (istemci düzenlemiş, sıkıştırmış) ya da yeni
    öğe yoksa None döner; o zaman tam istek yeni bağlantıyla gider.
    """
    if len(current) <= len(previous) or current[:len(previous)] != previous:
        return None
    rest = current[len(previous):]
    while rest and (rest[0].get("type") in _ECHO_ITEMS
                    or (rest[0].get("type") == "message" and rest[0].get("role") == "assistant")):
        rest = rest[1:]
    return rest or None


class WebSocketTransport:
    """Masaüstü uygulamasının akışı (MITM kayıtlarıyla doğrulandı):

    1. El sıkışma, turn-metadata'da `request_kind: "prewarm"` taşır.
    2. Önce `generate: false` ve boş `input` ile ön ısıtma çerçevesi gider.
    3. Aynı bağlantıda gerçek tur, `request_kind: "turn"` ve yeni bir turn_id ile gider.
    4. Bağlantı konuşma boyunca açık kalır; sonraki turlar `previous_response_id` ve
       yalnızca yeni girdi öğeleriyle gider. Kayıtlarda bu turlar ~%99 önbellek isabeti
       alıyor; tam geçmişi her seferinde yeni bağlantıyla göndermek ~%60'ta kalıyor (ölçüldü).
    """
    name = "ws"
    BETA_FEATURES = "remote_compaction_v2"
    IDLE_SECONDS = 240
    MAX_LIVE = 64

    def __init__(self, env: CodexEnvironment, *, prewarm: bool = True, reuse: bool = True,
                 attestation: "AttestationStrategy | None" = None):
        self._env = env
        self.prewarm = prewarm
        self.reuse = reuse
        self.attestation = attestation
        self._live: dict[str, _LiveConversation] = {}
        self._live_lock = threading.Lock()

    def events(self, request: dict, creds: Credentials, session_id: str,
               timeout: float) -> Iterator[dict]:
        try:
            from websockets.exceptions import WebSocketException
        except ImportError:
            raise TransportUnavailable("websockets paketi yok") from None
        deadline = time.monotonic() + timeout
        live = self._claim(session_id)
        if live is not None:
            delta = _delta(live.input, request.get("input", []))
            started = False
            try:
                if delta is None or _has_files(delta):
                    raise UpstreamError("açık bağlantıda devam edilemez")
                live.ws.send(self._frame(request, session_id, prewarm=False,
                                         previous=live.response_id, delta=delta))
                for event in self._receive(live.ws, deadline, WebSocketException):
                    started = True
                    yield event
                if self._remember(live, request, event):
                    live.lock.release()
                else:
                    self._close(session_id, live)
                return
            except (UpstreamError, WebSocketException, OSError):
                self._close(session_id, live)
                if started:
                    raise
            except BaseException:
                self._close(session_id, live)
                raise
        yield from self._fresh(request, creds, session_id, deadline, WebSocketException)

    def _fresh(self, request: dict, creds: Credentials, session_id: str, deadline: float,
               ws_error) -> Iterator[dict]:
        from websockets.exceptions import InvalidStatus
        from websockets.sync.client import connect

        from openmcp.transport.websocket import OrderedHandshakeConnection

        model, effort = _model_effort(request)
        # Ön ısıtılmış bağlantıda dosya (input_file) içeren tur sunucu tarafından kapatılıyor (ölçüldü).
        prewarm = self.prewarm and not _has_files(request.get("input", []))
        try:
            ws = connect(WS_URL, additional_headers=self._headers(model, effort, creds, session_id,
                                                                  prewarm=prewarm),
                         user_agent_header=None, open_timeout=30, max_size=None,
                         create_connection=OrderedHandshakeConnection)
        except InvalidStatus as exc:
            if exc.response.status_code in (401, 403):
                raise _AuthRejected() from exc
            raise UpstreamError(f"WebSocket reddedildi: HTTP {exc.response.status_code}",
                                exc.response.status_code) from None
        except (OSError, TimeoutError, ws_error) as exc:
            raise TransportUnavailable(f"WebSocket bağlanamadı: {exc}") from None

        kept = False
        try:
            if prewarm:
                ws.send(self._frame(request, session_id, prewarm=True))
                for event in self._receive(ws, deadline, ws_error):
                    if event.get("type") == "response.failed":
                        raise UpstreamError(f"ön ısıtma reddedildi: {str(event)[:300]}")
            ws.send(self._frame(request, session_id, prewarm=False))
            # Yanıt başlamadan (response.created) kopan bağlantı taşıma hatasıdır: auto modda SSE denenir.
            # O ana kadarki üst bilgi olayları (rate_limits, metadata) bekletilip sonra iletilir.
            pending: list[dict] | None = []
            try:
                for event in self._receive(ws, deadline, ws_error):
                    if pending is not None:
                        pending.append(event)
                        if event.get("type") not in ("response.created", *TERMINAL_EVENTS):
                            continue
                        held, pending = pending, None
                        yield from held[:-1]
                    if self.reuse and event.get("type") == "response.completed":
                        kept = self._keep(session_id, ws, request, event)
                    yield event
            except UpstreamError as exc:
                if pending is not None:
                    raise TransportUnavailable(f"WebSocket yanıt başlamadan kapandı: {exc}") from None
                raise
        finally:
            if not kept:
                ws.close()

    # ------------------------------------------------------------------ bağlantı havuzu
    def _claim(self, session_id: str) -> "_LiveConversation | None":
        """Konuşmanın açık bağlantısını kilitleyip verir; yoksa ya da meşgulse None.
        Uzun süre boşta kalan bağlantılar burada kapatılır."""
        with self._live_lock:
            now = time.monotonic()
            for sid, conv in list(self._live.items()):
                if now - conv.used > self.IDLE_SECONDS and conv.lock.acquire(blocking=False):
                    del self._live[sid]
                    conv.ws.close()
            live = self._live.get(session_id)
            if live is None or not live.lock.acquire(blocking=False):
                return None
            return live

    def _keep(self, session_id: str, ws, request: dict, event: dict) -> bool:
        response_id = (event.get("response") or {}).get("id")
        with self._live_lock:
            if not response_id or session_id in self._live or len(self._live) >= self.MAX_LIVE:
                return False
            self._live[session_id] = _LiveConversation(ws, list(request.get("input", [])), response_id)
        return True

    @staticmethod
    def _remember(live: "_LiveConversation", request: dict, event: dict) -> bool:
        """Başarılı turdan sonra bağlantının durumunu günceller; tur tamamlanmadıysa False."""
        response_id = (event.get("response") or {}).get("id")
        if event.get("type") != "response.completed" or not response_id:
            return False
        live.input = list(request.get("input", []))
        live.response_id = response_id
        live.used = time.monotonic()
        return True

    def _close(self, session_id: str, live: "_LiveConversation") -> None:
        with self._live_lock:
            if self._live.get(session_id) is live:
                del self._live[session_id]
        try:
            live.ws.close()
        except Exception:
            pass

    @staticmethod
    def _receive(ws, deadline: float, ws_error) -> Iterator[dict]:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise UpstreamError("yanıt zaman aşımına uğradı")
            try:
                event = json.loads(ws.recv(timeout=remaining))
            except TimeoutError:
                raise UpstreamError("yanıt zaman aşımına uğradı") from None
            except ws_error as exc:
                raise UpstreamError(f"WebSocket koptu: {exc}") from None
            yield event
            if event.get("type") in TERMINAL_EVENTS:
                return

    def _headers(self, model: str, effort: str, creds: Credentials, session_id: str, *,
                 prewarm: bool) -> list[tuple[str, str]]:
        """Kayıttaki sıra: cookie, hesap, yetki, istemci kimliği, oturum, metadata, beta."""
        headers = [("cookie", creds.cookie_header())] if creds.cookies else []
        if creds.account_id:
            headers.append(("chatgpt-account-id", creds.account_id))
        metadata = self._turn_metadata(session_id, model, effort, turn_id="" if prewarm else uuid7())
        final = headers + [
            ("authorization", f"Bearer {creds.access_token}"),
            ("user-agent", DESKTOP.user_agent),
            ("originator", DESKTOP.originator),
            ("version", CODEX_VERSION),
            ("x-codex-beta-features", self.BETA_FEATURES),
            ("x-client-request-id", session_id),
            ("session-id", session_id),
            ("thread-id", session_id),
            ("x-codex-window-id", f"{session_id}:0"),
            ("x-codex-turn-metadata", json.dumps(metadata, separators=(",", ":"))),
            ("x-codex-routing-hint", f"model={model}"),
        ]
        attestation = _attestation_header(self, creds)
        if attestation:
            final.append(attestation)
        final.append(("openai-beta", RESPONSES_WS_BETA))
        return final

    def _turn_metadata(self, sid: str, model: str, effort: str, *, turn_id: str) -> dict:
        """Kayıttaki alan sırası. Ön ısıtmada turn_id boş; gerçek turda
        root_turn_id, turn_trigger ve turn_started_at_unix_ms eklenir."""
        meta = {
            "installation_id": self._env.installation_id(), "session_id": sid, "thread_id": sid,
            "agent_name": "/root", "turn_id": turn_id, "window_id": f"{sid}:0", "window_number": 0,
            "context_window_id": str(uuid.uuid4()),
            "request_kind": "turn" if turn_id else "prewarm",
            "history_initialization": "new",
        }
        if turn_id:
            meta["root_turn_id"] = turn_id
        meta["thread_source"] = "user"
        if turn_id:
            meta["turn_trigger"] = "composer"
        meta.update({"sandbox": "none", "sandbox_mode": "danger-full-access",
                     "auto_review_enabled": False, "node_repl_auto_review_required": True,
                     "node_repl_disabled": False})
        if turn_id:
            meta["turn_started_at_unix_ms"] = int(time.time() * 1000)
        meta.update({"analytics_enabled": True, "model": model, "reasoning_effort": effort})
        return meta

    def _frame(self, request: dict, sid: str, *, prewarm: bool, previous: str | None = None,
               delta: list | None = None) -> str:
        """`response.create` çerçevesi — anahtar sırası ve varsayılanlar kayıttaki gibi."""
        model, effort = _model_effort(request)
        turn_id = "" if prewarm else uuid7()
        metadata = json.dumps(self._turn_metadata(sid, model, effort, turn_id=turn_id),
                              separators=(",", ":"))
        frame = {"type": "response.create", "model": model, "stream": True}
        if previous:
            frame["previous_response_id"] = previous
        frame["input"] = [] if prewarm else (request.get("input", []) if delta is None else delta)
        for key in ("tools", "tool_choice", "parallel_tool_calls", "reasoning", "store", "include",
                    "prompt_cache_key", "text"):
            if key in request:
                frame[key] = request[key]
        frame.update({k: v for k, v in request.items() if k not in frame and k != "client_metadata"})
        if prewarm:
            frame["generate"] = False
        frame["client_metadata"] = {
            "turn_id": turn_id, "x-codex-ws-stream-request-start-ms": str(int(time.time() * 1000)),
            "mcp_attribution": json.dumps({"status": "none"}, separators=(",", ":")),
            "x-codex-turn-metadata": metadata,
            "x-codex-installation-id": self._env.installation_id(),
            "x-codex-window-id": f"{sid}:0",
            "ws_request_header_x_openai_internal_codex_responses_lite": "true",
            "guardian_credits_requested": "true",
            "session_id": sid, "thread_id": sid,
            **({"root_turn_id": turn_id} if turn_id else {}),
        }
        return json.dumps(frame, ensure_ascii=False)


def _has_hosted_tools(request: dict) -> bool:
    return any(isinstance(t, dict) and t.get("type") not in ("function", "custom")
               for t in request.get("tools") or [])


def _model_effort(request: dict) -> tuple[str, str]:
    return str(request.get("model") or ""), (request.get("reasoning") or {}).get("effort") or "medium"


# ---------------------------------------------------------------------- istemci

class ResponsesClient:
    def __init__(self, auth: AuthService, env: CodexEnvironment, session_ids: SessionIds,
                 telemetry: "TelemetryTracker | None" = None,
                 policy: "Callable[[dict], dict] | None" = None):
        self._auth = auth
        self._policy = policy   # model ayarları (effort, limit, izinler); tek uygulama noktası
        self._session_ids = session_ids
        self._telemetry = telemetry
        self._conversations: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()
        attestation = AttestationStrategy(app_session_id=env.app_session_id())
        self._transports: dict[str, Transport] = {
            "ws": WebSocketTransport(env, attestation=attestation),
            "sse": SseTransport(attestation=attestation),
        }

    def stream(self, request: dict, *, account: str | None = None, transport: str = "auto",
               timeout: float = 300) -> Iterator[StreamEvent]:
        """Sade olay akışı: TextDelta, ToolCallReady ve en sonda Completed."""
        for _, event in self._stream(request, account, transport, timeout):
            yield event

    def complete(self, request: dict, *, account: str | None = None, transport: str = "auto",
                 timeout: float = 300, on_delta: Callable[[str], None] | None = None) -> ChatResult:
        result = ChatResult()
        parts: list[str] = []
        thoughts: list[str] = []
        for used, event in self._stream(request, account, transport, timeout):
            result.transport = used
            if isinstance(event, TextDelta):
                parts.append(event.text)
                if on_delta:
                    on_delta(event.text)
            elif isinstance(event, ReasoningDelta):
                thoughts.append(event.text)
            elif isinstance(event, Citation):
                result.citations.append(event)
            elif isinstance(event, ToolCallReady):
                result.tool_calls.append(event.call)
            elif isinstance(event, Completed):
                result.response_id, result.usage = event.response_id, event.usage
        result.text = "".join(parts)
        result.reasoning = "".join(thoughts)
        return result

    def stream_raw(self, request: dict, *, account: str | None = None, transport: str = "auto",
                   timeout: float = 300) -> Iterator[dict]:
        """Uçtan gelen ham Responses olayları (ham geçiş proxy'si için)."""
        for _, event in self._raw(request, account, transport, timeout):
            yield event

    # ------------------------------------------------------------------ iç
    def _stream(self, request: dict, account: str | None, transport: str,
                timeout: float) -> Iterator[tuple[str, StreamEvent]]:
        parser = EventParser()
        for used, raw in self._raw(request, account, transport, timeout):
            for event in parser.feed(raw):
                yield used, event

    def _raw(self, request: dict, account: str | None, transport: str,
             timeout: float) -> Iterator[tuple[str, dict]]:
        if transport not in TRANSPORTS:
            raise InvalidInput(f"Geçersiz taşıma: {transport} ({', '.join(TRANSPORTS)})")
        # Barındırılan araçlar (web_search…) WS üzerinde hiç olay döndürmüyor (ölçüldü: 90 sn
        # sessizlik, aynı istek SSE'de 4 sn). `auto` bu isteklerde doğrudan SSE kullanır.
        if transport == "auto":
            order = ["sse"] if _has_hosted_tools(request) else ["ws", "sse"]
        else:
            order = [transport]
        if self._policy:
            request = self._policy(request)
        request = self._normalize(request)
        session_id = self._conversation_id(request, account)
        request.setdefault("prompt_cache_key", session_id)   # kayıttaki gibi: anahtar = oturum
        model, effort = _model_effort(request)
        turn_id = uuid7()
        started_ms = int(time.time() * 1000)
        if self._telemetry:
            self._telemetry.thread_open(session_id, model)
        completed = False
        try:
            for index, name in enumerate(order):
                started = False
                terminal_seen = False
                try:
                    for event in self._with_auth_retry(self._transports[name], request, account,
                                                       session_id, timeout):
                        started = True
                        kind = event.get("type")
                        if kind in TERMINAL_EVENTS:
                            terminal_seen = True
                        if kind == "response.completed":
                            completed = True
                            self._emit_turn(session_id, turn_id, model, effort,
                                            event.get("response") or {}, started_ms)
                        yield name, event
                    if not terminal_seen:
                        raise UpstreamError("stream ended without terminal event")
                    return
                except TransportUnavailable:
                    if started or index == len(order) - 1:
                        raise
        finally:
            if self._telemetry and not completed:
                self._emit_turn(session_id, turn_id, model, effort, {}, started_ms,
                                status="interrupted")

    def _emit_turn(self, thread_id: str, turn_id: str, model: str, effort: str | None,
                   response: dict, started_ms: int, status: str = "completed") -> None:
        if self._telemetry is None:
            return
        usage = response.get("usage") or {}
        completed_ms = int(time.time() * 1000)
        tool_count = sum(1 for item in response.get("output") or []
                         if item.get("type") in ("function_call", "custom_tool_call",
                                                 "web_search_call", "image_generation_call"))
        self._telemetry.turn_finished(
            thread_id=thread_id, turn_id=turn_id, model=model, usage=usage,
            duration_ms=completed_ms - started_ms, started_at=started_ms // 1000,
            completed_at=completed_ms // 1000, tool_count=tool_count, status=status,
            reasoning_effort=effort)

    def _with_auth_retry(self, transport: Transport, request: dict, account: str | None,
                         session_id: str, timeout: float) -> Iterator[dict]:
        for attempt in range(2):
            creds = self._auth.credentials(account, force=attempt > 0)
            try:
                yield from transport.events(request, creds, session_id, timeout)
                return
            except _AuthRejected:
                if attempt:
                    raise UpstreamError("kimlik reddedildi (401/403)", 401) from None

    @staticmethod
    def _normalize(request: dict) -> dict:
        """Kayıttaki istemcinin gönderdiği biçime getirir.

        Üst düzey `instructions` önek önbelleğini tamamen devre dışı bırakıyor
        (ölçüldü: aynı sistem istemiyle 4 tur boyunca cached_tokens = 0). Gerçek
        istemci gibi `developer` mesajı olarak girdinin başına konur; böylece
        ikinci turdan itibaren önek önbellekten gelir.
        """
        clean = {k: v for k, v in request.items() if v is not None}
        instructions = clean.pop("instructions", None)
        if instructions:
            clean["input"] = [{"type": "message", "role": "developer",
                               "content": [{"type": "input_text", "text": instructions}]},
                              *clean.get("input", [])]
        reasoning = dict(clean.get("reasoning") or {})
        reasoning.setdefault("effort", "medium")
        reasoning.setdefault("context", "all_turns")
        clean["reasoning"] = reasoning
        for key, value in DEFAULTS.items():
            clean.setdefault(key, value)
        return clean

    def _conversation_id(self, request: dict, account: str | None) -> str:
        """Konuşma başına kararlı oturum kimliği (UUIDv7, gerçek istemcideki gibi).

        Konuşmanın değişmeyen çapası — baştaki developer mesajları ve ilk kullanıcı
        mesajı — özetlenir; aynı konuşmanın her turu aynı `prompt_cache_key`,
        `session-id` ve `thread-id`'yi taşır. Hesap başına tek anahtar, eşzamanlı
        konuşmalarda aynı anahtarı aşırı yükleyip önbellek taşmasına yol açar.
        """
        anchor = []
        for item in request.get("input", []):
            if item.get("type") != "message":
                continue
            anchor.append(item)
            if item.get("role") == "user":
                break
        digest = hashlib.sha256(json.dumps([self._session_ids.get(account), request.get("model"), anchor],
                                           ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        with self._lock:
            sid = self._conversations.pop(digest, None) or uuid7()
            self._conversations[digest] = sid
            while len(self._conversations) > MAX_CONVERSATIONS:
                self._conversations.popitem(last=False)
        return sid


# Kayıttaki masaüstü istemcisinin her istekte gönderdiği varsayılanlar.
DEFAULTS = {
    "tool_choice": "auto",
    "parallel_tool_calls": False,
    "store": False,
    "include": ["reasoning.encrypted_content"],
    "text": {"verbosity": "low"},
}
MAX_CONVERSATIONS = 2000
