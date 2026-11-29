"""Hesap araçları. Token ve çerez değerleri hiçbir yanıta girmez."""
from __future__ import annotations

import webbrowser
from pathlib import Path

from openmcp.auth import parse_auth_json
from openmcp.container import Container
from openmcp.errors import InvalidInput
from openmcp.mcp.protocol import Tool, schema

_ID = {"account": {"type": "string", "description": "Hesap kimliği (account_status)"}}


def tools(c: Container) -> list[Tool]:
    def status(args: dict) -> dict:
        return {"auth": c.auth.status(), "accounts": c.auth.public_accounts()}

    def use(args: dict) -> dict:
        c.auth.store.set_active(args["account"])
        return {"ok": True, "active": args["account"]}

    def refresh(args: dict) -> dict:
        result = c.auth.refresh(args.get("account"), force=True)
        c.auth.renew_cookies(args.get("account"))
        return {"ok": True, **result}

    def login(args: dict) -> dict:
        info = c.login.start()
        opened = webbrowser.open(info["url"], new=2)
        return {"state": info["state"], "url": info["url"], "browser_opened": opened,
                "hint": "Tarayıcıda giriş yap; sonra login_status ya da account_status ile doğrula."}

    def import_account(args: dict) -> dict:
        raw = str(args.get("auth") or "")
        if raw and not raw.lstrip().startswith("{"):
            path = Path(raw).expanduser()
            if not path.is_file():
                raise InvalidInput(f"auth.json bulunamadı: {raw}")
            raw = path.read_text(encoding="utf-8")
        account_id = c.auth.store.add(parse_auth_json(raw),
                                      label=str(args.get("label") or "").strip() or None)
        c.auth.renew_cookies(account_id)
        return {"ok": True, "id": account_id}

    def remove_account(args: dict) -> dict:
        c.auth.store.remove(args["account"])
        return {"ok": True, "removed": args["account"]}

    return [
        Tool("account_status", "Hesaplar, etkin hesap, plan ve token süresi.", schema({}), status),
        Tool("use_account", "Etkin hesabı değiştirir.", schema(_ID, ["account"]), use),
        Tool("refresh_account", "Token ve çerezleri hemen yeniler.", schema(_ID), refresh),
        Tool("login", "Tarayıcıda OAuth girişi başlatır; bağlantıyı kullanıcıya göster.",
             schema({}), login),
        Tool("login_status", "Başlatılan girişin durumu.",
             schema({"state": {"type": "string"}}, ["state"]),
             lambda args: c.login.status(args["state"])),
        Tool("import_account", "auth.json içeriğinden (ya da dosya yolundan) hesap ekler.",
             schema({"auth": {"type": "string", "description": "auth.json metni ya da yolu"},
                     "label": {"type": "string"}}, ["auth"]), import_account),
        Tool("remove_account", "Hesabı depodan siler.", schema(_ID, ["account"]), remove_account),
    ]
