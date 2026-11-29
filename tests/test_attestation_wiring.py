"""`x-oai-attestation` başlığının iki taşımada da her sohbet isteğine eklendiğini doğrular."""
from __future__ import annotations

import sys
import unittest

from openmcp.auth import Credentials
from openmcp.codex.attestation import AttestationStrategy


class AttestationWiringTests(unittest.TestCase):
    def setUp(self):
        self.strategy = AttestationStrategy(app_session_id="11111111-1111-1111-1111-111111111111")

    def test_sse_transport_adds_header(self):
        from openmcp.codex.responses import SseTransport, _attestation_header
        transport = SseTransport(attestation=self.strategy)
        creds = Credentials(access_token="tok", account_id="acc", is_chatgpt=True)
        header = _attestation_header(transport, creds)
        self.assertIsNotNone(header)
        self.assertEqual(header[0], "x-oai-attestation")
        self.assertIn('"v":1', header[1])
        self.assertIn('"s":0', header[1])

    def test_websocket_headers_include_attestation(self):
        class _Env:
            def installation_id(self):
                return "inst-1"
        from openmcp.codex.responses import WebSocketTransport
        transport = WebSocketTransport(_Env(), attestation=self.strategy)
        creds = Credentials(access_token="tok", account_id="acc", is_chatgpt=True)
        headers = transport._headers("gpt-6.2-sol", "medium", creds, "sess-1", prewarm=True)
        names = [name for name, _ in headers]
        self.assertIn("x-oai-attestation", names)
        value = dict(headers)["x-oai-attestation"]
        self.assertIn('"v":1', value)
        self.assertTrue(value.startswith('{"v":1,"s":0,"t":"v1.'))

    def test_no_header_without_strategy(self):
        from openmcp.codex.responses import _attestation_header
        creds = Credentials(access_token="tok", is_chatgpt=True)
        self.assertIsNone(_attestation_header(object(), creds))   # strategy yok

    def test_no_header_for_api_key_auth(self):
        from openmcp.codex.responses import SseTransport, _attestation_header
        transport = SseTransport(attestation=self.strategy)
        creds = Credentials(access_token="sk-x", is_chatgpt=False)
        self.assertIsNone(_attestation_header(transport, creds))

    def test_strategy_value_is_valid_envelope(self):
        header = self.strategy.header(chatgpt_auth=True)
        self.assertRegex(header, r'^\{"v":1,"s":0,"t":"v1\.[A-Za-z0-9_-]+"\}$')

    def test_realtime_sideband_carries_attestation(self):
        """Realtime WebSocket el sıkışması da `x-oai-attestation` taşır (kayıt 10/10)."""
        import types
        captured = {}
        class _FakeWS:
            def __enter__(self): return self
            def __exit__(self, *a): return False
        import openmcp.audio.realtime as rt
        saved = {k: sys.modules.get(k) for k in
                 ("websockets", "websockets.sync", "websockets.sync.client")}
        mod = types.ModuleType("websockets.sync.client")
        mod.connect = lambda url, additional_headers=None, **k: (
            captured.setdefault("headers", additional_headers), _FakeWS())[1]
        sys.modules["websockets"] = types.ModuleType("websockets")
        sys.modules["websockets.sync"] = types.ModuleType("websockets.sync")
        sys.modules["websockets.sync.client"] = mod
        rt._Session.receive = lambda self, t: {"type": "session.created"}
        class _Auth:
            def __init__(self, creds): self._creds = creds
            def credentials(self, *a, **k): return self._creds
        try:
            from openmcp.realtime.upstream import RealtimeUpstream
            chatgpt = _Auth(Credentials(access_token="t", account_id="a", is_chatgpt=True))
            rt._Session(RealtimeUpstream(chatgpt, "sid"), None)
            self.assertIn("x-oai-attestation", dict(captured["headers"]))
            captured.clear()
            api_key = _Auth(Credentials(access_token="sk", is_chatgpt=False))
            rt._Session(RealtimeUpstream(api_key, "sid"), None)
            self.assertNotIn("x-oai-attestation", dict(captured["headers"]))
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v


if __name__ == "__main__":
    unittest.main()
