"""Transport katmanı: sıkıştırma, proxy tespiti, başlık sırası, SSE akışı, hatalar."""
from __future__ import annotations

import gzip
from http import client as http_client
import os
import unittest
import zlib

from openmcp.errors import UpstreamError
from openmcp.transport import http


class DecompressTests(unittest.TestCase):
    def test_identity_passthrough(self):
        self.assertEqual(http._decompress(b"abc", ""), b"abc")
        self.assertEqual(http._decompress(b"abc", "identity"), b"abc")

    def test_gzip(self):
        raw = b"merhaba dunya" * 10
        self.assertEqual(http._decompress(gzip.compress(raw), "gzip"), raw)
        self.assertEqual(http._decompress(gzip.compress(raw), " GZIP "), raw)

    def test_deflate(self):
        raw = b"x" * 500
        self.assertEqual(http._decompress(zlib.compress(raw), "deflate"), raw)

    def test_unsupported_raises(self):
        with self.assertRaises(UpstreamError) as ctx:
            http._decompress(b"x", "br")
        self.assertIn("Desteklenmeyen", str(ctx.exception))


class ProxyTests(unittest.TestCase):
    def setUp(self):
        self._saved = {k: os.environ.get(k) for k in
                       ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")}
        for k in self._saved:
            os.environ.pop(k, None)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_none_when_unset(self):
        self.assertIsNone(http.proxy_url())

    def test_detects_https_proxy(self):
        os.environ["https_proxy"] = "http://127.0.0.1:8080"
        self.assertEqual(http.proxy_url(), "http://127.0.0.1:8080")

    def test_direct_connect_without_proxy(self):
        conn = http._connect("example.com", 5)
        self.assertIsInstance(conn, http_client.HTTPSConnection)
        self.assertEqual(conn.host, "example.com")
        conn.close()

    def test_tunnel_when_proxy(self):
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:8888"
        conn = http._connect("example.com", 5)
        self.assertEqual(conn.host, "127.0.0.1")
        self.assertEqual(conn.port, 8888)
        self.assertEqual(conn._tunnel_host, "example.com")
        conn.close()


class _FakeResponse:
    status = 200

    def __init__(self, body=b"", headers=None, iter_lines=None):
        class _H:
            def __init__(self, hs):
                self._hs = hs

            def get_all(self, name):
                return [v for k, v in self._hs if k.lower() == name.lower()] or None

        self._body = body
        self._headers = headers or []
        self.headers = _H(self._headers)
        self._iter = iter_lines or []

    def read(self, n=None):
        return self._body if n is None else self._body[:n]

    def getheaders(self):
        return list(self._headers)

    def __iter__(self):
        return iter(self._iter)


class _FakeConn:
    def __init__(self, resp):
        self._resp = resp
        self.closed = False
        self.sent_headers = []

    def putrequest(self, *a, **k):
        pass

    def putheader(self, name, value):
        self.sent_headers.append((name, value))

    def endheaders(self, body=None):
        pass

    def getresponse(self):
        return self._resp

    def close(self):
        self.closed = True


class RequestTests(unittest.TestCase):
    def _patch(self, resp):
        conn = _FakeConn(resp)
        orig = http._connect
        http._connect = lambda host, timeout: conn
        return conn, orig

    def test_request_decompresses_and_parses_cookies(self):
        raw = b"payload-body"
        resp = _FakeResponse(gzip.compress(raw),
                             headers=[("content-encoding", "gzip"),
                                      ("Set-Cookie", "a=1; Path=/"),
                                      ("Set-Cookie", "b=2")])
        conn, orig = self._patch(resp)
        try:
            r = http.request("GET", "https://x.test/p?q=1", [("host", "x.test")])
        finally:
            http._connect = orig
        self.assertEqual(r.body, raw)
        self.assertEqual(r.status, 200)
        self.assertTrue(conn.closed)
        cookies = http.parse_set_cookies(r.set_cookies)
        self.assertEqual(cookies, {"a": "1", "b": "2"})

    def test_request_connection_error_raises(self):
        class _BadConn:
            def putrequest(self, *a, **k):
                raise OSError("boom")

            def close(self):
                pass

        orig = http._connect
        http._connect = lambda host, timeout: _BadConn()
        try:
            with self.assertRaises(UpstreamError) as ctx:
                http.request("GET", "https://y.test/", [])
        finally:
            http._connect = orig
        self.assertIn("bağlantı hatası", str(ctx.exception))

    def test_stream_lines_yields_and_errors(self):
        resp = _FakeResponse(iter_lines=[b"data: 1\r\n", b"data: 2\r\n"])
        conn, orig = self._patch(resp)
        try:
            lines = list(http.stream_lines("GET", "https://z.test/", []))
        finally:
            http._connect = orig
        self.assertEqual(lines, ["data: 1", "data: 2"])

    def test_stream_lines_non_2xx_raises(self):
        resp = _FakeResponse(b"bad")
        resp.status = 500
        conn, orig = self._patch(resp)
        try:
            with self.assertRaises(UpstreamError) as ctx:
                list(http.stream_lines("GET", "https://z.test/", []))
        finally:
            http._connect = orig
        self.assertEqual(ctx.exception.status, 500)


class HandshakeOrderTests(unittest.TestCase):
    """OrderedHandshakeConnection başlık sırası: kütüphane → uygulama → extensions."""

    def test_header_order(self):
        from websockets.datastructures import Headers
        from openmcp.transport.websocket import _LEADING, _TRAILING
        lib = Headers()
        lib["Host"] = "h"
        lib["Connection"] = "Upgrade"
        lib["Upgrade"] = "websocket"
        lib["Sec-WebSocket-Version"] = "13"
        lib["Sec-WebSocket-Key"] = "k"
        lib["Sec-WebSocket-Extensions"] = "permessage-deflate"
        ordered = Headers()
        for name in _LEADING:
            if name in lib:
                ordered[name] = lib[name]
        for name, value in [("authorization", "B"), ("originator", "O")]:
            ordered[name] = value
        if "Sec-WebSocket-Extensions" in lib:
            ordered[_TRAILING] = lib["Sec-WebSocket-Extensions"]
        names = list(ordered)
        self.assertEqual([n.lower() for n in names[: len(_LEADING)]], [n.lower() for n in _LEADING])
        self.assertEqual(names[len(_LEADING):len(_LEADING) + 2],
                         ["authorization", "originator"])
        self.assertEqual(names[-1].lower(), _TRAILING.lower())


if __name__ == "__main__":
    unittest.main()


class HandshakeExecutionTests(unittest.TestCase):
    """OrderedHandshakeConnection.handshake() gercek kod yolunu calistirir."""

    def _make(self):
        from openmcp.transport.websocket import OrderedHandshakeConnection
        from websockets.datastructures import Headers

        class _Proto:
            def __init__(self):
                self.sent = None
                self.handshake_exc = None

            def connect(self):
                class _Req:
                    def __init__(self):
                        self.headers = Headers()
                req = _Req()
                req.headers["Host"] = "h"
                req.headers["Connection"] = "Upgrade"
                req.headers["Upgrade"] = "websocket"
                req.headers["Sec-WebSocket-Version"] = "13"
                req.headers["Sec-WebSocket-Key"] = "k"
                return req

            def send_request(self, request):
                self.sent = request

        class _Evt:
            def wait(self, timeout=None):
                return True

        conn = OrderedHandshakeConnection.__new__(OrderedHandshakeConnection)
        conn.protocol = _Proto()
        conn.response_rcvd = _Evt()

        class _Ctx:
            def __enter__(self): return self
            def __exit__(self, *a): return False

        conn.send_context = lambda expected_state=None: _Ctx()
        return conn

    def test_orders_headers_and_sends(self):
        conn = self._make()
        conn.handshake(additional_headers=[("authorization", "B"), ("originator", "O")])
        names = list(conn.protocol.sent.headers)
        self.assertEqual([n.lower() for n in names[:5]],
                         ["host", "connection", "upgrade", "sec-websocket-version",
                          "sec-websocket-key"])
        self.assertEqual(names[-2:], ["authorization", "originator"])

    def test_raises_handshake_exception(self):
        conn = self._make()
        conn.protocol.handshake_exc = RuntimeError("bad")
        with self.assertRaises(RuntimeError):
            conn.handshake()

    def test_timeout_raises(self):
        conn = self._make()

        class _Evt:
            def wait(self, timeout=None):
                return False
        conn.response_rcvd = _Evt()
        with self.assertRaises(TimeoutError):
            conn.handshake()
