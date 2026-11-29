"""OpenAI OAuth uçlarıyla konuşan ağ katmanı (Codex CLI'nin public client'ı)."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import urllib.parse

from openmcp.auth.tokens import Credentials, TokenSet
from openmcp.errors import AuthError, UpstreamError
from openmcp.transport import http
from openmcp.transport.identity import EXEC

CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
AUTHORIZE_URL = "https://auth.openai.com/oauth/authorize"
TOKEN_URL = "https://auth.openai.com/oauth/token"
SCOPE = "openid profile email offline_access api.connectors.read api.connectors.invoke"
ME_URL = "https://chatgpt.com/backend-api/me"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def pkce_pair() -> tuple[str, str]:
    """(verifier, challenge) — RFC 7636 S256."""
    verifier = _b64url(secrets.token_bytes(64))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def authorize_url(redirect_uri: str, state: str, challenge: str) -> str:
    params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": redirect_uri,
        "scope": SCOPE,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "id_token_add_organizations": "true",
        "codex_cli_simplified_flow": "true",
        "originator": EXEC.originator,
    }
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode(params)


class OAuthClient:
    def __init__(self, timeout: float = 30):
        self._timeout = timeout

    def _token_request(self, fields: dict) -> dict:
        body = urllib.parse.urlencode(fields).encode("utf-8")
        headers = [("content-type", "application/x-www-form-urlencoded"),
                   ("accept", "application/json"),
                   ("user-agent", EXEC.user_agent)]
        try:
            resp = http.request("POST", TOKEN_URL, headers, body, self._timeout)
        except UpstreamError as exc:
            raise AuthError(f"Token ucuna ulaşılamadı: {exc}") from None
        if not resp.ok:
            raise AuthError(f"Token ucu HTTP {resp.status}: {resp.text(500)}")
        result = resp.json()
        if not result.get("access_token"):
            raise AuthError("Token yanıtında access_token yok")
        return result

    def refresh(self, refresh_token: str) -> tuple[TokenSet, int]:
        """refresh_token grant → (yeni token'lar, earliest_refresh_at)."""
        result = self._token_request({"grant_type": "refresh_token",
                                      "refresh_token": refresh_token,
                                      "client_id": CLIENT_ID, "scope": SCOPE})
        tokens = TokenSet.from_dict({
            "access_token": result["access_token"],
            "id_token": result.get("id_token"),
            "refresh_token": result.get("refresh_token") or refresh_token,
        })
        return tokens, int(result.get("earliest_refresh_at") or 0)

    def exchange_code(self, code: str, verifier: str, redirect_uri: str) -> TokenSet:
        result = self._token_request({"grant_type": "authorization_code",
                                      "client_id": CLIENT_ID, "code": code,
                                      "redirect_uri": redirect_uri,
                                      "code_verifier": verifier})
        return TokenSet.from_dict(result)

    def fetch_session_cookies(self, creds: Credentials) -> tuple[int, dict[str, str]]:
        """Yetkili bir `GET /me` ile oturum çerezlerini toplar → (HTTP durumu, çerezler).

        ChatGPT her yetkili yanıtta `__oailb` dahil çerezleri `Set-Cookie` ile
        yeniden dağıtıyor; ayrı bir uç gerekmiyor.
        """
        headers = creds.auth_headers() + [("accept", "application/json"),
                                          ("user-agent", EXEC.user_agent)]
        if creds.cookies:
            headers.append(("cookie", creds.cookie_header()))
        try:
            resp = http.request("GET", ME_URL, headers, None, self._timeout)
        except UpstreamError:
            return 0, {}
        return resp.status, http.parse_set_cookies(resp.set_cookies)


def parse_auth_json(text: str) -> TokenSet:
    """`~/.codex/auth.json` içeriğinden token kümesi."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise AuthError(f"JSON okunamadı: {exc}") from None
    tokens = data.get("tokens") if isinstance(data, dict) else None
    if not isinstance(tokens, dict) or not tokens.get("access_token"):
        raise AuthError("auth.json içinde `tokens.access_token` yok")
    return TokenSet.from_dict(tokens)
