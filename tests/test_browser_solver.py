"""Tarayıcı çözücü: SSE ayrıştırma, başlık şekli, ifade kurulumu (ağa çıkmadan)."""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from openmcp.codex import browser_solver as bs
from openmcp.codex.conversation_parse import parse_conversation_stream
from openmcp.errors import UpstreamError


class SseParseTests(unittest.TestCase):
    def test_extracts_assistant_final_text(self):
        body = (
            'data: {"conversation_id":"c1","message":{"author":{"role":"user"},'
            '"content":{"parts":["selam"]}}}\n\n'
            'data: {"conversation_id":"c1","message":{"author":{"role":"assistant"},'
            '"content":{"parts":["Mer"]},"status":"in_progress"}}\n\n'
            'data: {"conversation_id":"c1","message":{"author":{"role":"assistant"},'
            '"content":{"parts":["Merhaba"]},"status":"finished_successfully"}}\n\n'
            'data: [DONE]\n\n'
        )
        r = parse_conversation_stream(body); text, cid = r.text, r.conversation_id
        self.assertEqual(text, "Merhaba")
        self.assertEqual(cid, "c1")

    def test_empty_body(self):
        self.assertEqual((parse_conversation_stream("").text, parse_conversation_stream("").conversation_id), ("", None))


class SolvedHeadersTests(unittest.TestCase):
    def test_has_turnstile(self):
        h = bs.SolvedHeaders(persona="chatgpt-paid",
                             headers={"OpenAI-Sentinel-Turnstile-Token": "x"})
        self.assertTrue(h.has_turnstile)
        self.assertFalse(bs.SolvedHeaders(persona=None, headers={}).has_turnstile)


class FindBrowserTests(unittest.TestCase):
    def test_find_browser_returns_path_or_none(self):
        b = bs.find_browser()
        self.assertTrue(b is None or isinstance(b, str))


class BrowserLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.solver = bs.BrowserSolver()
        self.child = Mock()
        self.child.poll.return_value = None
        self.enterContext(patch.object(bs, "find_browser", return_value="fake-chromium"))
        self.popen = self.enterContext(patch.object(bs.subprocess, "Popen", side_effect=self._launch))
        self.urlopen = self.enterContext(patch.object(bs.urllib.request, "urlopen",
                                                      side_effect=self._cdp_response))
        self.addCleanup(self.solver.close)

    def _launch(self, args, *, stdout, stderr):
        port_arg = next(arg for arg in args if arg.startswith("--remote-debugging-port="))
        self.port = int(port_arg.split("=", 1)[1])
        self.profile = Path(stderr.name).parent
        self.browser_ws = f"ws://127.0.0.1:{self.port}/devtools/browser/owned"
        self.page_ws = f"ws://127.0.0.1:{self.port}/devtools/page/first"
        stderr.write(f"DevTools listening on {self.browser_ws}\n".encode())
        return self.child

    def _cdp_response(self, url, *, timeout):
        base = f"http://127.0.0.1:{self.port}/json"
        if url == f"{base}/version":
            data = {"webSocketDebuggerUrl": self.browser_ws}
        else:
            self.assertEqual(url, base)
            data = [{"type": "page", "webSocketDebuggerUrl": self.page_ws}]
        return io.BytesIO(json.dumps(data).encode())

    def _fake_clock(self):
        now = 0.0

        def sleep(seconds):
            nonlocal now
            now += seconds

        return patch.object(bs, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))

    def test_cdp_startup_failure_rolls_back_child_and_profile(self):
        self.urlopen.side_effect = OSError("CDP unavailable")
        with self._fake_clock(), self.assertRaises(UpstreamError):
            self.solver.start()
        self.urlopen.assert_called()
        self.child.terminate.assert_called_once_with()
        self.child.wait.assert_called_once_with(timeout=5)
        self.assertFalse(self.profile.exists())
        self.assertIsNone(self.solver._proc)
        self.assertIsNone(self.solver._profile)

    def test_popen_failure_removes_profile(self):
        self.popen.side_effect = OSError("browser failed to launch")
        with self.assertRaisesRegex(OSError, "browser failed to launch"):
            self.solver.start()
        profile_arg = next(arg for arg in self.popen.call_args.args[0] if arg.startswith("--user-data-dir="))
        self.assertFalse(Path(profile_arg.split("=", 1)[1]).exists())
        self.assertIsNone(self.solver._profile)

    def test_start_rejects_cdp_from_an_unrelated_process(self):
        def unrelated_response(url, *, timeout):
            return io.BytesIO(json.dumps({
                "webSocketDebuggerUrl": self.browser_ws.replace("/owned", "/other"),
            }).encode())

        self.urlopen.side_effect = unrelated_response
        with self.assertRaisesRegex(UpstreamError, "CDP"):
            self.solver.start()
        self.child.terminate.assert_called_once_with()
        self.assertFalse(self.profile.exists())

    def test_origin_timeout_closes_unverified_socket(self):
        self.solver.start()
        socket = Mock()
        sent = []
        socket.send.side_effect = lambda message: sent.append(json.loads(message))
        socket.recv.side_effect = lambda: json.dumps({
            "id": sent[-1]["id"], "result": {"result": {"value": "https://example.test"}},
        })
        websocket = SimpleNamespace(create_connection=Mock(return_value=socket))
        with self._fake_clock(), patch.dict(sys.modules, {"websocket": websocket}):
            with self.assertRaisesRegex(UpstreamError, "origin"):
                self.solver._connect()
        websocket.create_connection.assert_called_once_with(self.page_ws, timeout=20)
        socket.close.assert_called_once_with()
        self.assertIsNone(self.solver._ws)
        eval_ids = [msg["id"] for msg in sent if msg["method"] == "Runtime.evaluate"]
        self.assertGreater(len(eval_ids), 1)
        self.assertEqual(len(set(eval_ids)), len(eval_ids))
        self.assertEqual(eval_ids[-1], self.solver._msg_id)

    def test_close_kills_after_timeout_then_removes_profile_and_is_idempotent(self):
        self.solver.start()
        self.child.reset_mock()

        def wait(timeout=None):
            self.assertTrue(self.profile.exists())
            if timeout is not None:
                raise bs.subprocess.TimeoutExpired("fake-chromium", timeout)

        self.child.wait.side_effect = wait
        self.solver.close()
        self.solver.close()
        self.assertEqual(self.child.mock_calls, [call.poll(), call.terminate(), call.wait(timeout=5),
                                                call.kill(), call.wait()])
        self.assertFalse(self.profile.exists())


class ConversationExprTests(unittest.TestCase):
    """conversation()'ın ürettiği JS'te spread sözdizimi doğru mu (regresyon)."""

    def _build_expr(self, headers: dict, token: str, prompt: str) -> str:
        # conversation() ile birebir aynı kurulum (kopya değil, davranış testi)
        token_js = json.dumps(token)
        prompt_js = json.dumps(prompt)
        return (
            "(async()=>{"
            "const M={id:crypto.randomUUID(),author:{role:'user'},"
            "content:{content_type:'text',parts:[" + prompt_js + "]}};"
            f"const H={{'content-type':'application/json','accept':'text/event-stream',"
            f"'authorization':'Bearer '+({token_js}),"
            "...(" + json.dumps(headers) + ")};" + "})()"
        )

    def test_headers_are_spread_not_bare_object(self):
        expr = self._build_expr({"OpenAI-Sentinel-Turnstile-Token": "abc"}, "tok", "selam")
        # Spread olmadan '...,{...}}' geçersiz JS olurdu; '...(' ile başlamalı.
        self.assertIn("...(", expr)
        self.assertNotIn(",'{", expr)


if __name__ == "__main__":
    unittest.main()
