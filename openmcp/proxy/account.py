"""Kullanım/kota, anahtar durumu, hesaplar ve Codex ajanı uçları.

    GET  /v1/usage              plan, 5 saatlik ve haftalık pencere, kredi, tek satır özet
    GET  /v1/key/status         9router biçimi: isActive, remainingPercent, isLimitReached…
    GET  /v1/accounts           hesaplar ve etkin hesap
    POST /v1/accounts/{id}/activate | refresh   ·   DELETE /v1/accounts/{id}
    POST /v1/accounts/import    {auth: "<auth.json>", label}
    POST /v1/accounts/login     OAuth girişini başlatır  ·  GET /v1/accounts/login/{state}
    POST /v1/voice/delegate     {request, context, session, model} → sesli okunacak sonuç
    POST /v1/agent              {prompt, cwd, model, effort, sandbox, session} → Codex ajanı
"""
from __future__ import annotations

from openmcp.auth import parse_auth_json
from openmcp.container import Container
from openmcp.errors import InvalidInput
from openmcp.web.http_app import Request, Response, Router


def remaining_percent(usage: dict) -> float | None:
    """Kısıtlayıcı pencere: 5 saatlik ve haftalık kalanın küçüğü (UsageService hesaplar)."""
    return usage.get("remaining_percent")


def register(c: Container):
    def usage(r: Request) -> Response:
        data = c.usage.usage(r.arg("account") or None, fresh=r.arg("fresh") in ("1", "true"))
        return Response.json({"object": "usage", **data})

    def key_status(r: Request) -> Response:
        data = c.usage.usage(r.arg("account") or None)
        reset = [w.get("resets_at_iso") for w in (data.get("primary"), data.get("secondary"))
                 if w and w.get("left_percent") == remaining_percent(data)]
        return Response.json({
            "object": "api_key.status", "isActive": data.get("allowed") is not False,
            "remainingPercent": remaining_percent(data), "package": data.get("plan"),
            "isLimitReached": bool(data.get("limit_reached")), "isExpired": False,
            "expiresAt": None, "resetsAt": reset[0] if reset else None,
            "windows": {"five_hour": data.get("primary"), "weekly": data.get("secondary")},
            "credits": data.get("credits"), "summary": data.get("summary"),
            "allowedCombos": c.models.advertised()})

    def accounts(r: Request) -> Response:
        return Response.json({"object": "list", "data": c.auth.public_accounts(),
                              "active": c.auth.store.active_id(), "auth": c.auth.status()})

    def account_action(r: Request) -> Response:
        account, action = r.params["id"], r.params["action"]
        if action == "activate":
            c.auth.store.set_active(account)
        elif action == "refresh":
            c.auth.refresh(account, force=True)
        else:
            raise InvalidInput(f"bilinmeyen eylem: {action}")
        return Response.json({"ok": True, **c.auth.status()})

    def import_account(r: Request) -> Response:
        body = r.json()
        account_id = c.auth.store.add(parse_auth_json(str(body.get("auth") or "")),
                                      label=str(body.get("label") or "").strip() or None)
        c.auth.renew_cookies(account_id)
        return Response.json({"ok": True, "id": account_id})

    def remove_account(r: Request) -> Response:
        c.auth.store.remove(r.params["id"])
        return Response.json({"ok": True, "removed": r.params["id"]})

    def login(r: Request) -> Response:
        info = c.login.start()
        return Response.json({"state": info["state"], "url": info["url"]})

    def delegate(r: Request) -> Response:
        body = r.json()
        request = str(body.get("request") or "").strip()
        if not request:
            raise InvalidInput("`request` gerekli")
        return Response.json({"text": c.delegation.run(
            request, session=str(body.get("session") or "default"),
            context=str(body.get("context") or ""), model=body.get("model") or None)})

    def agent(r: Request) -> Response:
        body = r.json()
        if not str(body.get("prompt") or "").strip():
            raise InvalidInput("`prompt` gerekli")
        result = c.agent.run(body["prompt"], cwd=body.get("cwd"), model=body.get("model"),
                             effort=body.get("effort"), sandbox=body.get("sandbox") or "read-only",
                             session=body.get("session"), images=body.get("images"),
                             timeout=float(body.get("timeout") or 900))
        return Response.json({k: result.get(k) for k in ("text", "thread_id", "usage", "seconds")})

    def register_routes(router: Router) -> None:
        for prefix in ("/v1", ""):
            router.add("GET", f"{prefix}/usage", usage)
            router.add("GET", f"{prefix}/key/status", key_status)
            router.add("GET", f"{prefix}/accounts", accounts)
            router.add("POST", f"{prefix}/accounts/import", import_account)
            router.add("POST", f"{prefix}/accounts/login", login)
            router.add("GET", f"{prefix}/accounts/login/{{state}}",
                       lambda r: Response.json(c.login.status(r.params["state"])))
            router.add("POST", f"{prefix}/accounts/{{id}}/{{action}}", account_action)
            router.add("DELETE", f"{prefix}/accounts/{{id}}", remove_account)
            router.add("POST", f"{prefix}/voice/delegate", delegate)
            router.add("POST", f"{prefix}/agent", agent)
    return register_routes
