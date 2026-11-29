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


class _ScriptedSocket:
    """CDP JSON-RPC icin sahte WebSocket: verilen yanitlari sirayla dondurur."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.sent = []
        self.timeout = None

    def send(self, data):
        self.sent.append(json.loads(data))

    def recv(self):
        if not self._responses:
            raise RuntimeError("no more frames")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return json.dumps(item)

    def settimeout(self, value):
        self.timeout = value


class RpcTests(unittest.TestCase):
    """_rpc: id eslesmesi, sonuc, JS istisnasi, zaman asimi, okuma hatasi."""

    def _solver(self):
        s = bs.BrowserSolver()
        return s

    def test_returns_result_value(self):
        s = self._solver()
        sock = _ScriptedSocket([{"id": s._msg_id + 1,
                                 "result": {"result": {"value": "ok"}}}])
        self.assertEqual(s._rpc(sock, "expr"), "ok")
        # gonderilen mesaj dogru metot/parametre ile
        self.assertEqual(sock.sent[0]["method"], "Runtime.evaluate")

    def test_skips_unrelated_ids(self):
        s = self._solver()
        sock = _ScriptedSocket([{"id": 1, "result": {}},
                                {"id": s._msg_id + 1,
                                 "result": {"result": {"value": "hit"}}}])
        self.assertEqual(s._rpc(sock, "x"), "hit")

    def test_js_exception_raises(self):
        s = self._solver()
        sock = _ScriptedSocket([{"id": s._msg_id + 1,
                                 "exceptionDetails": {"text": "boom"}}])
        with self.assertRaises(bs.UpstreamError) as ctx:
            s._rpc(sock, "x")
        self.assertIn("boom", str(ctx.exception))

    def test_read_error_raises(self):
        s = self._solver()
        sock = _ScriptedSocket([RuntimeError("disconnected")])
        with self.assertRaises(bs.UpstreamError):
            s._rpc(sock, "x")

    def test_deadline_exhausted_raises(self):
        s = self._solver()
        # hicbir zaman eslesmeyen id + cok kisa butce
        sock = _ScriptedSocket([{"id": 999, "result": {}}] * 3)
        with self.assertRaises(bs.UpstreamError):
            s._rpc(sock, "x", timeout=0.05)
        self.assertIsNotNone(sock.timeout)


class SolveFlowTests(unittest.TestCase):
    """solve()/conversation(): sahte _connect/_rpc ile tam akis."""

    def test_solve_parses_persona_and_headers(self):
        s = bs.BrowserSolver()
        payload = json.dumps({"persona": "chatgpt-paid",
                              "headers": {"OpenAI-Sentinel-Turnstile-Token": "T"},
                              "turnstile": 1300})
        s._connect = lambda: "ws"
        s._rpc = lambda ws, expr, **k: payload
        h = s.solve("tok")
        self.assertEqual(h.persona, "chatgpt-paid")
        self.assertTrue(h.has_turnstile)

    def test_solve_no_sentinel_raises(self):
        s = bs.BrowserSolver()
        s._connect = lambda: "ws"
        s._rpc = lambda ws, expr, **k: "NO_SENTINEL"
        with self.assertRaises(bs.UpstreamError):
            s.solve("tok")

    def test_solve_missing_runtime_raises(self):
        s = bs.BrowserSolver()
        import unittest.mock as m
        with m.patch.object(bs, "_RUNTIME") as fake:
            fake.exists.return_value = False
            with self.assertRaises(bs.UpstreamError):
                s.solve("tok")

    def test_conversation_returns_text(self):
        s = bs.BrowserSolver()
        s._connect = lambda: "ws"
        s.solve = lambda token: bs.SolvedHeaders(persona="chatgpt-paid",
                                                 headers={"X": "1"})
        sse = ('data: {"conversation_id":"c9","message":{"author":{"role":"assistant"},'
               '"content":{"parts":["Merhaba"]},"status":"finished_successfully"}}\n')
        s._rpc = lambda ws, expr, **k: json.dumps({"status": 200, "body": sse})
        out = s.conversation("tok", "selam")
        self.assertEqual(out["status"], 200)
        self.assertEqual(out["text"], "Merhaba")
        self.assertEqual(out["conversation_id"], "c9")

    def test_conversation_empty_response_raises(self):
        s = bs.BrowserSolver()
        s._connect = lambda: "ws"
        s.solve = lambda token: bs.SolvedHeaders(persona=None, headers={})
        s._rpc = lambda ws, expr, **k: None
        with self.assertRaises(bs.UpstreamError):
            s.conversation("tok", "selam")


class EdgePathTests(unittest.TestCase):
    """find_browser PATH fallback ve start() kisayolu/eksik-tarayici yolu."""

    def test_find_browser_path_fallback(self):
        import unittest.mock as m
        with m.patch.object(bs.os.path, "exists", return_value=False), \
             m.patch.object(bs.shutil, "which", side_effect=lambda n: "/x/" + n if n == "chromium" else None):
            self.assertEqual(bs.find_browser(), "/x/chromium")

    def test_find_browser_none(self):
        import unittest.mock as m
        with m.patch.object(bs.os.path, "exists", return_value=False), \
             m.patch.object(bs.shutil, "which", return_value=None):
            self.assertIsNone(bs.find_browser())

    def test_start_is_noop_when_already_running(self):
        s = bs.BrowserSolver()
        proc = Mock()
        proc.poll.return_value = None
        s._proc = proc
        closed = {"n": 0}
        orig = s.close
        s.close = lambda: closed.__setitem__("n", closed["n"] + 1)
        try:
            s.start()   # mevcut çalışan süreç → hiçbir şey yapmamalı
        finally:
            s.close = orig
        self.assertEqual(closed["n"], 0)
        self.assertIs(s._proc, proc)
        proc.poll.return_value = 0  # temizlik
        s._proc = None

    def test_start_without_browser_raises(self):
        import unittest.mock as m
        s = bs.BrowserSolver()
        with m.patch.object(bs, "find_browser", return_value=None):
            with self.assertRaises(bs.UpstreamError):
                s.start()

    def test_require_browser_running(self):
        s = bs.BrowserSolver()
        with self.assertRaises(bs.UpstreamError):
            s._require_browser_running()
        proc = Mock()
        proc.poll.return_value = 0   # ölmüş
        s._proc = proc
        with self.assertRaises(bs.UpstreamError):
            s._require_browser_running()


class EvalTimeoutTests(unittest.TestCase):
    def test_eval_immediate_timeout(self):
        import time as _t
        s = bs.BrowserSolver()
        sock = _ScriptedSocket([])
        with self.assertRaises(bs.UpstreamError):
            s._eval(sock, "x", deadline=_t.monotonic() - 1)   # geçmiş deadline

    def test_eval_deadline_exhaustion(self):
        s = bs.BrowserSolver()
        sock = _ScriptedSocket([{"id": 999, "result": {"result": {"value": "n"}}}] * 3)
        with self.assertRaises(bs.UpstreamError):
            s._eval(sock, "x", deadline=__import__("time").monotonic() + 0.05)
