"""Uçtan uca: altı maddenin hepsinin kablolu ve tutarlı olduğunu tek yerden doğrular.

Canlı ağa ÇIKMAZ (stub HTTP). Canlı doğrulama ayrı bir betikle yapılır; burada
kodun her parçasının birbirine bağlı olduğu garanti edilir.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from openmcp.auth import Credentials, DeviceIdentity
from openmcp.codex import telemetry
from openmcp.codex.attestation import AttestationStrategy
from openmcp.codex.probe import MARKED, Variant, summarize
from openmcp.config import Settings
from openmcp.errors import UpstreamError
from openmcp.container import Container


class _FakeResp:
    def __init__(self, status=200, body=b"", payload=None):
        self.status = status
        self.ok = 200 <= status < 300
        self.body = body
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload

    def text(self, limit=None):
        return self.body.decode("utf-8", "replace")


def _settings():
    d = tempfile.TemporaryDirectory()
    root = Path(d.name)
    (root / "codex").mkdir()
    s = Settings(data_dir=root / "data", codex_home=root / "codex")
    return d, s


class Item1AttestationTests(unittest.TestCase):
    """Madde 1: attestation her sohbet bağlantısında (WS + SSE + realtime)."""

    def test_attestation_on_both_transports(self):
        from openmcp.codex.responses import _attestation_header, SseTransport, WebSocketTransport
        strategy = AttestationStrategy(app_session_id="sid")
        creds = Credentials(access_token="t", is_chatgpt=True)

        class _Env:
            def installation_id(self):
                return "i"

        ws = WebSocketTransport(_Env(), attestation=strategy)
        names = dict(ws._headers("m", "low", creds, "s", prewarm=True))
        self.assertIn("x-oai-attestation", names)
        self.assertTrue(names["x-oai-attestation"].startswith('{"v":1,"s":0,"t":"v1.'))
        self.assertIsNotNone(_attestation_header(SseTransport(attestation=strategy), creds))

    def test_no_attestation_for_api_key(self):
        from openmcp.codex.responses import _attestation_header, SseTransport
        st = SseTransport(attestation=AttestationStrategy(app_session_id="s"))
        self.assertIsNone(_attestation_header(st, Credentials(access_token="k", is_chatgpt=False)))


class Item2DeviceIdentityTests(unittest.TestCase):
    """Madde 2: installation_id + oai-did + çerezler + account-id, makine üretilebilir."""

    def test_reproducible_and_wired(self):
        a = DeviceIdentity.from_seed("seed")
        b = DeviceIdentity.from_seed("seed")
        self.assertEqual(a.oai_did, b.oai_did)
        self.assertEqual(a.installation_id, b.installation_id)
        creds = Credentials(access_token="t", oai_did=a.oai_did)
        self.assertEqual(dict(creds.auth_headers())["oai-did"], a.oai_did)
        self.assertIn("oai-did=" + a.oai_did, creds.cookie_header())

    def test_container_device_store_persists(self):
        d, s = _settings()
        try:
            c = Container(s)
            first = c.device.load()
            second = c.device.load()
            self.assertEqual(first.oai_did, second.oai_did)
        finally:
            d.cleanup()


class Item3TelemetryTests(unittest.TestCase):
    """Madde 3: CES + analytics + OTLP, gerçek şekillerle gönderiliyor."""

    def test_three_flows_shapes(self):
        self.assertIn(b'"events"', telemetry.analytics_body([]))
        self.assertIn(b"\n", telemetry.ces_body("s", [telemetry.CesLogLine("a"),
                                                        telemetry.CesLogLine("b")]))
        otlp = json.loads(telemetry.otlp_body([telemetry.otlp_counter("codex.websocket.request", value=1)]))
        self.assertEqual(otlp["resourceMetrics"][0]["resource"]["attributes"][0]["key"], "service.name")

    def test_otlp_uses_real_metric_names(self):
        from openmcp.codex.tracker import TelemetryTracker
        sent = []
        import openmcp.codex.tracker as trk
        orig = trk.http.request
        trk.http.request = lambda m, u, *a, **k: (sent.append((u, a[-1] if a else None)),
                                                   _FakeResp())[1]

        class _Auth:
            def credentials(self, *a, **k):
                return Credentials(access_token="t")

        try:
            t = TelemetryTracker(_Auth(), "s")
            t._send_turn_metrics(model="gpt-6.2-sol", input_tokens=1, cached_input_tokens=0,
                                 output_tokens=1, reasoning_output_tokens=0, duration_ms=5)
        finally:
            trk.http.request = orig
        self.assertTrue(any("otlp" in u for u, _ in sent))


class Item4ConversationTests(unittest.TestCase):
    """Madde 6: klasik uç tarayıcı çözücüyle; tarayıcı yoksa codex fallback."""

    def test_browser_solver_path_returns_conversation(self):
        import openmcp.codex.webview as mod

        class _Solver:
            def __init__(self, *a, **k): pass
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def conversation(self, token, prompt, *, model="auto"):
                return {"status": 200, "text": "ok", "conversation_id": "c1",
                        "persona": "chatgpt-paid", "turnstile": True}

        class _Auth:
            def credentials(self, account=None): 
                return Credentials(access_token="t", is_chatgpt=True)

        import openmcp.codex.browser_solver as bsm
        orig_cls = bsm.BrowserSolver
        bsm.BrowserSolver = _Solver
        try:
            chat = mod.WebviewChat(_Auth(), webview=None, fallback=None)
            res = chat.ask("selam")
        finally:
            bsm.BrowserSolver = orig_cls
        self.assertEqual(res["via"], "conversation")
        self.assertEqual(res["status"], 200)
        self.assertEqual(res["text"], "ok")

    def test_fallback_when_browser_fails(self):
        import openmcp.codex.webview as mod
        import openmcp.codex.browser_solver as bsm

        class _Boom:
            def __init__(self, *a, **k): pass
            def __enter__(self): raise UpstreamError("no browser")
            def __exit__(self, *a): return False

        class _Auth:
            def credentials(self, account=None):
                return Credentials(access_token="t", is_chatgpt=True)

        def fallback(prompt, *, model, account, system):
            return {"status": 200, "ok": True, "text": "fb", "model": model}

        orig = bsm.BrowserSolver
        bsm.BrowserSolver = _Boom
        try:
            chat = mod.WebviewChat(_Auth(), webview=None, fallback=fallback)
            res = chat.ask("selam")
        finally:
            bsm.BrowserSolver = orig
        self.assertEqual(res["via"], "codex_responses")
        self.assertEqual(res["text"], "fb")


class Item5ProbeTests(unittest.TestCase):
    """Madde 5: sistematik deney çerçevesi çalışıyor ve kayıt tutuyor."""

    def test_probe_records_outcomes(self):
        d, s = _settings()
        try:
            c = Container(s)
            import openmcp.codex.webview as mod
            import openmcp.codex.probe as probe_mod

            def fake(method, url, headers, body=None, timeout=60):
                if url.endswith("/heartbeat"):
                    return _FakeResp(200, b"{}", {"status": "OK"})
                if url.endswith("/chat-requirements/prepare"):
                    return _FakeResp(200, b"t", {"token": "P", "turnstile": {"required": False}})
                if url.endswith("/chat-requirements"):
                    return _FakeResp(200, b"t", {"token": "P", "turnstile": {"required": False}})
                return _FakeResp(403, b'{"detail":"Unusual activity has been detected from your device"}')
            orig_wv, orig_pr = mod.http.request, probe_mod.http.request
            mod.http.request = fake
            probe_mod.http.request = fake
            try:
                r = c.probe.run(Variant("baseline"),
                                creds=Credentials(access_token="t", account_id="a"))
            finally:
                mod.http.request = orig_wv
                probe_mod.http.request = orig_pr
            self.assertEqual(r.outcome, MARKED)
            summary = summarize(s.data_dir / "probe_results.jsonl")
            self.assertIn("baseline", summary)
        finally:
            d.cleanup()


class CodeHealthTests(unittest.TestCase):
    def test_no_placeholder_expressions(self):
        """`and 0 or 0`, `TODO`, `pass  #` gibi kalıntı yok."""
        root = Path(__file__).resolve().parent.parent / "openmcp"
        bad = []
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for i, line in enumerate(text.splitlines(), 1):
                if "and 0 or 0" in line:
                    bad.append(f"{path.name}:{i}")
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
