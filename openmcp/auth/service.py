"""Kimlik politikası: ne zaman yenileneceği, çerezlerin ne zaman tazeleneceği.

Ağa yalnızca gerçekten gerektiğinde çıkılır: token bitmek üzereyse (5 dk kala)
yenilenir, `__oailb` çerez JWT'si düşmüşse çerezler tazelenir.
"""
from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

from openmcp.auth.oauth import OAuthClient
from openmcp.auth.store import AccountStore
from openmcp.auth.tokens import Credentials
from openmcp.errors import AuthError
from openmcp.util import jwt

if TYPE_CHECKING:
    from openmcp.auth.device import DeviceStore

REFRESH_MARGIN = 300
COOKIE_MARGIN = 120


def cookies_fresh(cookies: dict[str, str]) -> bool:
    return jwt.is_fresh(cookies.get("__oailb"), COOKIE_MARGIN)


class AuthService:
    def __init__(self, store: AccountStore, oauth: OAuthClient | None = None,
                 device: "DeviceStore | None" = None):
        self.store = store
        self._oauth = oauth or OAuthClient()
        self._device = device
        self._refresh_lock = threading.Lock()

    def _device_did(self) -> str | None:
        if self._device is None:
            return None
        try:
            return self._device.load().oai_did
        except (OSError, ValueError):
            return None

    # ------------------------------------------------------------------ kimlik
    def credentials(self, account: str | None = None, *, force: bool = False) -> Credentials:
        """İstek için hazır kimlik. `force=True` token'ı koşulsuz yeniler (401 sonrası)."""
        account_id = self.store.resolve(account)
        tokens = self.store.tokens(account_id)
        if not tokens.access_token:
            raise AuthError(f"{account_id} için access_token yok — giriş gerekiyor")

        expires = tokens.expires_at
        if force or (expires and expires - REFRESH_MARGIN <= time.time()):
            try:
                self.refresh(account_id, force=force)
            except AuthError:
                if force or not expires or expires <= time.time():
                    raise
            tokens = self.store.tokens(account_id)

        cookies = self.store.cookies(account_id)
        if not cookies_fresh(cookies):
            cookies = self.renew_cookies(account_id) or cookies
        return Credentials(access_token=tokens.access_token or "",
                           account_id=tokens.account_id, cookies=cookies,
                           oai_did=self._device_did())

    def refresh(self, account: str | None = None, *, force: bool = False) -> dict:
        """refresh_token ile yeniler. Zorlanmadıkça sunucunun `earliest_refresh_at` sınırına uyar."""
        account_id = self.store.resolve(account)
        with self._refresh_lock:
            tokens = self.store.tokens(account_id)
            if not tokens.refresh_token:
                raise AuthError("refresh_token yok — hesabı yeniden bağla")
            earliest = self.store.record(account_id).earliest_refresh_at
            if not force and earliest and time.time() < earliest - REFRESH_MARGIN:
                return {"refreshed": False, "reason": "erken", "at": earliest}
            fresh, earliest = self._oauth.refresh(tokens.refresh_token)
            fresh = fresh.with_account_id(fresh.account_id or tokens.account_id)
            self.store.save_tokens(account_id, fresh, earliest_refresh_at=earliest)
        return {"refreshed": True, "expires_at": fresh.expires_at}

    def renew_cookies(self, account: str | None = None) -> dict[str, str]:
        account_id = self.store.resolve(account)
        tokens = self.store.tokens(account_id)
        if not tokens.access_token:
            return {}
        old = self.store.cookies(account_id)
        creds = Credentials(tokens.access_token, tokens.account_id, old)
        status, received = self._oauth.fetch_session_cookies(creds)
        if status in (401, 403):
            self.refresh(account_id, force=True)
            tokens = self.store.tokens(account_id)
            creds = Credentials(tokens.access_token or "", tokens.account_id, old)
            status, received = self._oauth.fetch_session_cookies(creds)
        if not received:
            return {}
        cookies = {**old, **received}
        self.store.save_cookies(account_id, cookies)
        self._remember_device_cookies(cookies)
        return cookies

    def _remember_device_cookies(self, cookies: dict[str, str]) -> None:
        """Gerçek `Set-Cookie` değerlerini cihaz kimliğine işle (oai-did çerezi dahil)."""
        if self._device is None:
            return
        try:
            identity = self._device.load()
            self._device.save(identity.with_cookies(cookies))
        except (OSError, ValueError):
            pass

    # ------------------------------------------------------------------ görünüm
    def public_accounts(self) -> list[dict]:
        """Token ve çerez değeri içermeyen hesap listesi."""
        active = self.store.active_id()
        now = int(time.time())
        out = []
        for record in self.store.records():
            tokens = self.store.tokens(record.id)
            expires = tokens.expires_at
            account_ref = str(tokens.account_id or "")
            out.append({
                "id": record.id,
                "label": record.label,
                "kind": record.kind,
                "email": tokens.email or record.email,
                "plan": tokens.plan or record.plan,
                "account": f"…{account_ref[-4:]}" if len(account_ref) >= 4 else "",
                "expires_at": expires or None,
                "expires_in": max(0, expires - now) if expires else None,
                "has_refresh": bool(tokens.refresh_token),
                "cookies": cookies_fresh(self.store.cookies(record.id)),
                "active": record.id == active,
            })
        out.sort(key=lambda a: (not a["active"], a["kind"] != "codex", a["label"].lower()))
        return out

    def status(self) -> dict:
        accounts = self.public_accounts()
        active = next((a for a in accounts if a["active"]), None)
        if active is None:
            return {"ok": False, "reason": "etkin hesap yok"}
        base = {"label": active["label"], "account": active["account"],
                "email": active["email"], "plan": active["plan"],
                "expires_in": active["expires_in"], "cookies": active["cookies"]}
        if not active["expires_at"] and not active["has_refresh"]:
            return {**base, "ok": False, "reason": "giriş yapılmamış", "hint": "Hesaplar'dan giriş yap"}
        if not active["has_refresh"] and not active["expires_in"]:
            return {**base, "ok": False, "reason": "oturum süresi doldu", "hint": "Hesabı yenile"}
        return {**base, "ok": True}

    def usable(self, account: str | None) -> dict:
        """Hesap bir iş için kullanılabilir mi? Değilse AuthError."""
        account_id = self.store.resolve(account)
        info = next(a for a in self.public_accounts() if a["id"] == account_id)
        if not info["has_refresh"] and not info["expires_in"]:
            raise AuthError(f"{info['label']}: oturum süresi doldu, hesabı yenile")
        return info
