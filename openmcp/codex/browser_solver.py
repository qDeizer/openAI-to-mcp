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
import socket
import subprocess
import tempfile
import time
import urllib.request
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from openmcp.codex.conversation_parse import parse_conversation_stream
from openmcp.codex.conversation_request import ConversationRequest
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

    def __init__(self, *, port: int | None = None, timeout: float = 60):
        self._requested_port = port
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
        if self._proc is not None and self._proc.poll() is None:
            return
        self.close()
        browser = find_browser()
        if browser is None:
            raise UpstreamError("turnstile için Edge/Chrome bulunamadı")
        self._profile = tempfile.mkdtemp(prefix="openmcp-cdp-")
        try:
            stderr_path = Path(self._profile) / "cdp.stderr"
            with stderr_path.open("wb") as stderr:
                port = self._requested_port
                if not port:
                    with socket.socket() as listener:
                        listener.bind(("127.0.0.1", 0))
                        port = listener.getsockname()[1]
                self._port = port
                args = [browser, "--headless=new", f"--remote-debugging-port={port}",
                        f"--user-data-dir={self._profile}", "--no-first-run", "--disable-gpu",
                        "--no-default-browser-check", "about:blank"]
                self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=stderr)
            self._wait_for_cdp(stderr_path)
        except BaseException:
            self.close()
            raise

    def _require_browser_running(self) -> None:
        if self._proc is None or self._proc.poll() is not None:
            raise UpstreamError("headless tarayıcı çalışmıyor")

    def _wait_for_cdp(self, stderr_path: Path) -> None:
        address = f"127.0.0.1:{self._port}"
        prefix = b"DevTools listening on "
        announcement = prefix + f"ws://{address}/devtools/browser/".encode()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            self._require_browser_running()
            # Match Chromium's own announcement to catch a port claimed between bind and launch.
            announced = next((line for line in stderr_path.read_bytes().splitlines()
                              if line.startswith(announcement)), None)
            if announced:
                try:
                    with urllib.request.urlopen(f"http://{address}/json/version", timeout=2) as response:
                        browser_ws = json.load(response).get("webSocketDebuggerUrl")
                except (OSError, ValueError):
                    pass
                else:
                    self._require_browser_running()
                    if isinstance(browser_ws, str) and prefix + browser_ws.encode() == announced:
                        return
                    raise UpstreamError("CDP başlatılan tarayıcıya ait değil")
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
            if self._proc.poll() is None:
                with suppress(ProcessLookupError):
                    self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    self._proc.kill()
                self._proc.wait()
            self._proc = None
        if self._profile:
            with suppress(FileNotFoundError):
                shutil.rmtree(self._profile)
            self._profile = None

    # ------------------------------------------------------------------ CDP
    def _page_ws(self) -> str:
        with urllib.request.urlopen(f"http://127.0.0.1:{self._port}/json", timeout=5) as response:
            tabs = json.load(response)
        pages = [t for t in tabs if t.get("type") == "page"]
        if pages:
            return pages[0]["webSocketDebuggerUrl"]
        req = urllib.request.Request(
            f"http://127.0.0.1:{self._port}/json/new?https://chatgpt.com/", method="PUT")
        with urllib.request.urlopen(req, timeout=10) as response:
            return json.load(response)["webSocketDebuggerUrl"]

    def _connect(self):
        import websocket
        self._require_browser_running()
        if self._ws is not None:
            return self._ws
        page_ws = self._page_ws()
        self._require_browser_running()
        ws = websocket.create_connection(page_ws, timeout=20)
        try:
            self._require_browser_running()
            deadline = time.monotonic() + 20
            ws.send(json.dumps({"id": 1, "method": "Page.enable"}))
            ws.send(json.dumps({"id": 3, "method": "Page.navigate",
                                "params": {"url": "https://chatgpt.com/"}}))
            while time.monotonic() < deadline:
                try:
                    origin = self._eval(ws, "location.origin", deadline=deadline)
                except UpstreamError:
                    origin = None
                if origin == "https://chatgpt.com":
                    self._ws = ws
                    return ws
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
            raise UpstreamError("tarayıcı origin doğrulanamadı: https://chatgpt.com")
        except BaseException:
            with suppress(Exception):
                ws.close()
            raise

    def _eval(self, ws, expr: str, *, deadline: float | None = None):
        self._msg_id += 1
        req_id = self._msg_id
        end = deadline if deadline is not None else time.monotonic() + 10
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise UpstreamError("tarayıcı eval zaman aşımı")
        ws.settimeout(remaining)
        ws.send(json.dumps({"id": req_id, "method": "Runtime.evaluate",
                            "params": {"expression": expr, "returnByValue": True}}))
        remaining = end - time.monotonic()
        while remaining > 0:
            try:
                ws.settimeout(remaining)
                msg = json.loads(ws.recv())
            except Exception:
                raise UpstreamError("tarayıcı bağlantısı koptu")
            if msg.get("id") == req_id:
                return msg.get("result", {}).get("result", {}).get("value")
            remaining = end - time.monotonic()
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
        request = ConversationRequest(prompt=prompt, model=model,
                                      parent_message_id=parent_message_id)
        expr = (
            "(async()=>{"
            "const M=" + json.dumps(request.message()) + ";"
            f"const H={{'content-type':'application/json','accept':'text/event-stream',"
            f"'authorization':'Bearer '+({json.dumps(access_token)}),"
            "...(" + json.dumps(headers.headers) + ")};"
            "const r=await fetch('/backend-api/conversation',{method:'POST',headers:H,"
            "credentials:'include',body:JSON.stringify({action:'next',messages:[M],"
            f"parent_message_id:{json.dumps(request.parent_message_id)},"
            f"model:{json.dumps(request.model)}" + "})});"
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
        reply = parse_conversation_stream(data.get("body") or "")
        return {"status": data.get("status"), "text": reply.text,
                "conversation_id": reply.conversation_id, "persona": headers.persona,
                "turnstile": headers.has_turnstile}
