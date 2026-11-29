from __future__ import annotations

import json
import unittest
from unittest.mock import Mock, patch

from openmcp.auth import Credentials
from openmcp.codex.environment import CodexEnvironment
from openmcp.codex.events import TERMINAL_EVENTS
from openmcp.codex.responses import ResponsesClient, SseTransport
from openmcp.errors import UpstreamError


class ResponsesTerminationTests(unittest.TestCase):
    def setUp(self):
        self.creds = Credentials(access_token="test")
        auth = Mock()
        auth.credentials.return_value = self.creds
        env = Mock(spec=CodexEnvironment)
        env.app_session_id.return_value = "app-session"
        session_ids = Mock()
        session_ids.get.return_value = "session"
        self.client = ResponsesClient(auth, env, session_ids)
        self.request = {"model": "m"}

    def test_empty_sse_raises(self):
        transport = SseTransport()
        for lines in ([], ["data: [DONE]"]):
            with self.subTest(lines=lines):
                with patch("openmcp.codex.responses.http.stream_lines", return_value=iter(lines)):
                    with self.assertRaisesRegex(UpstreamError, "stream ended without terminal event"):
                        next(transport.events(self.request, self.creds, "session", 1))

    def test_cut_sse_yields_delta_before_raising(self):
        event = {"type": "response.output_text.delta", "delta": "partial"}
        for ending in ([], ["data: [DONE]"]):
            with self.subTest(ending=ending):
                lines = iter([f"data: {json.dumps(event)}", *ending])
                with patch("openmcp.codex.responses.http.stream_lines", return_value=lines):
                    events = self.client.stream_raw(self.request, transport="sse")
                    self.assertEqual(next(events), event)
                    with self.assertRaisesRegex(UpstreamError, "stream ended without terminal event"):
                        next(events)

    def test_client_rejects_transport_that_ends_without_terminal_event(self):
        transport = Mock()
        transport.events.return_value = iter(())
        with patch.dict(self.client._transports, {"sse": transport}):
            with self.assertRaisesRegex(UpstreamError, "stream ended without terminal event"):
                self.client.complete(self.request, transport="sse")

    def test_terminal_event_allows_sse_to_end(self):
        for kind in TERMINAL_EVENTS:
            for ending in ([], ["data: [DONE]"]):
                with self.subTest(kind=kind, ending=ending):
                    event = {"type": kind}
                    lines = iter([f"data: {json.dumps(event)}", *ending])
                    with patch("openmcp.codex.responses.http.stream_lines", return_value=lines):
                        self.assertEqual(list(self.client.stream_raw(self.request, transport="sse")),
                                         [event])
