"""ChatGPT webview uçları: sentinel/heartbeat, chat-requirements ve klasik sohbet.

Gerçek Codex masaüstü uygulaması, gömülü tarayıcı (webview) üzerinden şu akışı
düzenli olarak sürdürüyor (MITM kayıtları):

1. `POST /backend-api/sentinel/heartbeat` — oturumun canlı olduğunu bildiren
   boş gövdeli "nabız"; yanıt `{"status":"OK"}`. Kayıtta 22 kez, düzenli aralıkla.
2. `POST /backend-api/sentinel/chat-requirements` — mesaj göndermeden önce
   sentinel "proof" token'ı; turnstile gerekiyorsa `{"turnstile":{"required":true}}`.
3. `POST /backend-api/conversation` (veya `/f/conversation`) — klasik sohbet.

Ortak kimlik: `authorization`, `chatgpt-account-id`, `oai-did`, dil başlıkları,
`originator: Codex Desktop`, `x-openai-web-frontend: codex_webview`,
`x-openai-codex-window-type: electron`, sentry başlıkları ve çerezler —
hepsi `DeviceIdentity` + `Credentials`'tan üretilir.

Bu modül, `/backend-api/conversation`'ın 403 "Unusual activity" dönmesini
önlemek için o isteği gerçek istemcinin imzasıyla (cihaz kimliği + sentinel
proof + heartbeat) üretir.
"""
from __future__ import annotations

import base64
import json
import random
import time
from dataclasses import dataclass

from openmcp.auth import Credentials
from openmcp.auth.device import DeviceIdentity
from openmcp.errors import UpstreamError
from openmcp.transport import http

BASE = "https://chatgpt.com/backend-api"
HEARTBEAT_URL = f"{BASE}/sentinel/heartbeat"
CHAT_REQUIREMENTS_URL = f"{BASE}/sentinel/chat-requirements"
CONVERSATION_URL = f"{BASE}/conversation"

WEBVIEW_UA = ("CodexBrowser Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")
SENTRY_BAGGAGE = ("sentry-environment=prod,sentry-release=codex%4026.1120.50957,"
                  "sentry-public_key=6719eaa18601933a26ac21499dcaba2f,"
                  "sentry-trace_id=00000000000000000000000000000000,"
                  "sentry-org_id=33249,sentry-sampled=false")
SENTRY_TRACE = "00000000000000000000000000000000-0000000000000000"


@dataclass
class Observe:
    """Sohbet öncesi sentinel yanıtı (proof token + turnstile durumu)."""

    proof_token: str | None = None
    requirements_token: str | None = None
    turnstile_required: bool = False
    persona: str | None = None
    prepare_token: str | None = None
    proof_of_work: dict | None = None

    @property
    def prompt_token(self) -> str | None:
        return self.proof_token or self.requirements_token


class WebviewClient:
    def __init__(self, device: DeviceIdentity, *, language: str = "tr-TR",
                 timeout: float = 60):
        self._device = device
        self._language = language
        self._timeout = timeout

    # ------------------------------------------------------------------ başlıklar
    def _headers(self, creds: Credentials, *, json_body: bool = False,
                 language: str | None = None) -> list[tuple[str, str]]:
        headers: list[tuple[str, str]] = [("authorization", f"Bearer {creds.access_token}")]
        if creds.account_id:
            headers.append(("chatgpt-account-id", creds.account_id))
        headers += [
            ("oai-did", self._device.oai_did),
            ("oai-language", language or self._language),
            ("originator", "Codex Desktop"),
            ("x-openai-web-frontend", "codex_webview"),
            ("x-openai-codex-window-type", "electron"),
            ("baggage", SENTRY_BAGGAGE),
            ("sentry-trace", SENTRY_TRACE),
            ("sec-ch-ua", '"Chromium";v="158", "CodexBrowser";v="158"'),
            ("sec-ch-ua-mobile", "?0"),
            ("sec-ch-ua-platform", '"Windows"'),
            ("sec-fetch-site", "none"),
            ("sec-fetch-mode", "cors" if json_body else "no-cors"),
            ("sec-fetch-dest", "empty"),
            ("user-agent", WEBVIEW_UA),
        ]
        if json_body:
            headers.append(("content-type", "application/json"))
        cookie_header = self._cookie_header(creds)
        if cookie_header:
            headers.append(("cookie", cookie_header))
        headers.append(("accept-encoding", "identity"))
        return headers

    def _cookie_header(self, creds: Credentials) -> str:
        cookies = {**self._device.cookies, **creds.cookies}
        cookies.setdefault("oai-did", self._device.oai_did)
        return "; ".join(f"{k}={v}" for k, v in cookies.items())

    # ------------------------------------------------------------------ sentinel
    def heartbeat(self, creds: Credentials, *, language: str | None = None) -> dict:
        """Boş gövdeli nabız; `{"status":"OK"}` beklenir. Hata yutulmaz (çağıran karar verir)."""
        resp = http.request("POST", HEARTBEAT_URL,
                            self._headers(creds, language=language), b"", self._timeout)
        if not resp.ok:
            raise UpstreamError(f"sentinel/heartbeat HTTP {resp.status}: {resp.text(300)}",
                                resp.status)
        return resp.json() if resp.body else {}

    def chat_requirements(self, creds: Credentials, *, language: str | None = None) -> Observe:
        """`/sentinel/chat-requirements` → proof token + turnstile durumu."""
        resp = http.request("POST", CHAT_REQUIREMENTS_URL,
                            self._headers(creds, json_body=True, language=language), b"{}",
                            self._timeout)
        if not resp.ok:
            raise UpstreamError(f"chat-requirements HTTP {resp.status}: {resp.text(300)}",
                                resp.status)
        data = resp.json() if resp.body else {}
        turnstile = data.get("turnstile") or {}
        pow_cfg = data.get("proofofwork") or {}
        return Observe(
            proof_token=data.get("token"),
            prepare_token=data.get("prepare_token"),
            requirements_token=data.get("requirements_token"),
            turnstile_required=bool(turnstile.get("required")),
            persona=data.get("persona"),
            proof_of_work=(pow_cfg if pow_cfg.get("required") else None),
        )

    def solve_proof_of_work(self, proof_of_work: dict) -> str | None:
        """Gerçek istemcinin PoW'si: `gAAAAAB` + base64(payload) + "~S".

        Algoritma uygulamadan birebir çıkarıldı (`chat-requirements` yanıtındaki
        `proofofwork.seed`/`difficulty`): rastgele bir parmak izi vektörü kurulur,
        `nonce` ve süre alanları güncellenir; FNV-1a hash'in hex'i `difficulty`
        uzunluğunda önek olarak `difficulty`'den küçük/eşit olana kadar aranır.
        Zorluk ~12 ms'de çözülür. Turnstile zorunluysa sunucu yine de token
        vermeyebilir; bu yalnız PoW kapısını açar.
        """
        seed = str(proof_of_work.get("seed") or "")
        difficulty = str(proof_of_work.get("difficulty") or "")
        if not seed or not difficulty:
            return None
        try:
            vector = _fingerprint_vector()
            start = time.perf_counter()
            for nonce in range(500_000):
                vector[3] = nonce
                vector[9] = round((time.perf_counter() - start) * 1000)
                payload = _b64_json(vector)
                if _fnv1a(f"{seed}{payload}")[:len(difficulty)] <= difficulty:
                    return "gAAAAAB" + payload + "~S"
        except (ValueError, TypeError, IndexError):
            return None
        return None

    def finalize(self, creds: Credentials, prepare_token: str | None,
                 *, proof: str | None = None, turnstile: str | None = None,
                 language: str | None = None) -> dict:
        """`chat-requirements/finalize` — proof/turnstile ile nihai gereksinim."""
        body = json.dumps({"prepare_token": prepare_token, "proofofwork": proof,
                           "turnstile": turnstile}, separators=(",", ":")).encode("utf-8")
        resp = http.request("POST", f"{CHAT_REQUIREMENTS_URL}/finalize",
                            self._headers(creds, json_body=True, language=language),
                            body, self._timeout)
        if not resp.ok:
            raise UpstreamError(f"chat-requirements/finalize HTTP {resp.status}: {resp.text(300)}",
                                resp.status)
        return resp.json() if resp.body else {}

    # ------------------------------------------------------------------ sohbet
    def conversation(self, creds: Credentials, payload: dict, *,
                     observe: Observe | None = None, language: str | None = None,
                     stream: bool = True) -> http.HttpResponse:
        """Klasik sohbet ucu. Yalnızca tek sentinel token başlığı eklenir.

        Ölçüldü: iki sentinel başlığı birlikte gönderilirse 403; tek
        `chat-requirements-token` ile 200 döner.
        """
        headers = self._headers(creds, json_body=True, language=language)
        if observe is not None and observe.prompt_token:
            headers.append(("openai-sentinel-chat-requirements-token", observe.prompt_token))
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        return http.request("POST", CONVERSATION_URL, headers, body, self._timeout)

    # ------------------------------------------------------------------ tam akış
    def prepare(self, creds: Credentials, *, language: str | None = None) -> Observe:
        """Sohbet öncesi: heartbeat (en iyi çaba) + chat-requirements/prepare.

        Gerçek istemci `/prepare`'a `{"p": <token>}` gönderir; token yoksa eski
        `/chat-requirements` yoluna düşülür.
        """
        try:
            self.heartbeat(creds, language=language)
        except UpstreamError:
            pass   # nabız başarısızlığı sohbeti engellemez; requirements yine denenir
        observe = self.chat_requirements_prepare(creds, language=language)
        if observe is None:
            return self.chat_requirements(creds, language=language)
        return observe

    def chat_requirements_prepare(self, creds: Credentials, *,
                                  language: str | None = None) -> Observe | None:
        """`/sentinel/chat-requirements/prepare` → prepare_token + PoW + turnstile."""
        token = _sentinel_prepare_token()
        body = json.dumps({"p": token}, separators=(",", ":")).encode("utf-8")
        resp = http.request("POST", f"{CHAT_REQUIREMENTS_URL}/prepare",
                            self._headers(creds, json_body=True, language=language),
                            body, self._timeout)
        if not resp.ok:
            return None
        data = resp.json() if resp.body else {}
        turnstile = data.get("turnstile") or {}
        pow_cfg = data.get("proofofwork") or {}
        return Observe(
            proof_token=data.get("token"),
            prepare_token=data.get("prepare_token"),
            requirements_token=data.get("requirements_token"),
            turnstile_required=bool(turnstile.get("required")),
            persona=data.get("persona"),
            proof_of_work=(pow_cfg if pow_cfg.get("required") else None),
        )

    def ask(self, creds: Credentials, payload: dict, *, language: str | None = None,
            retry_on_403: bool = True) -> dict:
        """Tam akış: `prepare` → PoW → `finalize` → `conversation`.

        Ölçülen gerçek akış (2026-12-01):
        - `POST /sentinel/chat-requirements/prepare` gövdesi `{"p": <token>}`; yanıt
          `prepare_token` + `proofofwork` + turnstile `dx` verir.
        - `POST .../finalize` `{prepare_token, proofofwork}` ile **token** döndürür
          (turnstile token'ı GEREKMEDEN — sunucu PoW'yi yeterli sayıyor).
        - `conversation` isteğine **tek** `openai-sentinel-chat-requirements-token`
          başlığı eklenir; başka sentinel başlığı eklenirse 403.

        Yine de turnstile `dx` VM'i sunucunun ikinci (payload'dan türetilmeyen)
        anahtarını gerektirdiği için, bu hesap/cihazda bazı istekler yine 403
        dönebilir; o durumda `ok=False, blocked="turnstile"` döner ve çağıran
        Codex ucuna düşer.
        """
        observe = self.prepare(creds, language=language)
        token = observe.proof_token
        proof = self.solve_proof_of_work(observe.proof_of_work) if observe.proof_of_work else None
        if observe.prepare_token and not token:
            try:
                final = self.finalize(creds, observe.prepare_token, proof=proof, language=language)
                token = final.get("token") or token
            except UpstreamError:
                pass   # finalize başarısızsa yine de conversation denenir

        headers = self._headers(creds, json_body=True, language=language)
        if token:
            headers.append(("openai-sentinel-chat-requirements-token", token))
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        resp = http.request("POST", CONVERSATION_URL, headers, body, self._timeout)

        text, conversation_id = _parse_conversation_stream(resp.body)
        blocked = "turnstile" if resp.status == 403 else None
        return {"status": resp.status, "text": text, "conversation_id": conversation_id,
                "turnstile_required": observe.turnstile_required, "blocked": blocked,
                "has_finalize_token": bool(token), "ok": resp.status == 200}


def _sentinel_prepare_token() -> str:
    """`prepare` gövdesindeki `p` token'ı: `gAAAAAC` + base64(parmak izi vektörü).

    Uygulama bu token'ı `f()` ile üretir; aynı alan düzeni kullanılır. Sunucu
    `dx` VM'ini bu token'ın baytlarıyla XOR'layarak şifreler — yani token
    bizim kontrolümüzde olsa da VM'in *ikinci* anahtarı sunucudadır.
    """
    import os
    vector = [
        1920 + 1080,
        time.strftime("%a %b %d %Y %H:%M:%S GMT%z"),
        None,
        random.random(),
        WEBVIEW_UA,
        None,
        None,
        "tr-TR",
        "tr-TR,tr",
        random.random(),
        "hardwareConcurrency−" + str(os.cpu_count() or 8),
        "length",
        "length",
        round(time.perf_counter() * 1000 % 100000, 3),
        0,
        "",
        os.cpu_count() or 8,
        int(time.time() * 1000),
        0, 0, 0, 0, 0, 0, 0,
    ]
    encoded = base64.b64encode(json.dumps(vector, separators=(",", ":")).encode()).decode()
    return "gAAAAAC" + encoded


def _fnv1a(text: str) -> str:
    """FNV-1a 32-bit + karıştırma; uygulamanın `_(...)` hash'i (8 hane hex)."""
    value = 0x811c9dc5
    for ch in text:
        value ^= ord(ch)
        value = (value * 0x1000193) & 0xFFFFFFFF
    value ^= value >> 16
    value = (value * 0x85ebca6b) & 0xFFFFFFFF
    value ^= value >> 13
    value = (value * 0xc2b2ae35) & 0xFFFFFFFF
    value ^= value >> 16
    return f"{value:08x}"


def _b64_json(value) -> str:
    """`_(...)`: JSON → UTF-8 → base64 (standart alfabe)."""
    raw = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def _random_choice(items: list):
    return items[random.randrange(len(items))] if items else ""


def _fingerprint_vector() -> list:
    """PoW parmak izi vektörü — uygulamanın `m()` çıktısıyla aynı alan düzeni.

    DOM/`performance.memory` yok; bilinmeyen alanlar null/boş. Sunucu yalnız
    `seed` + bu vektörün base64'ünün FNV-1a önekini denetliyor (bkz.
    `solve_proof_of_work`); alanların gerçekliği değil biçimi önemli.
    """
    return [
        _SCREEN_SUM,                                  # screen.width + screen.height
        time.strftime("%a %b %d %Y %H:%M:%S GMT%z"),  # new Date().toString()
        None,                                         # performance.memory.jsHeapSizeLimit
        random.random(),                              # Math.random()
        WEBVIEW_UA,                                   # navigator.userAgent
        None,                                         # rastgele script src (DOM yok)
        "",                                           # data-build
        "tr-TR",                                      # navigator.language
        "tr-TR,tr",                                   # navigator.languages
        random.random(),
        "hardwareConcurrency−" + str(os_cpu_count()),
        "length",                                     # g(Object.keys(document))
        "length",                                     # g(Object.keys(window))
        0.0,                                          # performance.now() — çözümde güncellenir
        0,
        "",                                           # URLSearchParams
        os_cpu_count(),
        time.time() * 1000,                           # performance.timeOrigin (ms)
        0, 0, 0, 0, 0, 0, 0,
    ]


_SCREEN_SUM = 1920 + 1080


def os_cpu_count() -> int:
    import os
    return os.cpu_count() or 8


def _parse_conversation_stream(body: bytes) -> tuple[str, str | None]:
    """Klasik `/conversation` SSE akışından nihai asistan metnini çıkarır."""
    text = ""
    conversation_id = None
    for raw in body.split(b"\n"):
        if not raw.startswith(b"data:"):
            continue
        payload = raw[5:].strip()
        if payload in (b"", b"[DONE]"):
            continue
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        conversation_id = conversation_id or event.get("conversation_id")
        message = event.get("message") or {}
        if message.get("author", {}).get("role") != "assistant":
            continue
        parts = message.get("content", {}).get("parts", [])
        candidate = "".join(part for part in parts if isinstance(part, str))
        if candidate and (message.get("status") == "finished_successfully"
                          or candidate != text):
            text = candidate
    return text, conversation_id


class WebviewChat:
    """Klasik `/backend-api/conversation` üzerinden tek tur sohbet (sentinel'li).

    Gerçek webview'in imzasıyla (cihaz kimliği + chat-requirements proof) isteği
    atar. Turnstile zorunluysa (bu hesap/cihazda olduğu gibi) uç 403 döndürür;
    o zaman — gerçek masaüstü uygulamasının da yaptığı gibi — Codex'in
    `codex/responses` ucuna düşülür. `fallback` verilmezse 403 sonucu aynen döner.
    """

    def __init__(self, auth, webview: WebviewClient, fallback=None):
        self._auth = auth
        self._webview = webview
        self._fallback = fallback

    def ask(self, prompt: str, *, model: str = "auto", account: str | None = None,
            conversation_id: str | None = None, system: str | None = None,
            language: str = "tr-TR") -> dict:
        """Klasik `/backend-api/conversation` — turnstile headless tarayıcıda çözülür.

        Doğrulanmış reçete:
        - Sentinel başlıkları (`prepare`+PoW+turnstile VM) **headless tarayıcıda**
          üretilir; `Authorization: Bearer` ile persona `chatgpt-paid` olur.
        - Gövde **minimal** olmalı: `action, messages, parent_message_id, model`.
          `conversation_mode` → 403, `client_contextual_info` → 500 (ölçüldü).
        - Tarayıcı bulunamaz/başarısız olursa Codex ucuna düşülür.
        """
        creds = self._auth.credentials(account)
        if creds.is_chatgpt and creds.access_token:
            try:
                from openmcp.codex.browser_solver import BrowserSolver
                with BrowserSolver() as solver:
                    res = solver.conversation(creds.access_token, prompt, model=model)
                if res.get("status") == 200:
                    return {**res, "model": model, "ok": True, "via": "conversation",
                            "blocked": None}
            except Exception:
                pass   # tarayıcı yok/başarısız → Codex ucuna düş
        # Geri dönüş: Codex `codex/responses` (Unusual activity duvarı yok).
        if self._fallback is not None:
            fb = self._fallback(prompt, model=model, account=account, system=system)
            return {**fb, "via": "codex_responses", "blocked": "turnstile"}
        return {"status": 403, "ok": False, "text": "", "blocked": "turnstile",
                "via": "conversation", "model": model}


def new_timezone_offset_min() -> int:
    import datetime
    offset = datetime.datetime.now().astimezone().utcoffset()
    return int(-offset.total_seconds() // 60) if offset else 0


def decode_jwt_account(token: str) -> str | None:
    """Bearer JWT'den `chatgpt_account_id` claim'i (imza doğrulamasız, yalnız okuma)."""
    if token.count(".") != 2:
        return None
    body = token.split(".")[1]
    body += "=" * (-len(body) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(body))
    except (ValueError, json.JSONDecodeError):
        return None
    auth = data.get("https://api.openai.com/auth") or {}
    return auth.get("chatgpt_account_id") or data.get("chatgpt_account_id")
