"""Codex telemetri uçlarına birebir uyumlu istek üreticileri.

Gerçek Codex masaüstü uygulaması üç ayrı telemetri akışı gönderiyor; openMCP
bunları da göndererek uçtan uca aynı izi bırakır:

1. **Analytics olayları** — `POST /backend-api/codex/analytics-events/events`,
   `{"events":[{"event_type":..., "event_params":{...}}]}`, ChatGPT bearer'ı ile.
   Üretim: `codex-rs/analytics/src/events.rs` (struct'lar birebir).
2. **CES telemetri günlüğü** — `POST chat.openai.com/ces/v1/telemetry/intake`,
   `Content-Type: text/plain`, gövde NDJSON debug log satırları (her satır bir
   JSON nesnesi). Üretim: Electron renderer `@datadog/browser-logs` benzeri zarf.
3. **OTLP metrics** — `POST ab.chatgpt.com/otlp/v1/metrics`,
   `statsig-api-key` başlıklı OTLP/JSON (`resourceMetrics`). Üretim:
   `codex-rs/otel` (`STATSIG_OTLP_HTTP_ENDPOINT`, `STATSIG_API_KEY`).

Tüm zaman/gövde biçimleri kayıttan (imgcli/mitm/raw) ve açık kaynak Rust'tan
alındı. Hiçbiri auth veya istek başarısı için zorunlu değil; kayıtta da yoksa
istek düşmüyor — burada da en iyi çaba ile gönderilir, hata yutulur.
"""
from __future__ import annotations

import json
import os
import platform
import time
import uuid
from dataclasses import dataclass, field
from typing import Iterable

from openmcp.transport.identity import CODEX_VERSION, DESKTOP, DESKTOP_APP_VERSION


# ---------------------------------------------------------------------- uçlar

ANALYTICS_URL = "https://chatgpt.com/backend-api/codex/analytics-events/events"
CES_INTAKE_URL = ("https://chat.openai.com/ces/v1/telemetry/intake"
                  "?ddforward=%2Fapi%2Fv2%2Flogs%3Fddsource%3Dbrowser"
                  "%26dd-api-key%3Ddummy-token%26dd-evp-origin%3Dbrowser"
                  "%26dd-request-id%3D{request_id}")
OTLP_URL = "https://ab.chatgpt.com/otlp/v1/metrics"

# Codex'in **herkese açık** istemci anahtarı (openai/codex `codex-rs/otel/src/config.rs`
# içinde gömülü; gizli anahtar değil). Yine de ortam değişkeniyle ezilebilir.
STATSIG_API_KEY = os.environ.get(
    "OPENMCP_STATSIG_KEY", "client-MkRuleRQBd6qakfnDYqJVR9JuXcY57Ljly3vi5JVUIO")
OTEL_USER_AGENT = "OTel-OTLP-Exporter-Rust/0.31.0"


# ---------------------------------------------------------------------- ortak meta

def _os_name() -> str:
    return {"windows": "windows", "darwin": "macos", "linux": "linux"}.get(
        platform.system().lower(), platform.system().lower() or "unknown")


def _os_version() -> str:
    return platform.version() or "10.0.19044"


def _arch() -> str:
    machine = (platform.machine() or "x86_64").lower()
    return {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64",
            "aarch64": "aarch64"}.get(machine, machine)


def runtime_metadata() -> dict:
    """`CodexRuntimeMetadata` — her olayda tekrarlanır."""
    return {
        "codex_rs_version": CODEX_VERSION,
        "runtime_os": _os_name(),
        "runtime_os_version": _os_version(),
        "runtime_arch": _arch(),
    }


def app_server_client_metadata() -> dict:
    """`CodexAppServerClientMetadata` — masaüstü uygulaması kimliği."""
    return {
        "product_client_id": "Codex Desktop",
        "client_name": "Codex Desktop",
        "client_version": DESKTOP_APP_VERSION,
        "rpc_transport": "stdio",
        "experimental_api_enabled": True,
    }


# ---------------------------------------------------------------------- analytics olayları

def thread_initialized_event(*, thread_id: str, model: str, created_at: int | None = None,
                             initialization_mode: str = "new") -> dict:
    """`codex_thread_initialized` — yeni/открыт konuşma başında."""
    return {
        "event_type": "codex_thread_initialized",
        "event_params": {
            "thread_id": thread_id,
            "session_id": thread_id,
            "app_server_client": app_server_client_metadata(),
            "runtime": runtime_metadata(),
            "model": model,
            "ephemeral": False,
            "is_worktree": None,
            "thread_source": None,
            "initialization_mode": initialization_mode,
            "subagent_source": None,
            "parent_thread_id": None,
            "forked_from_thread_id": None,
            "created_at": int(created_at if created_at is not None else time.time() * 1000),
        },
    }


def _critical_path_disabled() -> dict:
    """`TurnCriticalPath::Disabled` → tüm alanlar null (ölçüm yok, sıfır değil)."""
    return {
        "critical_path_status": "disabled",
        "critical_path_duration_ms": None,
        "critical_path_inference_ms": None,
        "critical_path_sampling_ms": None,
        "critical_path_compaction_ms": None,
        "critical_path_auto_review_ms": None,
        "critical_path_auto_review_overhead_ms": None,
        "critical_path_user_wait_ms": None,
        "critical_path_tools_ms": None,
        "critical_path_overhead_ms": None,
        "critical_path_unknown_ms": None,
    }


def turn_event(*, thread_id: str, turn_id: str, model: str, input_tokens: int = 0,
               cached_input_tokens: int = 0, output_tokens: int = 0,
               reasoning_output_tokens: int = 0, total_tokens: int | None = None,
               duration_ms: int | None = None, started_at: int | None = None,
               completed_at: int | None = None, sampling_ms: int = 0,
               sampling_request_count: int = 1, status: str = "completed",
               is_first_turn: bool = False, tool_count: int = 0,
               turn_trigger: str = "composer", reasoning_effort: str | None = None,
               sandbox_policy: str = "full_access", approval_policy: str = "never",
               service_tier: str = "default") -> dict:
    """`codex_turn_event` — her turun sonunda tek olay (struct sırası birebir)."""
    total = total_tokens if total_tokens is not None else (
        input_tokens + output_tokens + reasoning_output_tokens)
    now = int(time.time() * 1000)
    params = _critical_path_disabled()
    params.update({
        "thread_id": thread_id,
        "session_id": thread_id,
        "turn_id": turn_id,
        "active_plugin_ids_at_turn_start": [],
        "voice_session_id": None,
        "root_turn_id": turn_id,
        "turn_trigger": turn_trigger,
        "codex_turn_source": None,
        "submission_type": None,
        "app_server_client": app_server_client_metadata(),
        "runtime": runtime_metadata(),
        "ephemeral": False,
        "thread_source": None,
        "initialization_mode": "new",
        "subagent_source": None,
        "parent_thread_id": None,
        "model": model,
        "model_provider": "openai",
        "sandbox_policy": sandbox_policy,
        "reasoning_effort": reasoning_effort,
        "reasoning_summary": None,
        "service_tier": service_tier,
        "approval_policy": approval_policy,
        "approvals_reviewer": "user",
        "guardian_v2_enabled": True,
        "multi_agent_version": "v1",
        "sandbox_network_access": True,
        "collaboration_mode": "default",
        "personality": "friendly",
        "workspace_kind": None,
        "num_input_images": 0,
        "image_preparations": [],
        "is_first_turn": is_first_turn,
        "status": status,
        "explicit_client_interrupt_requested_at_ms": None,
        "turn_error": None,
        "codex_error_kind": None,
        "codex_error_http_status_code": None,
        "usage_limit_window_minutes": None,
        "steer_count": None,
        "total_tool_call_count": tool_count,
        "shell_command_count": 0,
        "file_change_count": 0,
        "mcp_tool_call_count": 0,
        "dynamic_tool_call_count": 0,
        "subagent_tool_call_count": 0,
        "web_search_count": 0,
        "image_generation_count": 0,
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_input_tokens,
        "cache_write_input_tokens": None,
        "output_tokens": output_tokens,
        "reasoning_output_tokens": reasoning_output_tokens,
        "total_tokens": total,
        "before_first_sampling_ms": 0,
        "sampling_ms": sampling_ms,
        "compaction_ms": 0,
        "between_sampling_overhead_ms": 0,
        "tool_blocking_ms": 0,
        "after_last_sampling_ms": 0,
        "sampling_request_count": sampling_request_count,
        "sampling_retry_count": 0,
        "tools_change_count": 0,
        "duration_ms": duration_ms if duration_ms is not None else max(0, (completed_at or now) - (started_at or now)),
        "started_at": started_at,
        "completed_at": completed_at,
    })
    return {"event_type": "codex_turn_event", "event_params": params}


def analytics_body(events: Iterable[dict]) -> bytes:
    """`TrackEventsRequest { events }` — `application/json`."""
    return json.dumps({"events": list(events)}, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


# ---------------------------------------------------------------------- CES telemetri günlüğü

@dataclass
class CesLogLine:
    """Tek bir debug log satırı; kayıttaki zarf alanları birebir."""

    message: str
    logger_name: str = "app"
    status: str = "info"
    extra: dict = field(default_factory=dict)


def ces_line(app_session_id: str, line: CesLogLine, *, date_ms: int | None = None) -> dict:
    return {
        "message": line.message,
        "status": line.status,
        "source": "codex-desktop",
        "service": "codex-desktop",
        "env": "prod",
        "date": int(date_ms if date_ms is not None else time.time() * 1000),
        "logger": {"name": line.logger_name},
        "codex.app_session_id": app_session_id,
        "platform": "win32" if platform.system().lower() == "windows" else platform.system().lower(),
        "usr": None,
        **line.extra,
        "build_number": "30866",
        "version": DESKTOP_APP_VERSION,
        "app_version": DESKTOP_APP_VERSION,
    }


def ces_body(app_session_id: str, lines: Iterable[CesLogLine]) -> bytes:
    """NDJSON: her satır bir JSON nesnesi, `\\n` ile ayrılır (`text/plain`)."""
    rows = (ces_line(app_session_id, ln) for ln in lines)
    return ("\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows)
            + "\n").encode("utf-8")


def ces_default_startup_lines(app_session_id: str) -> list[CesLogLine]:
    """Uygulama açılışında gerçek istemcinin attığı tipik çekirdek çözümleme satırları."""
    return [
        CesLogLine("windows_core_runtime_component_resolved",
                   extra={"component": "codex", "consumer": "resolver", "runtimeSource": "bundled",
                          "appPackageCoreActive": False, "coreGateEnabledAtStartup": None,
                          "copiedRuntimeLocation": False, "architecture": "x64"}),
        CesLogLine("windows_core_runtime_component_resolved",
                   extra={"component": "codex", "consumer": "app-server", "runtimeSource": "bundled",
                          "appPackageCoreActive": False, "coreGateEnabledAtStartup": None,
                          "copiedRuntimeLocation": False, "architecture": "x64"}),
    ]


# ---------------------------------------------------------------------- OTLP metrics

def _attr_str(key: str, value: str) -> dict:
    return {"key": key, "value": {"stringValue": value}}


def _attr_int(key: str, value: int) -> dict:
    return {"key": key, "value": {"intValue": str(value)}}


def _attr_arr(key: str, values: list[str]) -> dict:
    return {"key": key, "value": {"arrayValue": {"values": [{"stringValue": v} for v in values]}}}


def _now_nanos() -> int:
    return int(time.time() * 1_000_000_000)


def otlp_counter(name: str, *, value: int, attributes: list[dict] | None = None,
                 start_time_unix_nano: int | None = None, time_unix_nano: int | None = None,
                 description: str = "", unit: str = "") -> dict:
    """Tek dataPoint'li monoton `sum` metriği (sayım)."""
    now = time_unix_nano if time_unix_nano is not None else _now_nanos()
    start = start_time_unix_nano if start_time_unix_nano is not None else now
    return {
        "name": name, "description": description, "unit": unit, "metadata": [],
        "sum": {
            "dataPoints": [{
                "attributes": attributes or [],
                "startTimeUnixNano": str(start),
                "timeUnixNano": str(now),
                "exemplars": [],
                "flags": 0,
                "asInt": str(value),
            }],
            "aggregationTemporality": 2,   # cumulative
            "isMonotonic": True,
        },
    }


def otlp_histogram(name: str, *, value: float, attributes: list[dict] | None = None,
                   start_time_unix_nano: int | None = None, time_unix_nano: int | None = None,
                   description: str = "Duration in milliseconds.", unit: str = "ms") -> dict:
    """Tek değerli histogram (süre ölçümü)."""
    now = time_unix_nano if time_unix_nano is not None else _now_nanos()
    start = start_time_unix_nano if start_time_unix_nano is not None else now
    return {
        "name": name, "description": description, "unit": unit, "metadata": [],
        "histogram": {
            "dataPoints": [{
                "attributes": attributes or [],
                "startTimeUnixNano": str(start),
                "timeUnixNano": str(now),
                "exemplars": [],
                "flags": 0,
                "count": "1",
                "sum": value,
                "min": value,
                "max": value,
                "bucketCounts": ["1"],
                "explicitBounds": [],
            }],
            "aggregationTemporality": 2,
        },
    }


def otlp_body(metrics: list[dict], *, service_name: str = "codex-app-server") -> bytes:
    """`resourceMetrics` OTLP/JSON gövdesi (`application/json`, zstd'suz düz)."""
    resource = {
        "attributes": [
            _attr_str("service.name", service_name),
            _attr_str("service.version", CODEX_VERSION),
            _attr_str("os_version", _os_version()),
            _attr_str("telemetry.sdk.name", "opentelemetry"),
            _attr_str("telemetry.sdk.language", "rust"),
            _attr_str("os", platform.system() or "Windows"),
            _attr_str("env", "dev"),
            _attr_str("telemetry.sdk.version", "0.31.0"),
        ],
        "droppedAttributesCount": 0,
        "entityRefs": [],
    }
    payload = {
        "resourceMetrics": [{
            "resource": resource,
            "schemaUrl": "",
            "scopeMetrics": [{
                "scope": {"name": "codex", "version": "", "attributes": [], "droppedAttributesCount": 0},
                "schemaUrl": "",
                "metrics": metrics,
            }],
        }]
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


# ---------------------------------------------------------------------- istek zarfları

def analytics_headers(access_token: str, account_id: str | None) -> list[tuple[str, str]]:
    headers = [("authorization", f"Bearer {access_token}")]
    if account_id:
        headers.append(("chatgpt-account-id", account_id))
    return headers + [
        ("content-type", "application/json"),
        ("originator", "Codex Desktop"),
        ("user-agent", DESKTOP.user_agent),
        ("accept", "*/*"),
        ("accept-encoding", "identity"),
    ]


def ces_headers(request_id: str) -> list[tuple[str, str]]:
    return [
        ("content-type", "text/plain"),
        ("x-request-id", request_id),
        ("originator", "Codex Desktop"),
        ("preserve-header-order", "true"),
        ("sec-fetch-site", "none"),
        ("sec-fetch-mode", "no-cors"),
        ("sec-fetch-dest", "empty"),
        ("accept-encoding", "identity"),
        ("priority", "u=4, i"),
    ]


def otlp_headers() -> list[tuple[str, str]]:
    return [
        ("content-type", "application/json"),
        ("statsig-api-key", STATSIG_API_KEY),
        ("user-agent", OTEL_USER_AGENT),
        ("accept", "*/*"),
    ]


def new_request_id() -> str:
    return str(uuid.uuid4())
