"""Hesap deposu: yerel hesaplar `accounts.json`, Codex CLI hesabı `~/.codex/auth.json`.

Codex CLI hesabı ("codex") her zaman vardır ve silinemez; token'ları Codex'in
kendi dosyasında kalır ve yenilenen değerler oraya atomik olarak yazılır —
böylece `codex` CLI ile paylaşılan oturum bozulmaz.
"""
from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from openmcp.auth.tokens import TokenSet
from openmcp.errors import AuthError
from openmcp.util.files import read_json, write_json

CODEX_ID = "codex"


@dataclass(frozen=True)
class AccountRecord:
    id: str
    kind: str              # "codex" | "local"
    label: str
    email: str = ""
    plan: str = ""
    earliest_refresh_at: int = 0


class AccountStore:
    def __init__(self, store_path: Path, codex_auth_path: Path, codex_cookies_path: Path):
        self._path = store_path
        self._codex_auth = codex_auth_path
        self._codex_cookies = codex_cookies_path
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ ham depo
    def _load(self) -> dict:
        data = read_json(self._path, None)
        if not isinstance(data, dict) or not isinstance(data.get("accounts"), dict):
            data = {"version": 1, "active": CODEX_ID, "accounts": {}}
        data["accounts"].setdefault(CODEX_ID, {"kind": "codex", "label": "Codex CLI"})
        data.setdefault("active", CODEX_ID)
        return data

    def _save(self, data: dict) -> None:
        write_json(self._path, data, private=True)

    def _entry(self, data: dict, account_id: str) -> dict:
        entry = data["accounts"].get(account_id)
        if entry is None:
            raise AuthError(f"Hesap yok: {account_id}")
        return entry

    # ------------------------------------------------------------------ okuma
    def active_id(self) -> str:
        with self._lock:
            return self._load()["active"]

    def resolve(self, account_id: str | None) -> str:
        """Boşsa etkin hesabı verir; bilinmeyen kimlikte AuthError."""
        with self._lock:
            data = self._load()
            account_id = account_id or data["active"]
            self._entry(data, account_id)
            return account_id

    def records(self) -> list[AccountRecord]:
        with self._lock:
            data = self._load()
        return [self._record(account_id, entry) for account_id, entry in data["accounts"].items()]

    def record(self, account_id: str) -> AccountRecord:
        with self._lock:
            return self._record(account_id, self._entry(self._load(), account_id))

    @staticmethod
    def _record(account_id: str, entry: dict) -> AccountRecord:
        kind = entry.get("kind", "local")
        return AccountRecord(
            id=account_id, kind=kind,
            label=entry.get("label") or ("Codex CLI" if kind == "codex" else "Hesap"),
            email=entry.get("email", ""), plan=entry.get("plan", ""),
            earliest_refresh_at=int(entry.get("earliest_refresh_at") or 0))

    def tokens(self, account_id: str) -> TokenSet:
        with self._lock:
            entry = self._entry(self._load(), account_id)
            if entry.get("kind") == "codex":
                return TokenSet.from_dict((read_json(self._codex_auth, {}) or {}).get("tokens"))
            return TokenSet.from_dict(entry.get("tokens"))

    def cookies(self, account_id: str) -> dict[str, str]:
        with self._lock:
            entry = self._entry(self._load(), account_id)
            raw = (read_json(self._codex_cookies, {}) if entry.get("kind") == "codex"
                   else entry.get("cookies"))
        return {str(k): str(v) for k, v in (raw or {}).items()}

    # ------------------------------------------------------------------ yazma
    def save_tokens(self, account_id: str, tokens: TokenSet, *, earliest_refresh_at: int = 0) -> None:
        with self._lock:
            data = self._load()
            entry = self._entry(data, account_id)
            if entry.get("kind") == "codex":
                self._write_codex_tokens(tokens)
                entry["earliest_refresh_at"] = earliest_refresh_at
            else:
                entry.update(tokens=tokens.to_dict(), updated=int(time.time()),
                             earliest_refresh_at=earliest_refresh_at,
                             email=tokens.email or entry.get("email", ""),
                             plan=tokens.plan or entry.get("plan", ""))
            self._save(data)

    def _write_codex_tokens(self, tokens: TokenSet) -> None:
        data = read_json(self._codex_auth, {}) or {}
        current = dict(data.get("tokens") or {})
        current.update({k: v for k, v in tokens.to_dict().items() if v})
        data["tokens"] = current
        now = time.time()
        data["last_refresh"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + \
            f".{int(now % 1 * 1e9):09d}Z"
        write_json(self._codex_auth, data, indent=2, private=True)

    def save_cookies(self, account_id: str, cookies: dict[str, str]) -> None:
        with self._lock:
            data = self._load()
            entry = self._entry(data, account_id)
            if entry.get("kind") == "codex":
                write_json(self._codex_cookies, cookies, private=True)
                return
            entry["cookies"] = cookies
            self._save(data)

    def set_active(self, account_id: str) -> None:
        with self._lock:
            data = self._load()
            self._entry(data, account_id)
            data["active"] = account_id
            self._save(data)

    def add(self, tokens: TokenSet, label: str | None = None, *, activate: bool = True) -> str:
        if not tokens.access_token:
            raise AuthError("access_token yok")
        with self._lock:
            data = self._load()
            account_id = self._new_id(data)
            now = int(time.time())
            data["accounts"][account_id] = {
                "kind": "local",
                "label": label or tokens.email or f"Hesap {account_id}",
                "email": tokens.email, "plan": tokens.plan,
                "tokens": tokens.to_dict(), "cookies": {},
                "created": now, "updated": now,
            }
            if activate:
                data["active"] = account_id
            self._save(data)
            return account_id

    def remove(self, account_id: str) -> None:
        if account_id == CODEX_ID:
            raise AuthError("Codex CLI hesabı silinemez")
        with self._lock:
            data = self._load()
            self._entry(data, account_id)
            del data["accounts"][account_id]
            if data["active"] == account_id:
                data["active"] = CODEX_ID
            self._save(data)

    @staticmethod
    def _new_id(data: dict) -> str:
        while True:
            candidate = secrets.token_hex(4)
            if candidate not in data["accounts"]:
                return candidate
