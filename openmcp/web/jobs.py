"""Arka plan iş kuyruğu: eşzamanlı iş sınırı, durum sorgulama ve eski işlerin temizlenmesi."""
from __future__ import annotations

import secrets
import threading
import time
import traceback
from collections.abc import Callable

from openmcp.errors import OpenMCPError


class Busy(OpenMCPError):
    """Eşzamanlı iş sınırı dolu."""


class JobQueue:
    def __init__(self, *, max_running: int = 2, ttl: float = 30 * 60, max_jobs: int = 200):
        self._jobs: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._max_running = max_running
        self._ttl = ttl
        self._max_jobs = max_jobs

    def submit(self, work: Callable[[], dict], **info) -> str:
        self._prune()
        with self._lock:
            if self.running() >= self._max_running:
                raise Busy("Zaten üretim sürüyor. Bitmesini bekle.")
            job_id = secrets.token_hex(8)
            self._jobs[job_id] = {"state": "running", "started": time.time(), **info}
        threading.Thread(target=self._run, args=(job_id, work), daemon=True).start()
        return job_id

    def get(self, job_id: str) -> dict | None:
        self._prune()
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def running(self) -> int:
        return sum(1 for job in self._jobs.values() if job["state"] == "running")

    def _run(self, job_id: str, work: Callable[[], dict]) -> None:
        started = time.time()
        try:
            update = {"state": "done", **work()}
        except OpenMCPError as exc:
            update = {"state": "error", "error": str(exc)[:1500]}
        except Exception as exc:
            update = {"state": "error", "error": f"{type(exc).__name__}: {exc}"[:1500],
                      "detail": traceback.format_exc()[-1500:]}
        update.setdefault("seconds", round(time.time() - started, 1))
        with self._lock:
            self._jobs[job_id].update(update, finished=time.time())

    def _prune(self) -> None:
        now = time.time()
        with self._lock:
            finished = sorted((k for k, v in self._jobs.items() if v["state"] != "running"),
                              key=lambda k: self._jobs[k]["started"])
            stale = [k for k in finished if now - self._jobs[k].get("finished", now) > self._ttl]
            overflow = finished[:max(0, len(self._jobs) - self._max_jobs)]
            for key in {*stale, *overflow}:
                self._jobs.pop(key, None)
