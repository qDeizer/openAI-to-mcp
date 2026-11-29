"""Cihaz kimliği (reproducible) ve webview sentinel akışı testleri."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from openmcp.auth import Credentials
from openmcp.auth.device import DeviceIdentity, DeviceStore
from openmcp.codex.webview import (CHAT_REQUIREMENTS_URL, CONVERSATION_URL, HEARTBEAT_URL,
                                   Observe, WebviewClient)


class ReproducibleIdentityTests(unittest.TestCase):
    def test_same_seed_same_identity(self):
        a = DeviceIdentity.from_seed("seed-1")
        b = DeviceIdentity.from_seed("seed-1")
        self.assertEqual(a.installation_id, b.installation_id)
        self.assertEqual(a.oai_did, b.oai_did)

    def test_different_seed_differs(self):
        self.assertNotEqual(DeviceIdentity.from_seed("a").oai_did,
                            DeviceIdentity.from_seed("b").oai_did)

    def test_uuid_shape(self):
        import re
        ident = DeviceIdentity.from_seed("x")
        pat = r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
        self.assertRegex(ident.installation_id, pat)
        self.assertRegex(ident.oai_did, pat)

    def test_device_store_persists_seed(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "identity.json"
            store = DeviceStore(path)
            first = store.load()
            second = store.load()
            self.assertEqual(first.oai_did, second.oai_did)
            self.assertEqual(first.installation_id, second.installation_id)

    def test_device_store_env_seed(self):
        with tempfile.TemporaryDirectory() as d:
            store = DeviceStore(Path(d) / "identity.json", seed="fixed")
            self.assertEqual(store.load().oai_did, DeviceIdentity.from_seed("fixed").oai_did)

    def test_cookies_include_oai_did(self):
        ident = DeviceIdentity.from_seed("y").with_cookies({"_cf_bm": "z"})
        self.assertEqual(ident.cookies["oai-did"], ident.oai_did)
        self.assertIn("oai-did=", ident.cookie_header())


class CredentialsDeviceTests(unittest.TestCase):
    def test_credentials_carry_oai_did(self):
        c = Credentials(access_token="t", oai_did="did-1")
        headers = dict(c.auth_headers())
        self.assertEqual(headers["oai-did"], "did-1")
        self.assertIn("oai-did=did-1", c.cookie_header())

    def test_credentials_without_did_omit(self):
        c = Credentials(access_token="t")
        self.assertNotIn("oai-did", dict(c.auth_headers()))


class _FakeResponse:
    def __init__(self, status=200, body=b"", payload=None):
        self.status = status
        self.ok = 200 <= status < 300
        self.body = body
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload

    def text(self, limit=None):
        return self.body.decode("utf-8", "replace")[:limit] if limit else self.body.decode()


class WebviewFlowTests(unittest.TestCase):
    def setUp(self):
        self.device = DeviceIdentity.from_seed("wv", oai_did="729d975f-1bbb-4355-80db-98d3a6ebccd9")
        self.creds = Credentials(access_token="tok", account_id="acc", is_chatgpt=True)
        self.client = WebviewClient(self.device)

    def test_headers_match_captured_set(self):
        names = {k for k, _ in self.client._headers(self.creds)}
        for need in ("authorization", "chatgpt-account-id", "oai-did", "oai-language",
                     "originator", "x-openai-web-frontend", "x-openai-codex-window-type",
                     "baggage", "sentry-trace", "user-agent", "cookie", "accept-encoding"):
            self.assertIn(need, names)

    def test_webview_frontend_header(self):
        h = dict(self.client._headers(self.creds))
        self.assertEqual(h["x-openai-web-frontend"], "codex_webview")
        self.assertEqual(h["x-openai-codex-window-type"], "electron")
        self.assertEqual(h["originator"], "Codex Desktop")

    def test_endpoints(self):
        self.assertTrue(HEARTBEAT_URL.endswith("/sentinel/heartbeat"))
        self.assertTrue(CHAT_REQUIREMENTS_URL.endswith("/sentinel/chat-requirements"))
        self.assertTrue(CONVERSATION_URL.endswith("/backend-api/conversation"))

    def test_conversation_adds_sentinel_headers(self):
        captured = {}

        def fake_request(method, url, headers, body=None, timeout=60):
            captured["headers"] = dict(headers)
            captured["body"] = body
            class R:
                status = 200
                body = b""
                ok = True
            return R()

        import openmcp.codex.webview as wv
        original = wv.http.request
        wv.http.request = fake_request
        try:
            observe = Observe(proof_token="p", requirements_token="r", turnstile_required=True)
            self.client.conversation(self.creds, {"action": "next"}, observe=observe)
        finally:
            wv.http.request = original
        h = captured["headers"]
        self.assertEqual(h["openai-sentinel-chat-requirements-token"], "p")
        # Yalnız TEK sentinel token başlığı: turnstile-required başlığı 403'e yol açıyor.
        self.assertNotIn("openai-sentinel-turnstile-required", h)
        self.assertNotIn("openai-sentinel-requirements-token", h)
        self.assertEqual(h["oai-did"], self.device.oai_did)

    def test_heartbeat_raises_on_non_ok(self):
        import openmcp.codex.webview as wv
        original = wv.http.request
        wv.http.request = lambda *a, **k: type("R", (), {"status": 403, "body": b"x", "ok": False,
                                                        "text": lambda self, n: "x"})()
        try:
            from openmcp.errors import UpstreamError
            with self.assertRaises(UpstreamError):
                self.client.heartbeat(self.creds)
        finally:
            wv.http.request = original

    def test_ask_flow_prepare_and_parse(self):
        """prepare → conversation; SSE'den nihai metin ve conversation_id çıkar."""
        import json as _json
        import openmcp.codex.webview as wv

        def line(obj):
            return ("data: " + _json.dumps(obj) + "\n").encode()
        sse = (line({"message": {"author": {"role": "assistant"},
                                 "content": {"parts": ["taslak"]}, "status": "in_progress"},
                     "conversation_id": "c1"})
               + line({"message": {"author": {"role": "assistant"},
                                   "content": {"parts": ["son yanit"]},
                                   "status": "finished_successfully"}, "conversation_id": "c1"})
               + b"data: [DONE]\n")
        calls = []

        def fake(method, url, headers, body=None, timeout=60):
            calls.append(url)
            if url.endswith("/sentinel/heartbeat"):
                return _FakeResponse(200, b"{}", {"status": "OK"})
            if url.endswith("/sentinel/chat-requirements/prepare"):
                return _FakeResponse(200, b"t", {"prepare_token": "prep", "proofofwork": {"required": True, "seed": "0.1", "difficulty": "07a120"}, "turnstile": {"required": True}})
            if url.endswith("/sentinel/chat-requirements"):
                return _FakeResponse(200, b"t", {"token": "P", "turnstile": {"required": False}})
            return _FakeResponse(200, sse)

        original = wv.http.request
        wv.http.request = fake
        try:
            res = self.client.ask(self.creds, {"action": "next"})
        finally:
            wv.http.request = original
        self.assertEqual(res["text"], "son yanit")
        self.assertEqual(res["conversation_id"], "c1")
        self.assertTrue(any("sentinel/heartbeat" in u for u in calls))
        self.assertTrue(any("chat-requirements/prepare" in u for u in calls))
        self.assertTrue(any(u.endswith("/backend-api/conversation") for u in calls))

    def test_ask_succeeds_after_prepare_when_no_turnstile(self):
        """Turnstile yoksa prepare/finalize token'ı ile tek conversation çağrısı 200 döner."""
        import openmcp.codex.webview as wv
        attempts = {"conversation": 0}

        def fake(method, url, headers, body=None, timeout=60):
            if url.endswith("/sentinel/heartbeat"):
                return _FakeResponse(200, b"{}", {"status": "OK"})
            if url.endswith("/sentinel/chat-requirements/prepare") or url.endswith("/sentinel/chat-requirements/finalize"):
                return _FakeResponse(200, b"t", {"token": "P", "turnstile": {"required": False}})
            if url.endswith("/sentinel/chat-requirements"):
                return _FakeResponse(200, b"t", {"token": "P", "turnstile": {"required": False}})
            attempts["conversation"] += 1
            return _FakeResponse(200, b'data: {"message":{"author":{"role":"assistant"},'
                                       b'"content":{"parts":["ok"]},"status":"finished_successfully"}}\n')

        original = wv.http.request
        wv.http.request = fake
        try:
            res = self.client.ask(self.creds, {"action": "next"})
        finally:
            wv.http.request = original
        self.assertEqual(attempts["conversation"], 1)   # körlemesine 403 tekrarı YOK
        self.assertEqual(res["text"], "ok")
        self.assertTrue(res["has_finalize_token"])

    def test_turnstile_blocks_classic_path(self):
        """Turnstile zorunlu → 403, retry yok, blocked='turnstile' (gerçek davranış: 403)."""
        import openmcp.codex.webview as wv
        attempts = {"conversation": 0}

        def fake(method, url, headers, body=None, timeout=60):
            if url.endswith("/sentinel/heartbeat"):
                return _FakeResponse(200, b"{}", {"status": "OK"})
            if url.endswith("/sentinel/chat-requirements/prepare"):
                return _FakeResponse(200, b"t", {"prepare_token": "prep",
                                                 "turnstile": {"required": True},
                                                 "proofofwork": {"required": True,
                                                                 "seed": "0.1", "difficulty": "07a120"}})
            if url.endswith("/sentinel/chat-requirements/finalize"):
                return _FakeResponse(200, b"t", {"token": "P"})
            if url.endswith("/sentinel/chat-requirements"):
                return _FakeResponse(200, b"t", {"token": "P", "turnstile": {"required": True}})
            attempts["conversation"] += 1
            return _FakeResponse(403, b"unusual")

        original = wv.http.request
        wv.http.request = fake
        try:
            res = self.client.ask(self.creds, {"action": "next"})
        finally:
            wv.http.request = original
        self.assertEqual(attempts["conversation"], 1)   # turnstile varken 403 tekrar DENENMEZ
        self.assertEqual(res["status"], 403)
        self.assertEqual(res["blocked"], "turnstile")
        self.assertFalse(res["ok"])

    def test_proof_of_work_solution_shape(self):
        """Gerçek PoW: gAAAAAB + base64 + ~S; hash öneki difficulty'den küçük."""
        from openmcp.codex.webview import _b64_json, _fnv1a
        powv = self.client.solve_proof_of_work({"seed": "0.21924811777753617", "difficulty": "07a120"})
        self.assertIsNotNone(powv)
        self.assertTrue(powv.startswith("gAAAAAB"))
        self.assertTrue(powv.endswith("~S"))
        body = powv[len("gAAAAAB"):-2]
        self.assertTrue(_fnv1a(f"0.21924811777753617{body}")[:6] <= "07a120")


if __name__ == "__main__":
    unittest.main()
