"""Codex görsel uçları istemcisi (`images/generations`, `images/edits`).

İstek zarfı — başlık sırası, harf büyüklüğü, turn metadata alanları, UUIDv7
kimlikleri, gövde anahtar sırası ve ayırıcısız JSON — codex.exe
0.171.0-alpha.13.2'nin yakalanmış gerçek isteğiyle birebir aynıdır.
"""
from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass, field

from openmcp.auth import AuthService, Credentials
from openmcp.codex.environment import CodexEnvironment
from openmcp.config import DEFAULT_IMAGE_MODEL
from openmcp.errors import UpstreamError
from openmcp.transport import http
from openmcp.transport.identity import CODEX_VERSION, EXEC
from openmcp.util.ids import uuid7
from openmcp.util.media import encode_data_url

BASE_URL = "https://chatgpt.com/backend-api/codex/images"


@dataclass(frozen=True)
class Reference:
    data: bytes
    mime: str
    label: str = "yükleme"


@dataclass
class ImageRequest:
    prompt: str
    references: list[Reference] = field(default_factory=list)
    model: str = DEFAULT_IMAGE_MODEL
    size: str = "auto"
    quality: str = "auto"
    background: str = "opaque"
    output_format: str = "png"
    output_compression: int | None = None
    moderation: str | None = None

    @property
    def path(self) -> str:
        return "edits" if self.references else "generations"

    def body(self) -> bytes:
        """Ayırıcısız JSON; anahtar sırası Codex'in serileştirdiği sırayla."""
        payload: dict = {}
        if self.references:
            payload["images"] = [{"image_url": encode_data_url(r.data, r.mime)}
                                 for r in self.references]
        payload.update(prompt=self.prompt, background=self.background, model=self.model,
                       quality=self.quality, size=self.size)
        if self.output_format != "png":
            payload["output_format"] = self.output_format
        if self.output_compression is not None:
            payload["output_compression"] = self.output_compression
        if self.moderation:
            payload["moderation"] = self.moderation
        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


class ImageClient:
    """Uç `n`i yok sayıp tek görsel döndürüyor; çoklu üretim üst katmanın işi."""

    def __init__(self, auth: AuthService, env: CodexEnvironment, timeout: float = 600):
        self._auth = auth
        self._env = env
        self._timeout = timeout

    def create(self, request: ImageRequest, *, account: str | None = None,
               use_cookies: bool = True) -> list[bytes]:
        body = request.body()
        for attempt in range(2):
            creds = self._auth.credentials(account, force=attempt > 0)
            headers = self.headers(creds, len(body), request.model, use_cookies=use_cookies)
            resp = http.request("POST", f"{BASE_URL}/{request.path}", headers, body, self._timeout)
            if resp.status in (401, 403) and not attempt:
                continue
            if not resp.ok:
                raise UpstreamError(f"HTTP {resp.status}: {resp.text(2000)}", resp.status)
            images = [base64.b64decode(item["b64_json"])
                      for item in resp.json().get("data") or [] if item.get("b64_json")]
            if not images:
                raise UpstreamError(f"Yanıtta görsel yok: {resp.text(800)}")
            return images
        raise UpstreamError("kimlik reddedildi (401/403)", 401)

    def headers(self, creds: Credentials, length: int, image_model: str, *,
                use_cookies: bool = True) -> list[tuple[str, str]]:
        turn_id, metadata = self._turn(image_model)
        headers = [("version", CODEX_VERSION), ("x-codex-image-turn-id", turn_id),
                   ("x-codex-turn-metadata", metadata), *creds.auth_headers(),
                   ("content-type", "application/json"), ("originator", EXEC.originator),
                   ("user-agent", EXEC.user_agent), ("accept", "*/*"),
                   ("accept-encoding", "zstd,gzip")]
        if use_cookies and creds.cookies:
            headers.append(("cookie", creds.cookie_header()))
        return headers + [("host", "chatgpt.com"), ("content-length", str(length))]

    def _turn(self, image_model: str) -> tuple[str, str]:
        """Codex'te oturum açılır, ~1,85 sn sonra turn kimliği doğar, ~140 ms sonra
        istek hazırlanır. Aynı zaman deseni korunur."""
        config = self._env.config()
        sandbox_mode = str(config.get("sandbox_mode") or "danger-full-access")
        now_ms = int(time.time() * 1000)
        turn_id = uuid7(now_ms - 140)
        session_id = uuid7(now_ms - 140 - 1850)
        metadata = {
            "session_id": session_id, "thread_id": session_id,
            "reasoning_effort": str(config.get("model_reasoning_effort") or "medium"),
            "turn_id": turn_id, "model": str(config.get("model") or image_model),
            "thread_source": "user", "turn_trigger": "exec",
            "sandbox": "none" if sandbox_mode == "danger-full-access" else "seccomp",
            "sandbox_mode": sandbox_mode, "auto_review_enabled": False,
            "node_repl_auto_review_required": True, "node_repl_disabled": False,
            "turn_started_at_unix_ms": now_ms, "codex_version": CODEX_VERSION,
        }
        return turn_id, json.dumps(metadata, separators=(",", ":"), ensure_ascii=False)
