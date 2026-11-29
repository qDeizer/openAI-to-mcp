"""Web UI rotaları, gerçek Request/Response ve sahte servisler."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from openmcp import __version__
from openmcp.auth import TokenSet
from openmcp.config import DEFAULT_IMAGE_MODEL
from openmcp.errors import AuthError
from openmcp.images.service import ImageSpec
from openmcp.voice.broker import DEFAULT_INSTRUCTIONS, DEFAULT_VOICE, VOICES
from openmcp.web import http_app, routes
from openmcp.web.http_app import Request, Response
from openmcp.web.jobs import Busy, JobQueue


def _guess_type(filename):
    return {".html": "text/html", ".png": "image/png"}[Path(filename).suffix], None


class WebRouteTests(unittest.TestCase):
    def setUp(self):
        self.c = SimpleNamespace(
            auth=Mock(), gallery=Mock(), images=Mock(), login=Mock(),
            voice=Mock(), delegation=Mock(),
        )
        self.jobs = Mock(spec=JobQueue)
        with patch.object(routes, "JobQueue", return_value=self.jobs):
            self.router = routes.build_router(self.c)
        # Keep the first file test independent of the system MIME database.
        self.enterContext(patch.object(http_app, "mimetypes", SimpleNamespace(guess_type=_guess_type)))

    def _dispatch(self, method, path, *, query=None, body=None):
        raw = json.dumps(body).encode("utf-8") if body is not None else b""
        return self.router.dispatch(Request(method, path, query or {}, {}, raw))

    def _assert_json(self, response, status, payload):
        self.assertIsInstance(response, Response)
        self.assertEqual(response.status, status)
        self.assertEqual(response.content_type, "application/json; charset=utf-8")
        self.assertEqual(json.loads(response.body), payload)

    def test_html_pages_are_served_without_caching(self):
        for path, filename in (("/", "gallery.html"), ("/voice", "voice.html")):
            with self.subTest(path=path):
                response = self._dispatch("GET", path)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.body, (routes.STATIC / filename).read_bytes())
                self.assertEqual(response.content_type, "text/html; charset=utf-8")
                self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_favicon_returns_no_content(self):
        response = self._dispatch("GET", "/favicon.ico")
        self.assertEqual((response.status, response.body), (204, b""))

    def test_meta_reports_gallery_and_auth_state(self):
        status, counts = {"logged_in": True}, {"images": 3}
        self.c.auth.status.return_value = status
        self.c.gallery.stats.return_value = counts
        self.jobs.running.return_value = 1
        response = self._dispatch("GET", "/api/meta")
        self._assert_json(response, 200, {"auth": status, "counts": counts,
                                         "model": DEFAULT_IMAGE_MODEL, "version": __version__,
                                         "running": 1})

    def test_gallery_applies_search_and_sanitizes_limit(self):
        self.c.gallery.items.return_value = [{"name": "kedi.png"}]
        for limits, expected in (([], 200), (["invalid"], 200), (["0"], 1),
                                 (["27", "9"], 27), (["999"], 500)):
            with self.subTest(limits=limits):
                response = self._dispatch("GET", "/api/gallery",
                                          query={"limit": limits, "q": ["kedi"]})
                self._assert_json(response, 200, {"items": [{"name": "kedi.png"}]})
                self.c.gallery.items.assert_called_with(expected, "kedi")

    def test_generate_queues_work_with_image_count_and_model(self):
        body = {"prompt": "a cat", "n": 2, "account": "work"}
        spec = ImageSpec(**body)
        self.c.images.build_spec.return_value = spec
        self.jobs.submit.return_value = "job-1"
        response = self._dispatch("POST", "/api/generate", body=body)
        self._assert_json(response, 200, {"job": "job-1"})
        self.c.images.build_spec.assert_called_once_with(body)
        self.c.auth.usable.assert_called_once_with("work")
        self.jobs.submit.assert_called_once()
        self.assertEqual(self.jobs.submit.call_args.kwargs, {"n": 2, "model": DEFAULT_IMAGE_MODEL})
        self.c.images.produce.assert_not_called()
        work = self.jobs.submit.call_args.args[0]
        self.assertIs(work(), self.c.images.produce.return_value)
        self.c.images.produce.assert_called_once_with(spec)

    def test_generate_rejects_unusable_account_before_queueing(self):
        self.c.images.build_spec.return_value = ImageSpec(prompt="a cat", account="work")
        self.c.auth.usable.side_effect = AuthError("account unavailable")
        response = self._dispatch("POST", "/api/generate", body={"prompt": "a cat"})
        self._assert_json(response, 401, {"ok": False, "error": "account unavailable"})
        self.jobs.submit.assert_not_called()

    def test_generate_returns_429_when_jobs_are_busy(self):
        self.c.images.build_spec.return_value = ImageSpec(prompt="a cat")
        self.jobs.submit.side_effect = Busy("queue full")
        response = self._dispatch("POST", "/api/generate", body={"prompt": "a cat"})
        self._assert_json(response, 429, {"error": "queue full"})

    def test_job_returns_current_state(self):
        job = {"state": "done", "n": 2}
        self.jobs.get.return_value = job
        self._assert_json(self._dispatch("GET", "/api/job/job-1"), 200, job)
        self.jobs.get.assert_called_once_with("job-1")

    def test_unknown_job_returns_404(self):
        self.jobs.get.return_value = None
        self._assert_json(self._dispatch("GET", "/api/job/unknown"), 404,
                          {"error": "iş bulunamadı"})

    def test_image_and_thumbnail_serve_the_path_selected_by_gallery(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for prefix, resolve, content in (("/img", self.c.gallery.path, b"image bytes"),
                                         ("/thumb", self.c.gallery.thumbnail, b"thumbnail bytes")):
            with self.subTest(prefix=prefix):
                path = root / "a cat.png"
                path.write_bytes(content)
                resolve.return_value = path
                response = self._dispatch("GET", f"{prefix}/a%20cat.png")
                resolve.assert_called_once_with("a cat.png")
                self.assertEqual(response.status, 200)
                self.assertEqual(response.body, content)
                self.assertEqual(response.content_type, "image/png")
                self.assertEqual(response.headers["Cache-Control"], "private, max-age=86400")

    def test_missing_image_and_thumbnail_return_404(self):
        self.c.gallery.path.return_value = None
        self.c.gallery.thumbnail.return_value = None
        for prefix in ("/img", "/thumb"):
            with self.subTest(prefix=prefix):
                self._assert_json(self._dispatch("GET", f"{prefix}/missing.png"), 404,
                                  {"error": "bulunamadı"})

    def test_delete_image_returns_decoded_name(self):
        self.c.gallery.delete.return_value = True
        response = self._dispatch("DELETE", "/api/image/a%20cat.png")
        self._assert_json(response, 200, {"ok": True, "name": "a cat.png"})
        self.c.gallery.delete.assert_called_once_with("a cat.png")

    def test_delete_missing_image_returns_404(self):
        self.c.gallery.delete.return_value = False
        self._assert_json(self._dispatch("DELETE", "/api/image/missing.png"), 404,
                          {"error": "bulunamadı"})

    def test_accounts_lists_public_accounts_and_active_id(self):
        accounts, status = [{"id": "work", "label": "Work"}], {"logged_in": True}
        self.c.auth.public_accounts.return_value = accounts
        self.c.auth.store.active_id.return_value = "work"
        self.c.auth.status.return_value = status
        response = self._dispatch("GET", "/api/auth/accounts")
        self._assert_json(response, 200, {"accounts": accounts, "active": "work", "auth": status})

    def test_login_opens_browser_for_returned_url(self):
        info = {"url": "https://login.example.test", "state": "login-1"}
        self.c.login.start.return_value = info
        with patch.object(routes.webbrowser, "open", return_value=True) as browser:
            response = self._dispatch("POST", "/api/auth/login")
        self._assert_json(response, 200, {**info, "browser": True})
        browser.assert_called_once_with(info["url"], new=2)

    def test_login_status_looks_up_requested_state(self):
        status = {"status": "pending"}
        self.c.login.status.return_value = status
        self._assert_json(self._dispatch("GET", "/api/auth/login/login-1"), 200, status)
        self.c.login.status.assert_called_once_with("login-1")

    def test_import_account_parses_auth_and_renews_cookies(self):
        auth = json.dumps({"tokens": {"access_token": "fake-access-token"}})
        self.c.auth.store.add.return_value = "work"
        self.c.auth.store.record.return_value = SimpleNamespace(label="Work")
        response = self._dispatch("POST", "/api/auth/accounts/import",
                                  body={"auth": auth, "label": "  Work  "})
        self._assert_json(response, 200, {"ok": True, "id": "work", "label": "Work"})
        self.c.auth.store.add.assert_called_once_with(TokenSet(access_token="fake-access-token"),
                                                      label="Work")
        self.c.auth.renew_cookies.assert_called_once_with("work")

    def test_import_invalid_auth_returns_401_without_storing_account(self):
        response = self._dispatch("POST", "/api/auth/accounts/import", body={"auth": "{}"})
        self._assert_json(response, 401, {"ok": False,
                                         "error": "auth.json içinde `tokens.access_token` yok"})
        self.c.auth.store.add.assert_not_called()

    def test_activate_sets_requested_account(self):
        response = self._dispatch("POST", "/api/auth/accounts/work/activate")
        self._assert_json(response, 200, {"ok": True, "active": "work"})
        self.c.auth.store.set_active.assert_called_once_with("work")

    def test_refresh_forces_token_refresh_and_renews_cookies(self):
        self.c.auth.refresh.return_value = {"refreshed": True}
        response = self._dispatch("POST", "/api/auth/accounts/work/refresh")
        self._assert_json(response, 200, {"ok": True, "refreshed": True})
        self.c.auth.refresh.assert_called_once_with("work", force=True)
        self.c.auth.renew_cookies.assert_called_once_with("work")

    def test_delete_removes_requested_account(self):
        response = self._dispatch("DELETE", "/api/auth/accounts/work")
        self._assert_json(response, 200, {"ok": True, "id": "work"})
        self.c.auth.store.remove.assert_called_once_with("work")

    def test_voice_status_reports_available_voices_and_handoff(self):
        auth = {"logged_in": True}
        self.c.auth.status.return_value = auth
        for client_handoff, handoff in ((True, "client"), (False, "server")):
            with self.subTest(handoff=handoff):
                self.c.voice.client_handoff = client_handoff
                response = self._dispatch("GET", "/api/status")
                self._assert_json(response, 200, {"ok": True, "auth": auth, "voices": list(VOICES),
                                                 "defaultVoice": DEFAULT_VOICE, "handoff": handoff})

    def test_voice_catalog_lists_voices_and_default(self):
        self._assert_json(self._dispatch("GET", "/api/voices"), 200,
                          {"voices": list(VOICES), "default": DEFAULT_VOICE})

    def test_voice_session_uses_defaults_for_missing_options(self):
        result = {"threadId": "voice-1", "answer": "fake SDP answer"}
        self.c.voice.start.return_value = result
        response = self._dispatch("POST", "/api/session", body={"offer": "fake SDP offer"})
        self._assert_json(response, 200, {"ok": True, **result})
        self.c.voice.start.assert_called_once_with("fake SDP offer", voice=DEFAULT_VOICE,
                                                   instructions=DEFAULT_INSTRUCTIONS)

    def test_stop_trims_thread_id(self):
        response = self._dispatch("POST", "/api/stop", body={"threadId": " voice-1 "})
        self._assert_json(response, 200, {"ok": True})
        self.c.voice.stop.assert_called_once_with("voice-1")

    def test_delegate_passes_trimmed_request(self):
        self.c.delegation.run.return_value = "done"
        response = self._dispatch("POST", "/api/delegate", body={"request": " do this "})
        self._assert_json(response, 200, {"ok": True, "text": "done"})
        self.c.delegation.run.assert_called_once_with("do this")

    def test_delegate_rejects_blank_request(self):
        response = self._dispatch("POST", "/api/delegate", body={"request": " "})
        self._assert_json(response, 400, {"ok": False, "error": "istek boş"})
        self.c.delegation.run.assert_not_called()
