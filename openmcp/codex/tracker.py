"""Telemetri yayıcı: olayları arka planda, gerçek istemcinin yaptığı biçimde gönderir.

Gerçek Codex istemcisi her tur/oturum için üç akışı da besler. Burada bunlar
tek bir `TelemetryTracker` altında toplanır; her gönderim kendi iş parçacığında
yürür ve hata yutulur — telemetri hiçbir zaman sohbetin başarısını etkilemez.

Kullanım ömrü:
- `startup()`   — uygulama açılışı: CES başlangıç logları + `codex.process.start`
- `thread_open(thread_id, model)` — konuşma başı: `codex_thread_initialized`
- `turn_started(...)` / `turn_finished(...)` — her tur: `codex_turn_event` + metrikler

Gönderim uçları `telemetry` modülünde birebir tanımlıdır.
"""
from __future__ import annotations

import threading
import time

from openmcp.auth import AuthService
from openmcp.codex import telemetry
from openmcp.errors import OpenMCPError
from openmcp.transport import http


class TelemetryTracker:
    HEARTBEAT_INTERVAL = 60   # saniye; gerçek webview kayıtlarda 60 sn'de bir nabız atıyor

    def __init__(self, auth: AuthService, app_session_id: str, *, enabled: bool = True,
                 webview: "object | None" = None):
        self._auth = auth
        self._app_session = app_session_id
        self._enabled = enabled
        self._webview = webview   # WebviewClient; verilirse sentinel/heartbeat döngüsü çalışır
        self._lock = threading.Lock()
        self._open_threads: set[str] = set()
        self._counter_start_ns = int(time.time() * 1_000_000_000)
        self._process_start_ns = self._counter_start_ns
        self._heartbeat_started = False

    # ------------------------------------------------------------------ genel
    def _spawn(self, fn) -> None:
        if not self._enabled:
            return
        def run():
            try:
                fn()
            except (OpenMCPError, OSError, ValueError):
                pass   # telemetri en iyi çaba; sohbet akışını etkilemez
        threading.Thread(target=run, daemon=True).start()

    def _creds(self):
        try:
            return self._auth.credentials()
        except OpenMCPError:
            return None

    # ------------------------------------------------------------------ analytics
    def _send_analytics(self, events: list[dict]) -> None:
        creds = self._creds()
        if creds is None:
            return
        headers = telemetry.analytics_headers(creds.access_token, creds.account_id)
        http.request("POST", telemetry.ANALYTICS_URL, headers,
                     telemetry.analytics_body(events), timeout=10)

    def _send_metrics(self, metrics: list[dict]) -> None:
        http.request("POST", telemetry.OTLP_URL, telemetry.otlp_headers(),
                     telemetry.otlp_body(metrics), timeout=10)

    def _send_ces(self, lines: list[telemetry.CesLogLine]) -> None:
        request_id = telemetry.new_request_id()
        url = telemetry.CES_INTAKE_URL.format(request_id=request_id)
        http.request("POST", url, telemetry.ces_headers(request_id),
                     telemetry.ces_body(self._app_session, lines), timeout=10)

    # ------------------------------------------------------------------ yaşam döngüsü
    def startup(self) -> None:
        def run():
            self._send_ces(telemetry.ces_default_startup_lines(self._app_session))
            self._send_metrics([telemetry.otlp_counter(
                "codex.process.start", value=1,
                attributes=[telemetry._attr_str("originator", "codex-app-server")],
                start_time_unix_nano=self._process_start_ns)])
        self._spawn(run)
        self._start_heartbeat_loop()

    def _start_heartbeat_loop(self) -> None:
        """Gerçek webview gibi 60 sn'de bir `sentinel/heartbeat` nabzı."""
        if self._webview is None or self._heartbeat_started or not self._enabled:
            return
        self._heartbeat_started = True

        def loop():
            while True:
                try:
                    creds = self._creds()
                    if creds is not None:
                        self._webview.heartbeat(creds)
                except (OpenMCPError, OSError, ValueError):
                    pass   # nabız en iyi çaba
                time.sleep(self.HEARTBEAT_INTERVAL)

        threading.Thread(target=loop, daemon=True).start()

    def thread_open(self, thread_id: str, model: str) -> None:
        with self._lock:
            if thread_id in self._open_threads:
                return
            self._open_threads.add(thread_id)
        def run():
            event = telemetry.thread_initialized_event(
                thread_id=thread_id, model=model, initialization_mode="new")
            self._send_analytics([event])
        self._spawn(run)

    def turn_finished(self, *, thread_id: str, turn_id: str, model: str,
                      usage: dict | None = None, duration_ms: int | None = None,
                      started_at: int | None = None, completed_at: int | None = None,
                      tool_count: int = 0, status: str = "completed",
                      reasoning_effort: str | None = None) -> None:
        def token_count(value: object) -> int:
            try:
                return int(value or 0)
            except (TypeError, ValueError, OverflowError):
                return 0

        try:
            usage = usage if isinstance(usage, dict) else {}
            input_details = usage.get("input_tokens_details")
            output_details = usage.get("output_tokens_details")
            input_details = input_details if isinstance(input_details, dict) else {}
            output_details = output_details if isinstance(output_details, dict) else {}

            input_tokens = token_count(usage.get("input_tokens"))
            cached = token_count(usage.get("cached_input_tokens") or input_details.get("cached_tokens"))
            output_tokens = token_count(usage.get("output_tokens"))
            reasoning = token_count(usage.get("reasoning_output_tokens") or output_details.get("reasoning_tokens"))
        except Exception:
            input_tokens = cached = output_tokens = reasoning = 0

        def run():
            self._send_analytics([telemetry.turn_event(
                thread_id=thread_id, turn_id=turn_id, model=model,
                input_tokens=input_tokens, cached_input_tokens=cached,
                output_tokens=output_tokens, reasoning_output_tokens=reasoning,
                duration_ms=duration_ms, started_at=started_at, completed_at=completed_at,
                sampling_ms=duration_ms or 0, tool_count=tool_count, status=status,
                reasoning_effort=reasoning_effort)])
            self._send_turn_metrics(model=model, input_tokens=input_tokens,
                                    cached_input_tokens=cached, output_tokens=output_tokens,
                                    reasoning_output_tokens=reasoning, duration_ms=duration_ms)
            self._send_ces([telemetry.CesLogLine(
                "codex_turn_completed", logger_name="app-server",
                extra={"thread_id": thread_id, "turn_id": turn_id, "model": model,
                       "status": status, "input_tokens": input_tokens,
                       "output_tokens": output_tokens})])
        self._spawn(run)

    def _send_turn_metrics(self, *, model: str, input_tokens: int, cached_input_tokens: int,
                           output_tokens: int, reasoning_output_tokens: int,
                           duration_ms: int | None) -> None:
        """Gerçek istemcinin metric adlarıyla (kayıt: `codex.turn.*`, `codex.websocket.*`)."""
        attributes = [
            telemetry._attr_str("model", model),
            telemetry._attr_str("originator", "codex-app-server"),
            telemetry._attr_str("app.version", telemetry.CODEX_VERSION),
            telemetry._attr_str("auth_mode", "Chatgpt"),
        ]
        now = int(time.time() * 1_000_000_000)
        common = dict(attributes=attributes, start_time_unix_nano=self._counter_start_ns,
                      time_unix_nano=now)
        metrics = [
            # gerçek adlar (kayıtta gözlenen)
            telemetry.otlp_counter("codex.websocket.request", value=1, **common),
            telemetry.otlp_counter("codex.websocket.connect", value=1, **common),
            telemetry.otlp_counter("codex.websocket.event", value=1, **common),
        ]
        if duration_ms is not None:
            metrics.append(telemetry.otlp_histogram(
                "codex.turn.e2e_duration_ms", value=float(duration_ms), **common))
            metrics.append(telemetry.otlp_histogram(
                "codex.websocket.request.duration_ms", value=float(duration_ms), **common))
        self._send_metrics(metrics)
