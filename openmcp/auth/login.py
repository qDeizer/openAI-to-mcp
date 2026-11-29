"""Tarayıcıyla OAuth 2.0 + PKCE girişi.

127.0.0.1:1455–1457 üzerinde geçici bir callback dinleyicisi açılır; dönen kod
token'a çevrilip yeni yerel hesap olarak depoya eklenir.
"""
from __future__ import annotations

import html
import secrets
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer

from openmcp.auth import oauth
from openmcp.auth.service import AuthService
from openmcp.errors import AuthError, OpenMCPError

CALLBACK_HOST = "127.0.0.1"
CALLBACK_PORTS = (1455, 1456, 1457)
CALLBACK_PATH = "/auth/callback"
LOGIN_TIMEOUT = 300
SESSION_RETENTION = 3600


@dataclass
class LoginSession:
    state: str
    verifier: str
    redirect_uri: str
    started: float = field(default_factory=time.time)
    status: str = "waiting"          # waiting | exchanging | done | error
    code: str | None = None
    error: str | None = None
    account: str | None = None

    def fail(self, message: str) -> None:
        self.status, self.error = "error", message

    def public(self) -> dict:
        return {"status": self.status, "error": self.error, "account": self.account}


class LoginManager:
    def __init__(self, auth: AuthService):
        self._auth = auth
        self._sessions: dict[str, LoginSession] = {}
        self._lock = threading.Lock()

    def start(self, timeout: int = LOGIN_TIMEOUT) -> dict:
        """Girişi başlatır; tarayıcıda açılacak adresi döndürür."""
        self._prune()
        server = self._bind()
        verifier, challenge = oauth.pkce_pair()
        state = secrets.token_urlsafe(24)
        redirect_uri = f"http://{CALLBACK_HOST}:{server.server_port}{CALLBACK_PATH}"
        session = LoginSession(state=state, verifier=verifier, redirect_uri=redirect_uri)
        with self._lock:
            self._sessions[state] = session
        threading.Thread(target=self._run, args=(server, session, time.time() + timeout),
                         daemon=True).start()
        return {"state": state, "url": oauth.authorize_url(redirect_uri, state, challenge),
                "port": server.server_port}

    def status(self, state: str) -> dict:
        with self._lock:
            session = self._sessions.get(state)
        return session.public() if session else {"status": "unknown"}

    # ------------------------------------------------------------------ iç akış
    def _bind(self) -> HTTPServer:
        manager = self
        last: Exception | None = None
        for port in CALLBACK_PORTS:
            try:
                server = HTTPServer((CALLBACK_HOST, port), _handler_for(manager))
                server.timeout = 1.0
                return server
            except OSError as exc:
                last = exc
        raise AuthError(f"Giriş için {CALLBACK_PORTS[0]}–{CALLBACK_PORTS[-1]} portları kullanılamıyor ({last})")

    def _run(self, server: HTTPServer, session: LoginSession, deadline: float) -> None:
        try:
            while time.time() < deadline and session.status == "waiting":
                server.handle_request()
            if session.status == "waiting":
                session.fail("Giriş zaman aşımına uğradı")
            if session.status != "exchanging":
                return
            tokens = oauth.OAuthClient().exchange_code(session.code or "", session.verifier,
                                                       session.redirect_uri)
            session.account = self._auth.store.add(tokens)
            try:
                self._auth.renew_cookies(session.account)
            except OpenMCPError:
                pass
            session.status = "done"
        except OpenMCPError as exc:
            session.fail(str(exc))
        finally:
            server.server_close()

    def handle_callback(self, query: dict) -> tuple[int, str, str]:
        """Callback isteğini işler → (HTTP durumu, başlık, metin)."""
        state = (query.get("state") or [""])[0]
        with self._lock:
            session = self._sessions.get(state)
        if session is None:
            return 400, "Oturum geçersiz", "Bu giriş isteği tanınmadı ya da süresi doldu."
        error = (query.get("error_description") or query.get("error") or [""])[0]
        code = (query.get("code") or [""])[0]
        if error or not code:
            session.fail(error or "Yetkilendirme kodu gelmedi")
            return 400, "Giriş tamamlanmadı", session.error or ""
        session.code, session.status = code, "exchanging"
        return 200, "Giriş tamamlandı", "Bu sekmeyi kapatıp openMCP'ye dönebilirsin."

    def _prune(self) -> None:
        cutoff = time.time() - SESSION_RETENTION
        with self._lock:
            for state in [s for s, v in self._sessions.items() if v.started < cutoff]:
                del self._sessions[state]


def _handler_for(manager: LoginManager):
    class CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            parts = urllib.parse.urlsplit(self.path)
            if parts.path != CALLBACK_PATH:
                return self._page(404, "Bulunamadı", "Bu adres giriş akışına ait değil.")
            self._page(*manager.handle_callback(urllib.parse.parse_qs(parts.query)))

        def _page(self, status: int, title: str, text: str) -> None:
            body = (
                f'<!doctype html><meta charset="utf-8"><title>{html.escape(title)}</title>'
                '<style>body{font:16px/1.5 system-ui,sans-serif;background:#0d0f14;color:#e7e9ee;'
                'display:grid;place-items:center;height:100vh;margin:0}main{text-align:center;'
                'max-width:420px;padding:32px}p{color:#9aa3b2}</style>'
                f"<main><h1>{html.escape(title)}</h1><p>{html.escape(text)}</p></main>"
            ).encode("utf-8")
            self.send_response(status)
            self.send_header("content-type", "text/html; charset=utf-8")
            self.send_header("content-length", str(len(body)))
            self.send_header("connection", "close")
            self.end_headers()
            self.wfile.write(body)

    return CallbackHandler
