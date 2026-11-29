"""Headless tarayıcıda sentinel turnstile çözücü (Edge/Chrome + CDP).

Neden tarayıcı: `/backend-api/conversation`'ın turnstile `dx` alanı, uygulamanın
kendi sanal makinesinde (VM) çalışan bir challenge'dır ve `document`, `window`,
`navigator`, `performance.memory` gibi **gerçek bir tarayıcı ortamına** ihtiyaç
duyar. Node stub'ları bu ortamı yeterince taklit edemez (VM `bind` hatası verir).

Çözüm: uygulamanın birebir sentinel modülü (`lXEa`, app.asar'dan çıkarılmış) bir
mini webpack runtime ile headless **Edge/Chrome**'a enjekte edilir; modülün kendi
`$A()` fonksiyonu çağrılır. Bu fonksiyon `chat-requirements/prepare`'a gidip
PoW + turnstile VM'ini çalıştırır ve 3 başlık döndürür:

  OpenAI-Sentinel-Chat-Requirements-Prepare-Token
  OpenAI-Sentinel-Proof-Token
  OpenAI-Sentinel-Turnstile-Token          (~1300 char, gerçek çözüm)

`Authorization: Bearer <accessToken>` eklendiğinde persona `chatgpt-paid` olur;
bu, `/conversation`'ın "Unusual activity" 403'ünü **ortadan kaldırır**. Bu modül
o tarayıcı oturumunu yönetir.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from openmcp.errors import UpstreamError

# Modül ve runtime, paket içinde gömülü (app.asar'dan birebir çıkarılmış).
_ASSET_DIR = Path(__file__).resolve().parent / "sentinel_assets"
_RUNTIME = _ASSET_DIR / "runtime.js"

_EDGE_CANDIDATES = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)
_CHROME_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)


def find_browser() -> str | None:
    """Sırayla Edge → Chrome → PATH."""
    for path in _EDGE_CANDIDATES + _CHROME_CANDIDATES:
        if os.path.exists(path):
            return path
    for name in ("msedge", "google-chrome", "chromium", "chromium-browser", "chrome"):
        found = shutil.which(name)
        if found:
            return found
    return None


@dataclass
class SolvedHeaders:
    """Sentinel çözümünden dönen başlıklar ve persona."""
    persona: str | None
    headers: dict[str, str]

    @property
    def has_turnstile(self) -> bool:
        return bool(self.headers.get("OpenAI-Sentinel-Turnstile-Token"))


class BrowserSolver:
    """Headless Chromium üzerinde birebir sentinel modülünü çalıştırır."""

    def __init__(self, *, port: int = 9444, timeout: float = 60):
        self._port = port
        self._timeout = timeout
        self._proc: subprocess.Popen | None = None
        self._profile: str | None = None
        self._ws = None
        self._msg_id = 100

    # ------------------------------------------------------------------ yaşam döngüsü
    def __enter__(self) -> "BrowserSolver":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def start(self) -> None:
        if self._proc is not None:
            return
        browser = find_browser()
        if browser is None:
            raise UpstreamError("turnstile için Edge/Chrome bulunamadı")
        self._profile = tempfile.mkdtemp(prefix="openmcp-cdp-")
        args = [browser, "--headless=new", f"--remote-debugging-port={self._port}",
                f"--user-data-dir={self._profile}", "--no-first-run", "--disable-gpu",
                "--no-default-browser-check", "about:blank"]
        self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._wait_for_cdp()

    def _wait_for_cdp(self) -> None:
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{self._port}/json/version", timeout=2)
                return
            except OSError:
                time.sleep(0.3)
        raise UpstreamError("headless tarayıcı CDP başlamadı")

    def close(self) -> None:
        if self._ws is not None:
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
            self._proc = None
        if self._profile:
            shutil.rmtree(self._profile, ignore_errors=True)
            self._profile = None

    # ------------------------------------------------------------------ CDP
    def _page_ws(self) -> str:
        tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{self._port}/json", timeout=5))
        pages = [t for t in tabs if t.get("type") == "page"]
        if pages:
            return pages[0]["webSocketDebuggerUrl"]
        req = urllib.request.Request(
            f"http://127.0.0.1:{self._port}/json/new?https://chatgpt.com/", method="PUT")
        tab = json.load(urllib.request.urlopen(req, timeout=10))
        return tab["webSocketDebuggerUrl"]

    def _connect(self):
        import websocket
        if self._ws is not None:
            return self._ws
        ws = websocket.create_connection(self._page_ws(), timeout=self._timeout + 30)
        ws.send(json.dumps({"id": 1, "method": "Page.enable"}))
        ws.send(json.dumps({"id": 3, "method": "Page.navigate",
                            "params": {"url": "https://chatgpt.com/"}}))
        # origin gerçekten chatgpt.com olana kadar bekle (yükleme olayına güvenme)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                origin = self._eval(ws, "location.origin", deadline=deadline)
            except UpstreamError:
                origin = None
            if origin == "https://chatgpt.com":
                self._ws = ws
                return ws
            time.sleep(0.5)
        self._ws = ws
        return ws

    def _eval(self, ws, expr: str, *, deadline: float | None = None):
        ws.send(json.dumps({"id": 7, "method": "Runtime.evaluate",
                            "params": {"expression": expr, "returnByValue": True}}))
        end = deadline or (time.time() + 10)
        while time.time() < end:
            try:
                msg = json.loads(ws.recv())
            except Exception:
                raise UpstreamError("tarayıcı bağlantısı koptu")
            if msg.get("id") == 7:
                return msg.get("result", {}).get("result", {}).get("value")
        raise UpstreamError("tarayıcı eval zaman aşımı")

    def _rpc(self, ws, expr: str, *, await_promise: bool = True,
             timeout: float | None = None):
        self._msg_id += 1
        req_id = self._msg_id
        ws.send(json.dumps({"id": req_id, "method": "Runtime.evaluate",
                            "params": {"expression": expr, "awaitPromise": await_promise,
                                       "returnByValue": True}}))
        budget = timeout if timeout is not None else self._timeout + 30
        deadline = time.time() + budget
        # akış uzun sürebilir; websocket okuma zaman aşımını bütçeye eşitle
        try:
            ws.settimeout(budget + 5)
        except Exception:
            pass
        while time.time() < deadline:
            try:
                msg = json.loads(ws.recv())
            except Exception:
                raise UpstreamError("tarayıcı yanıtı okunamadı (zaman aşımı)")
            if msg.get("id") == req_id:
                if "exceptionDetails" in msg:
                    raise UpstreamError(f"tarayıcı VM hatası: "
                                        f"{msg['exceptionDetails'].get('text','?')}")
                return msg.get("result", {}).get("result", {}).get("value")
        raise UpstreamError("tarayıcı yanıtı zaman aşımı")

    # ------------------------------------------------------------------ çözüm
    def solve(self, access_token: str) -> SolvedHeaders:
        """Turnstile + PoW başlıklarını üretir. Bearer ile paid persona."""
        if not _RUNTIME.exists():
            raise UpstreamError(f"sentinel runtime bulunamadı: {_RUNTIME}")
        runtime_js = _RUNTIME.read_text(encoding="utf-8")
        token_js = json.dumps(access_token)
        expr = (
            "(async()=>{"
            f"(0,eval)({json.dumps(runtime_js)});"
            "const S=window.__sentinel; if(!S) return 'NO_SENTINEL';"
            "const e=async(p)=>{const r=await fetch('/backend-api/sentinel/chat-requirements/prepare',"
            "{method:'POST',headers:{'content-type':'application/json','authorization':'Bearer '+"
            f"({token_js})" + "},credentials:'include',body:JSON.stringify({p:p})});return r.json();};"
            "const res=await S.$A(e);"
            "return JSON.stringify({persona:res.chatRequirements&&res.chatRequirements.persona,"
            "headers:res.headers,turnstile:res.turnstileToken?res.turnstileToken.length:0});"
            "})()"
        )
        ws = self._connect()
        raw = self._rpc(ws, expr)
        if raw == "NO_SENTINEL":
            raise UpstreamError("sentinel modülü enjekte edilemedi")
        data = json.loads(raw)
        return SolvedHeaders(persona=data.get("persona"), headers=data.get("headers") or {})

    def conversation(self, access_token: str, prompt: str, *,
                     model: str = "auto", parent_message_id: str = "client-created-root",
                     timeout_s: float = 60) -> dict:
        """Tek tur klasik sohbet: solve + POST /backend-api/conversation, metni döndürür."""
        headers = self.solve(access_token)
        token_js = json.dumps(access_token)
        prompt_js = json.dumps(prompt)
        model_js = json.dumps(model)
        parent_js = json.dumps(parent_message_id)
        expr = (
            "(async()=>{"
            "const M={id:crypto.randomUUID(),author:{role:'user'},"
            "content:{content_type:'text',parts:[" + prompt_js + "]}};"
            f"const H={{'content-type':'application/json','accept':'text/event-stream',"
            f"'authorization':'Bearer '+({token_js}),"
            "...(" + json.dumps(headers.headers) + ")};"
            "const r=await fetch('/backend-api/conversation',{method:'POST',headers:H,"
            "credentials:'include',body:JSON.stringify({action:'next',messages:[M],"
            f"parent_message_id:{parent_js},model:{model_js}" + "})});"
            "const st=r.status; const rd=r.body.getReader(); let acc='';"
            f"const t0=Date.now(); const LIM={int(timeout_s*1000)};"
            "while(true){const q=await rd.read(); if(q.done)break;"
            "acc+=new TextDecoder().decode(q.value); if(Date.now()-t0>LIM)break;}"
            "return JSON.stringify({status:st,body:acc});"
            "})()"
        )
        ws = self._connect()
        raw = self._rpc(ws, expr, timeout=timeout_s + 25)
        if not raw:
            raise UpstreamError("conversation yanıtı boş")
        data = json.loads(raw)
        text, conversation_id = _parse_sse(data.get("body") or "")
        return {"status": data.get("status"), "text": text,
                "conversation_id": conversation_id, "persona": headers.persona,
                "turnstile": headers.has_turnstile}


def _parse_sse(body: str) -> tuple[str, str | None]:
    """Klasik `/conversation` SSE akışından nihai asistan metnini çıkarır."""
    text = ""
    conversation_id = None
    for line in body.split("\n"):
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload in ("", "[DONE]"):
            continue
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        conversation_id = conversation_id or event.get("conversation_id")
        message = event.get("message") or {}
        if (message.get("author") or {}).get("role") != "assistant":
            continue
        parts = (message.get("content") or {}).get("parts") or []
        candidate = "".join(p for p in parts if isinstance(p, str))
        if candidate and (message.get("status") == "finished_successfully"
                          or candidate != text):
            text = candidate
    return text, conversation_id
