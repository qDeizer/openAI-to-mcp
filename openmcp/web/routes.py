"""Web arayüzü rotaları: galeri ve görsel üretimi, hesaplar, realtime sesli oturum.

Her `register_*` işlevi yalnızca kendi alanının rotalarını kaydeder; işi servislere bırakır.
"""
from __future__ import annotations

import webbrowser

from openmcp import __version__
from openmcp.auth import parse_auth_json
from openmcp.config import DEFAULT_IMAGE_MODEL, PACKAGE_DIR
from openmcp.container import Container
from openmcp.errors import InvalidInput
from openmcp.realtime.live import DEFAULT_INSTRUCTIONS, DEFAULT_LIVE_VOICE, REALTIME_VOICES
from openmcp.web.http_app import Request, Response, Router
from openmcp.web.jobs import Busy, JobQueue

STATIC = PACKAGE_DIR / "web" / "static"


def register_pages(router: Router) -> None:
    router.add("GET", "/", lambda r: Response.file(STATIC / "gallery.html", cache="no-store"))
    router.add("GET", "/voice", lambda r: Response.file(STATIC / "voice.html", cache="no-store"))
    router.add("GET", "/favicon.ico", lambda r: Response(204))


def register_gallery(c: Container, jobs: JobQueue):
    gallery = c.gallery

    def meta(r: Request) -> Response:
        return Response.json({"auth": c.auth.status(), "counts": gallery.stats(),
                              "model": DEFAULT_IMAGE_MODEL, "version": __version__,
                              "running": jobs.running()})

    def items(r: Request) -> Response:
        try:
            limit = max(1, min(500, int(r.arg("limit", "200"))))
        except ValueError:
            limit = 200
        return Response.json({"items": gallery.items(limit, r.arg("q"))})

    def generate(r: Request) -> Response:
        spec = c.images.build_spec(r.json())
        c.auth.usable(spec.account)
        try:
            job = jobs.submit(lambda: c.images.produce(spec), n=spec.n, model=DEFAULT_IMAGE_MODEL)
        except Busy as exc:
            return Response.json({"error": str(exc)}, 429)
        return Response.json({"job": job})

    def job(r: Request) -> Response:
        found = jobs.get(r.params["id"])
        return Response.json(found) if found else Response.json({"error": "iş bulunamadı"}, 404)

    def image(r: Request) -> Response:
        path = gallery.path(r.params["name"])
        return Response.file(path) if path else Response.json({"error": "bulunamadı"}, 404)

    def thumb(r: Request) -> Response:
        path = gallery.thumbnail(r.params["name"])
        return Response.file(path) if path else Response.json({"error": "bulunamadı"}, 404)

    def delete(r: Request) -> Response:
        if not gallery.delete(r.params["name"]):
            return Response.json({"error": "bulunamadı"}, 404)
        return Response.json({"ok": True, "name": r.params["name"]})

    def register(router: Router) -> None:
        router.add("GET", "/api/meta", meta)
        router.add("GET", "/api/gallery", items)
        router.add("POST", "/api/generate", generate)
        router.add("GET", "/api/job/{id}", job)
        router.add("GET", "/img/{name}", image)
        router.add("GET", "/thumb/{name}", thumb)
        router.add("DELETE", "/api/image/{name}", delete)
    return register


def register_accounts(c: Container):
    def accounts(r: Request) -> Response:
        return Response.json({"accounts": c.auth.public_accounts(),
                              "active": c.auth.store.active_id(), "auth": c.auth.status()})

    def login(r: Request) -> Response:
        info = c.login.start()
        return Response.json({**info, "browser": webbrowser.open(info["url"], new=2)})

    def import_account(r: Request) -> Response:
        body = r.json()
        account_id = c.auth.store.add(parse_auth_json(str(body.get("auth") or "")),
                                      label=str(body.get("label") or "").strip() or None)
        c.auth.renew_cookies(account_id)
        return Response.json({"ok": True, "id": account_id,
                              "label": c.auth.store.record(account_id).label})

    def activate(r: Request) -> Response:
        c.auth.store.set_active(r.params["id"])
        return Response.json({"ok": True, "active": r.params["id"]})

    def refresh(r: Request) -> Response:
        result = c.auth.refresh(r.params["id"], force=True)
        c.auth.renew_cookies(r.params["id"])
        return Response.json({"ok": True, "refreshed": result.get("refreshed", False)})

    def remove(r: Request) -> Response:
        c.auth.store.remove(r.params["id"])
        return Response.json({"ok": True, "id": r.params["id"]})

    def register(router: Router) -> None:
        router.add("GET", "/api/auth/accounts", accounts)
        router.add("POST", "/api/auth/login", login)
        router.add("GET", "/api/auth/login/{state}", lambda r: Response.json(c.login.status(r.params["state"])))
        router.add("POST", "/api/auth/accounts/import", import_account)
        router.add("POST", "/api/auth/accounts/{id}/activate", activate)
        router.add("POST", "/api/auth/accounts/{id}/refresh", refresh)
        router.add("DELETE", "/api/auth/accounts/{id}", remove)
    return register


def register_voice(c: Container):
    def status(r: Request) -> Response:
        return Response.json({"ok": True, "auth": c.auth.status(), "voices": list(REALTIME_VOICES),
                              "defaultVoice": DEFAULT_LIVE_VOICE, "protocol": "realtime",
                              "handoff": "server"})

    def session(r: Request) -> Response:
        body = r.json()
        result = c.voice.start_realtime(str(body.get("offer") or ""),
                                        voice=str(body.get("voice") or DEFAULT_LIVE_VOICE),
                                        instructions=str(body.get("instructions") or DEFAULT_INSTRUCTIONS),
                                        history=body.get("history"))
        return Response.json({"ok": True, **result})

    def delegate(r: Request) -> Response:
        body = r.json()
        request = str(body.get("request") or "").strip()
        if not request:
            raise InvalidInput("istek boş")
        return Response.json({"ok": True, "text": c.delegation.run(
            request, session=str(body.get("session") or "web"),
            context=str(body.get("context") or ""), model=body.get("model") or None)})

    def register(router: Router) -> None:
        router.add("GET", "/api/status", status)
        router.add("GET", "/api/voices", lambda r: Response.json({"voices": list(REALTIME_VOICES),
                                                                  "default": DEFAULT_LIVE_VOICE}))
        router.add("POST", "/api/session", session)
        router.add("POST", "/api/stop", lambda r: Response.json({"ok": True}))
        router.add("POST", "/api/delegate", delegate)
    return register


def build_router(c: Container) -> Router:
    def error(status: int, message: str) -> Response:
        return Response.json({"ok": False, "error": message}, status)

    return (Router(error).include(register_pages)
            .include(register_gallery(c, JobQueue()))
            .include(register_accounts(c))
            .include(register_voice(c)))


def main(host: str = "127.0.0.1", port: int = 8788) -> None:
    """Geriye uyumluluk: web arayüzü artık birleşik sunucunun parçası."""
    from openmcp.server import main as serve_all
    serve_all(host, port)
