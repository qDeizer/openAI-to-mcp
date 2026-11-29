"""Yerel `codex` çalıştırılabiliri: bulma, `codex exec` ajanı ve `codex app-server` JSON-RPC."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from openmcp.config import Settings
from openmcp.errors import InvalidInput, OpenMCPError, UpstreamError

SANDBOXES = ("read-only", "workspace-write", "danger-full-access")


def find_codex(settings: Settings) -> str:
    """CODEX_BIN → PATH → ~/.codex/bin → %LOCALAPPDATA%/OpenAI/Codex/bin."""
    found = settings.codex_bin or shutil.which("codex")
    if found:
        return found
    roots = [settings.codex_home / "bin",
             Path(os.environ.get("LOCALAPPDATA", "")) / "OpenAI" / "Codex" / "bin"]
    for root in roots:
        if root.is_dir():
            candidates = sorted(root.glob("*/codex.exe")) or sorted(root.glob("*/codex"))
            if candidates:
                return str(candidates[-1])
    raise OpenMCPError("codex bulunamadı — CODEX_BIN ortam değişkenini ayarla")


class CodexAgent:
    """`codex exec --json` ile tek tur ajan çalıştırır (dosya, komut, kod)."""

    def __init__(self, settings: Settings):
        self._settings = settings

    def run(self, prompt: str, *, cwd: str | None = None, model: str | None = None,
            effort: str | None = None, sandbox: str = "read-only", timeout: float = 900,
            images: list[str] | None = None, session: str | None = None,
            output_schema: str | None = None,
            on_event: Callable[[dict], None] | None = None) -> dict:
        if sandbox not in SANDBOXES:
            raise InvalidInput(f"Geçersiz sandbox: {sandbox}")
        cmd = [find_codex(self._settings), "exec"]
        cmd += ["resume", session] if session else []
        cmd += ["--json", "--skip-git-repo-check", "-s", sandbox]
        if cwd:
            cmd += ["-C", str(cwd)]
        if model:
            cmd += ["-m", model]
        if effort:
            cmd += ["-c", f"model_reasoning_effort={effort!r}"]
        if output_schema:
            cmd += ["--output-schema", output_schema]
        for image in images or []:
            cmd += ["-i", image]
        cmd.append(prompt)

        started = time.time()
        # stdin kapalı verilir: açık kalırsa codex ek girdi bekleyip asılıyor.
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                errors="replace")
        timer = threading.Timer(timeout, proc.kill)
        timer.start()
        state = {"text": [], "thread_id": None, "usage": {}, "events": [], "error": None}
        try:
            for line in proc.stdout:
                self._consume(line, state, on_event)
            stderr = proc.stderr.read()
            proc.wait()
        finally:
            timer.cancel()

        if time.time() - started >= timeout:
            raise UpstreamError(f"codex {timeout:.0f} sn içinde bitmedi")
        if state["error"]:
            raise UpstreamError(state["error"])
        if proc.returncode and not state["text"]:
            raise UpstreamError((stderr or "codex başarısız").strip()[:800])
        return {"text": "\n".join(t for t in state["text"] if t),
                "thread_id": state["thread_id"], "usage": state["usage"],
                "events": state["events"], "seconds": round(time.time() - started, 1)}

    @staticmethod
    def _consume(line: str, state: dict, on_event) -> None:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        state["events"].append(event)
        if on_event:
            on_event(event)
        kind = event.get("type")
        if kind == "thread.started":
            state["thread_id"] = event.get("thread_id")
        elif kind == "item.completed":
            item = event.get("item") or {}
            if item.get("type") in ("agent_message", "agentMessage"):
                state["text"].append(item.get("text", ""))
        elif kind == "turn.completed":
            state["usage"] = event.get("usage") or {}
        elif kind in ("turn.failed", "error"):
            state["error"] = str(event.get("error") or event.get("message") or event)[:800]


class AppServer:
    """`codex app-server` stdio JSON-RPC istemcisi. Yanıtlar kimliğe göre eşlenir,
    bildirimler sıralı bir günlükte tutulur."""

    MAX_NOTIFICATIONS = 4000

    def __init__(self, settings: Settings, cwd: str | None = None):
        self._settings = settings
        self.cwd = cwd or str(Path.home())
        self._proc: subprocess.Popen | None = None
        self._seq = 0
        self._responses: dict[int, dict] = {}
        self._notifications: list[dict] = []
        self._dropped = 0
        self._cond = threading.Condition()
        self._write_lock = threading.Lock()

    def ensure(self) -> None:
        if self._proc and self._proc.poll() is None:
            return
        env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "CODEX_API_KEY")}
        self._proc = subprocess.Popen(
            [find_codex(self._settings), "app-server"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
            errors="replace", bufsize=1, env=env)
        threading.Thread(target=self._read, args=(self._proc,), daemon=True).start()
        self.request("initialize", {
            "clientInfo": {"name": "openmcp", "title": "openMCP", "version": "2.0.0"},
            "capabilities": {"experimentalApi": True}})

    def _read(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            with self._cond:
                if "id" in msg and "method" not in msg:
                    self._responses[msg["id"]] = msg
                elif "method" in msg:
                    self._notifications.append(msg)
                    overflow = len(self._notifications) - self.MAX_NOTIFICATIONS
                    if overflow > 0:
                        del self._notifications[:overflow]
                        self._dropped += overflow
                self._cond.notify_all()

    def request(self, method: str, params: dict, timeout: float = 30) -> dict:
        with self._write_lock:
            self._seq += 1
            mid = self._seq
            self._proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": mid, "method": method,
                                               "params": params}, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()
        with self._cond:
            if not self._cond.wait_for(lambda: mid in self._responses, timeout):
                raise UpstreamError(f"{method} yanıt vermedi")
            msg = self._responses.pop(mid)
        if "error" in msg:
            raise UpstreamError(f"{method}: {(msg['error'] or {}).get('message')}")
        return msg.get("result") or {}

    def cursor(self) -> int:
        """Bildirim günlüğünde şimdiki konum; `wait_notification` için başlangıç noktası."""
        with self._cond:
            return self._dropped + len(self._notifications)

    def wait_notification(self, cursor: int, predicate: Callable[[dict], bool],
                          timeout: float) -> dict | None:
        """`cursor`dan sonra gelen ve `predicate`i sağlayan ilk bildirimi bekler."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                start = max(0, cursor - self._dropped)
                for msg in self._notifications[start:]:
                    if predicate(msg):
                        return msg
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(remaining)

    def close(self) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
