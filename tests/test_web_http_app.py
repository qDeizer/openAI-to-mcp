"""HTTP yönlendirme, hata eşleme ve soketsiz SSE yanıtları."""
from __future__ import annotations

import io
import json
import unittest
from unittest.mock import Mock

from openmcp.errors import AuthError, InvalidInput, OpenMCPError, UpstreamError
from openmcp.web.http_app import Request, Response, Router, Stream, make_handler


def _exchange(router, raw, *, fail_on=None, **handler_options):
    """BaseHTTPRequestHandler'a soket yerine bellek içi bir taşıma ver."""
    output = io.BytesIO()

    def sendall(chunk):
        if fail_on is not None and bytes(chunk) == fail_on:
            raise BrokenPipeError()
        output.write(chunk)

    connection = Mock(spec=["makefile", "sendall"])
    connection.makefile.return_value = io.BytesIO(raw)
    connection.sendall.side_effect = sendall
    handler = make_handler(router, **handler_options)(connection, ("127.0.0.1", 12345), None)
    headers, body = output.getvalue().split(b"\r\n\r\n", 1)
    return handler, headers.split(b"\r\n"), body


class RouterDispatchTests(unittest.TestCase):
    def test_unknown_path_returns_404(self):
        response = Router().dispatch(Request("GET", "/missing", {}, {}, b""))
        self.assertEqual(response.status, 404)
        self.assertEqual(json.loads(response.body), {"error": "yol yok"})

    def test_known_path_with_wrong_method_returns_405(self):
        router = Router()
        handler = Mock(return_value=Response())
        router.add("GET", "/item/{id}", handler)
        response = router.dispatch(Request("DELETE", "/item/123", {}, {}, b""))
        self.assertEqual(response.status, 405)
        self.assertEqual(json.loads(response.body), {"error": "yöntem desteklenmiyor"})
        handler.assert_not_called()

    def test_invalid_json_body_maps_to_400(self):
        router = Router()
        router.add("POST", "/payload", lambda r: Response.json(r.json()))
        for raw, message in ((b"{", "Gövde geçerli JSON değil"),
                             (b"[]", "Gövde JSON nesnesi olmalı")):
            with self.subTest(raw=raw):
                response = router.dispatch(Request("POST", "/payload", {}, {}, raw))
                self.assertEqual(response.status, 400)
                self.assertEqual(json.loads(response.body), {"error": message})

    def test_domain_errors_map_to_expected_status(self):
        router = Router()
        handler = Mock()
        router.add("GET", "/error", handler)
        for error, status in ((InvalidInput, 400), (AuthError, 401), (UpstreamError, 502),
                              (OpenMCPError, 500)):
            with self.subTest(error=error):
                handler.side_effect = error("operation failed")
                response = router.dispatch(Request("GET", "/error", {}, {}, b""))
                self.assertEqual(response.status, status)
                self.assertEqual(json.loads(response.body), {"error": "operation failed"})

    def test_unexpected_error_is_logged_and_mapped_to_500(self):
        router = Router()
        router.add("GET", "/error", Mock(side_effect=RuntimeError("unexpected failure")))
        with self.assertLogs("openmcp.web", level="ERROR") as logs:
            response = router.dispatch(Request("GET", "/error", {}, {}, b""))
        self.assertIn("GET /error", logs.output[0])
        self.assertEqual(response.status, 500)
        self.assertEqual(json.loads(response.body), {"error": "RuntimeError: unexpected failure"})

    def test_stream_dispatch_keeps_chunks_lazy(self):
        router = Router()
        emitted = []

        def chunks():
            emitted.append(True)
            yield b"data: hello\n\n"

        stream = Stream(chunks())
        router.add("POST", "/stream", lambda r: stream)
        response = router.dispatch(Request("POST", "/stream", {}, {}, b""))
        self.assertIs(response, stream)
        self.assertEqual(emitted, [])
        self.assertEqual(list(response.chunks), [b"data: hello\n\n"])


class HttpHandlerTests(unittest.TestCase):
    def setUp(self):
        self.router = Router()

    def test_http_request_parses_query_headers_and_body(self):
        route = Mock(return_value=Response.json({"ok": True}, status=201))
        self.router.add("POST", "/echo/{name}", route)
        _, headers, body = _exchange(
            self.router, b"POST /echo/a%20b?q=one&q=two HTTP/1.1\r\nHost: localhost\r\n"
                         b"X-Trace: test\r\nContent-Length: 7\r\n\r\n{\"x\":1}",
        )
        request = route.call_args.args[0]
        self.assertEqual(request, Request(
            "POST", "/echo/a%20b", {"q": ["one", "two"]},
            {"host": "localhost", "x-trace": "test", "content-length": "7"},
            b'{"x":1}', {"name": "a b"},
        ))
        self.assertEqual(headers[0], b"HTTP/1.1 201 Created")
        self.assertIn(b"Content-Type: application/json; charset=utf-8", headers)
        self.assertIn(b"Cache-Control: no-store", headers)
        self.assertIn(b"X-Content-Type-Options: nosniff", headers)
        self.assertEqual(json.loads(body), {"ok": True})

    def test_head_routes_to_get_without_writing_body(self):
        route = Mock(return_value=Response(body=b"content", headers={"Cache-Control": "private"}))
        self.router.add("GET", "/page", route)
        _, headers, body = _exchange(self.router, b"HEAD /page HTTP/1.1\r\nHost: localhost\r\n\r\n")
        route.assert_called_once()
        self.assertEqual(route.call_args.args[0].method, "HEAD")
        self.assertIn(b"Content-Length: 7", headers)
        self.assertIn(b"Cache-Control: private", headers)
        self.assertEqual(body, b"")

    def test_invalid_or_oversized_content_length_is_rejected_before_dispatch(self):
        route = Mock(return_value=Response())
        self.router.add("POST", "/upload", route)
        for length in (b"bad", b"-1", b"5"):
            with self.subTest(length=length):
                raw = b"POST /upload HTTP/1.1\r\nContent-Length: " + length + b"\r\n\r\n"
                handler, headers, body = _exchange(self.router, raw, max_body=4)
                self.assertTrue(handler.close_connection)
                self.assertTrue(headers[0].startswith(b"HTTP/1.1 413 "))
                self.assertEqual(json.loads(body), {"error": "gövde çok büyük ya da geçersiz"})
        route.assert_not_called()

    def test_stream_writes_sse_chunks_and_closes_connection(self):
        chunks = [b"data: first\n\n", b"data: second\n\n"]
        self.router.add("POST", "/stream", lambda r: Stream(iter(chunks), status=202))
        handler, headers, body = _exchange(self.router, b"POST /stream HTTP/1.1\r\nHost: localhost\r\n\r\n")
        self.assertEqual(headers[0], b"HTTP/1.1 202 Accepted")
        self.assertIn(b"Content-Type: text/event-stream", headers)
        self.assertIn(b"Cache-Control: no-cache", headers)
        self.assertIn(b"Connection: close", headers)
        self.assertEqual(body, b"".join(chunks))
        self.assertTrue(handler.close_connection)

    def test_stream_handles_client_disconnect(self):
        chunk = b"data: first\n\n"
        self.router.add("POST", "/stream", lambda r: Stream(iter([chunk])))
        with self.assertLogs("openmcp.web", level="INFO") as logs:
            _, headers, body = _exchange(self.router, b"POST /stream HTTP/1.1\r\n\r\n", fail_on=chunk)
        self.assertIn("istemci akışı kapattı: /stream", logs.output[0])
        self.assertEqual(headers[0], b"HTTP/1.1 200 OK")
        self.assertEqual(body, b"")

    def test_options_returns_cors_headers_and_no_body(self):
        _, headers, body = _exchange(self.router, b"OPTIONS /echo HTTP/1.1\r\n\r\n", cors=True)
        self.assertEqual(headers[0], b"HTTP/1.1 204 No Content")
        self.assertIn(b"Access-Control-Allow-Origin: *", headers)
        self.assertIn(b"Access-Control-Allow-Methods: GET, POST, PUT, DELETE, OPTIONS", headers)
        self.assertIn(b"Content-Length: 0", headers)
        self.assertEqual(body, b"")
