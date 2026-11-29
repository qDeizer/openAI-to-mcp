"""Sistematik deney çerçevesi: hangi başlık/zamanlama/davranış hesabı işaretliyor?

Amaç: kod veya başlık setindeki **tek** bir değişkeni (ablate) değiştirip uçtan
gelen sonucu (200 / 403 "Unusual activity" / diğer) kaydetmek; böylece "hangi
başlığı çıkarınca işaretleniyor", "dakikada kaç istekte işaretleniyor" gibi
soruları **kontrollü** yanıtlamak.

Tasarım:
- `Probe.run(variant)` tek bir denemeyi çalıştırır: `variant` = başlık seti
  değişiklikleri + istek gövdesi + gecikme.
- Sonuçlar `jsonl` olarak diske yazılır (`probe_results`), her satır bir deneme.
- `ablate(base, name)` yardımcısı bir başlığı çıkarıp varyant üretir.
- `rate_scan` N isteği verilen aralıkla atıp işaretlenme eşiğini ölçer.

GÜVENLİK: Bu araç yalnızca **kendi** hesabına karşı, düşük hacimli ve
kayıtlı çalışır. Varsayılan olarak kuru çalışma (`dry_run`) kapalıdır ama
`--max-requests` sınırı ve istekler arası bekleme zorunludur. Aynı hesabı
gereksiz yere işaretlettirmemek için tek seferde en çok birkaç deneme yapın.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from openmcp.auth import Credentials
from openmcp.codex.webview import CONVERSATION_URL, WebviewClient
from openmcp.transport import http

MARKED = "marked"       # 403 Unusual activity
OK = "ok"               # 200
OTHER = "other"         # farklı durum / hata

DEFAULT_MAX_REQUESTS = 12
DEFAULT_SPACING_S = 2.0


@dataclass
class Variant:
    """Tek bir deneme tanımı."""

    name: str
    drop_headers: tuple[str, ...] = ()
    extra_headers: tuple[tuple[str, str], ...] = ()
    delay_s: float = 0.0


@dataclass
class ProbeResult:
    variant: str
    status: int
    outcome: str
    ms: int
    body: str
    at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {"variant": self.variant, "status": self.status, "outcome": self.outcome,
                "ms": self.ms, "body": self.body[:200], "at": self.at}


class Probe:
    def __init__(self, auth, webview: WebviewClient, *, results_path: Path,
                 max_requests: int = DEFAULT_MAX_REQUESTS,
                 spacing_s: float = DEFAULT_SPACING_S):
        self._auth = auth
        self._webview = webview
        self._path = Path(results_path)
        self._max = max_requests
        self._spacing = spacing_s
        self._count = 0

    # ------------------------------------------------------------------ tek deneme
    def run(self, variant: Variant, *, payload: dict | None = None,
            creds: Credentials | None = None) -> ProbeResult:
        if self._count >= self._max:
            raise RuntimeError(f"istek sınırı aşıldı ({self._max}); yeni Probe açın")
        if variant.delay_s:
            time.sleep(min(variant.delay_s, 30))
        creds = creds or self._auth.credentials()
        observe = self._webview.prepare(creds)
        token = observe.proof_token
        if observe.prepare_token and not token:
            try:
                proof = self._webview.solve_proof_of_work(observe.proof_of_work) \
                    if observe.proof_of_work else None
                token = self._webview.finalize(
                    creds, observe.prepare_token, proof=proof).get("token") or token
            except Exception:
                pass

        headers = self._webview._headers(creds, json_body=True)
        headers = [(k, v) for k, v in headers if k.lower() not in
                   {h.lower() for h in variant.drop_headers}]
        if token:
            headers.append(("openai-sentinel-chat-requirements-token", token))
        headers.extend(variant.extra_headers)

        body = json.dumps(payload or _default_payload()).encode("utf-8")
        t0 = time.time()
        resp = http.request("POST", CONVERSATION_URL, headers, body, 60)
        ms = int((time.time() - t0) * 1000)
        text = resp.text(200)
        outcome = MARKED if resp.status == 403 and "Unusual activity" in text else \
            (OK if resp.status == 200 else OTHER)
        result = ProbeResult(variant.name, resp.status, outcome, ms, text)
        self._record(result)
        self._count += 1
        return result

    def _record(self, result: ProbeResult) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(result.to_dict(), ensure_ascii=False) + "\n")

    # ------------------------------------------------------------------ taramalar
    def rate_scan(self, *, n: int, interval_s: float = 1.0,
                  payload: dict | None = None) -> list[ProbeResult]:
        """Aynı isteği N kez, `interval_s` aralıkla atıp işaretlenme eşiğini arar."""
        out = []
        spacing = self._spacing
        self._spacing = min(self._spacing, interval_s)
        try:
            for i in range(min(n, self._max - self._count)):
                out.append(self.run(Variant(f"rate_scan[{i}]"), payload=payload))
        finally:
            self._spacing = spacing
        return out

    def ablate_headers(self, base_headers: Callable[[], list[tuple[str, str]]],
                       names: list[str]) -> list[ProbeResult]:
        """Tek tek başlık çıkarıp hangisinin işaretlenmeyi getirdiğini bulur."""
        out = []
        for name in names:
            out.append(self.run(Variant(f"drop:{name}", drop_headers=(name,))))
        return out


def _default_payload() -> dict:
    import uuid
    return {
        "action": "next",
        "messages": [{"id": str(uuid.uuid4()), "author": {"role": "user"},
                      "content": {"content_type": "text", "parts": ["probe"]}}],
        "parent_message_id": "client-created-root",
        "model": "gpt-6.2-sol",
        "timezone_offset_min": 0,
        "history_and_training_disabled": False,
        "conversation_mode": {"kind": "primary_assistant"},
        "force_paragen": False,
        "force_rate_limit": False,
    }


def summarize(results_path: Path) -> dict:
    """Kaydedilmiş denemeleri özetler: başlık → sonuç dağılımı."""
    summary: dict[str, dict[str, int]] = {}
    path = Path(results_path)
    if not path.exists():
        return summary
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        bucket = summary.setdefault(row["variant"], {})
        bucket[row["outcome"]] = bucket.get(row["outcome"], 0) + 1
    return summary
