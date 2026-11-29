"""Kimlik değer nesneleri."""
from __future__ import annotations

from dataclasses import dataclass, field

from openmcp.util import jwt

_AUTH_CLAIM = "https://api.openai.com/auth"
_PROFILE_CLAIM = "https://api.openai.com/profile"


@dataclass(frozen=True)
class TokenSet:
    access_token: str | None = None
    refresh_token: str | None = None
    id_token: str | None = None
    account_id: str | None = None

    @classmethod
    def from_dict(cls, data: dict | None) -> "TokenSet":
        data = data or {}
        tokens = cls(access_token=data.get("access_token"),
                     refresh_token=data.get("refresh_token"),
                     id_token=data.get("id_token"),
                     account_id=data.get("account_id"))
        if not tokens.account_id:
            tokens = tokens.with_account_id(tokens.derived_account_id())
        return tokens

    def to_dict(self) -> dict:
        return {"id_token": self.id_token, "access_token": self.access_token,
                "refresh_token": self.refresh_token, "account_id": self.account_id}

    def with_account_id(self, account_id: str | None) -> "TokenSet":
        return TokenSet(self.access_token, self.refresh_token, self.id_token, account_id)

    # ------------------------------------------------------------------ claims
    @property
    def expires_at(self) -> int:
        return jwt.expiry(self.access_token)

    def derived_account_id(self) -> str | None:
        for token in (self.id_token, self.access_token):
            payload = jwt.claims(token)
            for source in (payload.get(_AUTH_CLAIM) or {}, payload):
                value = source.get("chatgpt_account_id") or source.get("account_id")
                if value:
                    return str(value)
        return None

    @property
    def email(self) -> str:
        for token in (self.id_token, self.access_token):
            payload = jwt.claims(token)
            value = (payload.get(_PROFILE_CLAIM) or {}).get("email") or payload.get("email")
            if value:
                return str(value)
        return ""

    @property
    def plan(self) -> str:
        for token in (self.id_token, self.access_token):
            value = (jwt.claims(token).get(_AUTH_CLAIM) or {}).get("chatgpt_plan_type")
            if value:
                return str(value)
        return ""


@dataclass(frozen=True)
class Credentials:
    """Bir isteğe eklenecek hazır kimlik."""

    access_token: str
    account_id: str | None = None
    cookies: dict[str, str] = field(default_factory=dict)
    # ChatGPT (OAuth plan) kimliği mi, yoksa ham API anahtarı mı? Attestation başlığı
    # yalnız ChatGPT kimliğinde eklenir (Codex `auth.is_chatgpt_auth` karşılığı).
    is_chatgpt: bool = True
    # Cihaz kimliği: `oai-did` (başlık + çerez). Boşsa gönderilmez.
    oai_did: str | None = None

    def auth_headers(self) -> list[tuple[str, str]]:
        headers = [("authorization", f"Bearer {self.access_token}")]
        if self.account_id:
            headers.append(("chatgpt-account-id", self.account_id))
        if self.oai_did:
            headers.append(("oai-did", self.oai_did))
        return headers

    def cookie_header(self) -> str:
        cookies = dict(self.cookies)
        if self.oai_did:
            cookies.setdefault("oai-did", self.oai_did)
        return "; ".join(f"{k}={v}" for k, v in cookies.items())
