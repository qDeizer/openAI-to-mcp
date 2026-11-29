"""Hesap araçları. Token ve çerez değerleri hiçbir yanıta girmez."""
from __future__ import annotations

import webbrowser

from openmcp.container import Container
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

    return [
        Tool("account_status", "Hesaplar, etkin hesap, plan ve token süresi.", schema({}), status),
        Tool("use_account", "Etkin hesabı değiştirir.", schema(_ID, ["account"]), use),
        Tool("refresh_account", "Token ve çerezleri hemen yeniler.", schema(_ID), refresh),
        Tool("login", "Tarayıcıda OAuth girişi başlatır; bağlantıyı kullanıcıya göster.",
             schema({}), login),
        Tool("login_status", "Başlatılan girişin durumu.",
             schema({"state": {"type": "string"}}, ["state"]),
             lambda args: c.login.status(args["state"])),
    ]
