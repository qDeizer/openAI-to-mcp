"""Birleşik sunucu parçaları: WebSocket çerçeveleri, multipart, ses kodeki, arama sonuçları,
chat seçenekleri, API anahtarı koruması, MCP HTTP taşıması, realtime/live yardımcıları."""
from __future__ import annotations

import base64
import io
import json
import struct
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import Mock

from openmcp.audio import codec
from openmcp.audio.realtime import resolve_voice
from openmcp.codex.chat import search_results
from openmcp.codex.events import Citation, EventParser, ReasoningDelta
from openmcp.codex.usage import parse_usage
from openmcp.errors import InvalidInput
from openmcp.mcp import http as mcp_http
from openmcp.mcp.protocol import McpServer, Tool, schema
from openmcp.proxy import openai_chat
from openmcp.proxy.account import remaining_percent
from openmcp.realtime.live import VoiceSessions, normalize_sdp
from openmcp.realtime.relay import upstream_query
from openmcp.realtime.sideband import ASSISTANT_TOOL, history_items
from openmcp.server import ApiKeyGuard, Mux
from openmcp.web.http_app import Request, Response, Router
from openmcp.web.websocket import ConnectionClosed, WebSocket, accept_key


def _request(method="GET", path="/", headers=None, body=b"", query=None):
    return Request(method, path, query or {}, {k.lower(): v for k, v in (headers or {}).items()}, body)


def _masked_frame(opcode: int, payload: bytes, fin: bool = True) -> bytes:
    mask = b"\x01\x02\x03\x04"
    head = bytes([(0x80 if fin else 0) | opcode])
    n = len(payload)
    head += bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack("!H", n)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


class WebSocketTests(unittest.TestCase):
    def test_accept_key_matches_rfc_example(self):
        self.assertEqual(accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_reassembles_fragments_answers_ping_and_closes(self):
        raw = (_masked_frame(0x1, b"mer", fin=False) + _masked_frame(0x9, b"p")
               + _masked_frame(0x0, b"haba") + _masked_frame(0x2, b"x" * 300)
               + _masked_frame(0x8, b"\x03\xe8"))
        out = io.BytesIO()
        ws = WebSocket(io.BytesIO(raw), out)
        self.assertEqual(ws.recv(), "merhaba")
        self.assertEqual(ws.recv(), b"x" * 300)
        with self.assertRaises(ConnectionClosed):
            ws.recv()
        written = out.getvalue()
        self.assertEqual(written[:3], b"\x8a\x01p")          # pong, maskesiz
        self.assertIn(b"\x88\x02\x03\xe8", written)            # close yanıtı

    def test_send_uses_extended_length(self):
        out = io.BytesIO()
        WebSocket(io.BytesIO(), out).send("a" * 200)
        self.assertEqual(out.getvalue()[:4], b"\x81\x7e\x00\xc8")


class MultipartTests(unittest.TestCase):
    def test_form_parses_files_and_fields(self):
        b = "XYZ"
        body = (f"--{b}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\nwhisper-1\r\n"
                f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.wav\"\r\n"
                f"Content-Type: audio/wav\r\n\r\n").encode() + b"\x00\x01RIFF" + f"\r\n--{b}--\r\n".encode()
        form = _request("POST", headers={"content-type": f"multipart/form-data; boundary={b}"},
                        body=body).form()
        self.assertEqual(form["model"][0].text, "whisper-1")
        self.assertEqual((form["file"][0].filename, form["file"][0].data), ("a.wav", b"\x00\x01RIFF"))

    def test_form_requires_multipart(self):
        with self.assertRaises(InvalidInput):
            _request("POST", headers={"content-type": "application/json"}).form()


class CodecTests(unittest.TestCase):
    def _wav(self, channels: int, frames: bytes, rate: int = 16000) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(channels)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(frames)
        return buf.getvalue()

    def test_stereo_wav_is_downmixed(self):
        frames = struct.pack("<4h", 100, 300, -50, 50)
        pcm, rate = codec.to_pcm(self._wav(2, frames, rate=24000))
        self.assertEqual((struct.unpack("<2h", pcm), rate), ((200, 0), 24000))

    def test_non_24k_wav_is_resampled(self):
        frames = struct.pack("<8h", 0, 0, 100, 100, 200, 200, 300, 300)
        pcm, rate = codec.to_pcm(self._wav(2, frames, rate=48000))
        self.assertEqual((rate, struct.unpack("<2h", pcm)), (24000, (0, 200)))

    def test_raw_pcm_and_wav_roundtrip(self):
        self.assertEqual(codec.to_pcm(b"\x01\x02", "x.pcm"), (b"\x01\x02", 24000))
        wav, mime = codec.encode(b"\x00\x00" * 10, "wav")
        self.assertEqual((codec.to_pcm(wav)[0], mime), (b"\x00\x00" * 10, "audio/wav"))
        self.assertEqual(codec.encode(b"ab", "pcm"), (b"ab", "audio/pcm"))

    def test_unknown_format_is_rejected(self):
        with self.assertRaises(InvalidInput):
            codec.encode(b"", "xyz")

    def test_tts_voice_aliases(self):
        self.assertEqual((resolve_voice("nova"), resolve_voice("MARIN")), ("coral", "marin"))
        with self.assertRaises(InvalidInput):
            resolve_voice("nobody")


class SearchAndEventsTests(unittest.TestCase):
    def test_citation_and_reasoning_events(self):
        parser = EventParser()
        self.assertEqual(parser.feed({"type": "response.reasoning_summary_text.delta", "delta": "d"}),
                         [ReasoningDelta("d")])
        cite = parser.feed({"type": "response.output_text.annotation.added", "annotation": {
            "type": "url_citation", "url": "https://a.b", "title": "T", "start_index": 1, "end_index": 4}})
        self.assertEqual(cite, [Citation("https://a.b", "T", 1, 4)])

    def test_search_results_dedupe_strip_tracking_and_snippet(self):
        text = "Birinci cümle. İkinci bilgi burada ([a.b](https://a.b/x?utm_source=openai))."
        start = text.index("([a.b]")
        cites = [{"url": "https://a.b/x?utm_source=openai", "title": "A", "start_index": start,
                  "end_index": start + 10}] * 2
        results = search_results({"text": text, "citations": cites})
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["url"], "https://a.b/x")
        self.assertEqual(results[0]["snippet"], "İkinci bilgi burada")


class ChatOptionsTests(unittest.TestCase):
    def test_limits_formats_and_web_search(self):
        req = openai_chat.to_responses({
            "model": "gpt-6.2-sol", "messages": [{"role": "user", "content": [
                {"type": "text", "text": "hi"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA", "detail": "low"}}]}],
            "max_completion_tokens": 77, "reasoning_effort": "minimal", "verbosity": "high",
            "response_format": {"type": "json_schema", "json_schema": {"name": "n", "schema": {"type": "object"},
                                                                   "strict": True}},
            "web_search_options": {}})
        self.assertEqual(req["max_output_tokens"], 77)
        self.assertEqual(req["reasoning"], {"effort": "minimal"})
        self.assertEqual(req["text"], {"verbosity": "high", "format": {
            "type": "json_schema", "name": "n", "schema": {"type": "object"}, "strict": True}})
        self.assertIn({"type": "web_search"}, req["tools"])
        self.assertEqual(req["input"][0]["content"][1]["detail"], "low")

    def test_completion_exposes_reasoning_and_annotations(self):
        from openmcp.codex.events import Completed, TextDelta
        out = openai_chat.completion("m", [ReasoningDelta("düşün"), TextDelta("ok"),
                                           Citation("https://a.b", "T", 0, 2), Completed("r", {})])
        message = out["choices"][0]["message"]
        self.assertEqual(message["reasoning_content"], "düşün")
        self.assertEqual(message["annotations"][0]["url_citation"]["url"], "https://a.b")


class GuardAndMuxTests(unittest.TestCase):
    def test_guard_accepts_bearer_header_subprotocol_and_rejects_others(self):
        guard = ApiKeyGuard(["k1", "k2"])
        self.assertIsNone(guard(_request(headers={"authorization": "Bearer k2"})))
        self.assertIsNone(guard(_request(headers={"x-api-key": "k1"})))
        self.assertIsNone(guard(_request(headers={
            "sec-websocket-protocol": "realtime, openai-insecure-api-key.k1"})))
        self.assertIsNone(guard(_request(path="/health")))
        self.assertEqual(guard(_request(headers={"authorization": "Bearer no"})).status, 401)
        self.assertIsNone(ApiKeyGuard([""])(_request()))

    def test_mux_routes_gui_and_api_paths(self):
        web, api = Router(), Router()
        web.add("GET", "/", lambda r: Response.json("web"))
        api.add("GET", "/v1/models", lambda r: Response.json("api"))
        mux = Mux(web, api)
        self.assertEqual(json.loads(mux.dispatch(_request(path="/")).body), "web")
        self.assertEqual(json.loads(mux.dispatch(_request(path="/v1/models")).body), "api")


class McpHttpTests(unittest.TestCase):
    def setUp(self):
        server = McpServer("t", "1", [Tool("echo", "", schema({}), lambda a: {"ok": True})])
        self.router = Router().include(mcp_http.register(server))

    def _post(self, payload):
        return self.router.dispatch(_request("POST", "/mcp", body=json.dumps(payload).encode()))

    def test_initialize_sets_session_and_tools_call_works(self):
        init = self._post({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertIn("Mcp-Session-Id", init.headers)
        call = json.loads(self._post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                      "params": {"name": "echo", "arguments": {}}}).body)
        self.assertFalse(call["result"]["isError"])

    def test_notification_only_returns_202_and_batch_returns_list(self):
        self.assertEqual(self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}).status, 202)
        batch = json.loads(self._post([{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                       {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]).body)
        self.assertEqual([m["id"] for m in batch], [1, 2])


class RealtimeTests(unittest.TestCase):
    def test_upstream_query_defaults_model_and_keeps_call_id(self):
        self.assertEqual(upstream_query({}), "model=gpt-realtime")
        self.assertEqual(upstream_query({"call_id": ["rtc_1"], "foo": ["x"]}), "call_id=rtc_1")

    def test_normalize_sdp(self):
        self.assertEqual(normalize_sdp("v=0\no=x\n\n"), "v=0\r\no=x\r\n")
        with self.assertRaises(InvalidInput):
            normalize_sdp("hello")

    def test_live_session_forwards_contract_and_defaults_model(self):
        up = Mock()
        up.request.return_value = SimpleNamespace(status=201, json=lambda: {
            "session": {"id": "live_1"}, "transport": {"type": "webrtc", "sdp": "v=0 answer"}})
        result = VoiceSessions(up).start_live("v=0\r\n", voice="cedar")
        sent = json.loads(up.request.call_args.args[2])
        self.assertEqual(sent["session"]["delegation"], {"type": "client"})
        self.assertEqual(sent["session"]["model"], "gpt-live-1")
        self.assertEqual((result["answer"], result["session_id"]), ("v=0 answer", "live_1"))


class RealtimeVoiceTests(unittest.TestCase):
    def _sessions(self, status=201):
        up, agent = Mock(), Mock()
        up.request.return_value = SimpleNamespace(
            status=status, body=b"v=0 answer", headers={
                "content-type": "application/sdp", "location": "/v1/realtime/calls/rtc_42"})
        return VoiceSessions(up, agent, live_backend="realtime"), up, agent

    def test_start_realtime_sends_tool_and_attaches_sideband(self):
        sessions, up, agent = self._sessions()
        result = sessions.start_realtime("v=0\r\n", voice="nope", history=[{"role": "user", "content": "x"}])
        body = up.request.call_args.args[2].decode()
        self.assertIn('"ask_assistant"', body)
        self.assertIn("multipart/form-data", up.request.call_args.kwargs["content_type"])
        self.assertEqual((result["session_id"], result["voice"], result["delegation"]),
                         ("rtc_42", "marin", "server"))
        agent.attach.assert_called_once_with("rtc_42", [{"role": "user", "content": "x"}], None)

    def test_live_request_is_translated_to_realtime(self):
        sessions, _, _ = self._sessions()
        status, data = sessions.live({"session": {"instructions": "hi", "audio": {"output": {"voice": "cedar"}}},
                                      "transport": {"type": "webrtc", "sdp": "v=0"}})
        self.assertEqual((status, data["session"]["id"], data["transport"]["sdp"]),
                         (201, "rtc_42", "v=0 answer"))

    def test_upstream_failure_is_reported(self):
        sessions, up, _ = self._sessions(status=403)
        up.request.return_value.headers = {}
        status, data = sessions.live({"transport": {"sdp": "v=0"}})
        self.assertEqual(status, 403)
        self.assertIn("realtime", data["error"]["message"])

    def test_history_items_and_tool_schema(self):
        items = history_items([{"role": "assistant", "content": [{"type": "output_text", "text": "a"}]},
                               {"role": "user", "content": "b"}, {"role": "user", "content": " "}])
        self.assertEqual([i["content"][0]["type"] for i in items], ["output_text", "input_text"])
        self.assertEqual(ASSISTANT_TOOL["parameters"]["required"], ["request"])


class ModelSettingsTests(unittest.TestCase):
    ENTRY = {"slug": "m1", "display_name": "M1", "input_modalities": ["text"],
             "default_reasoning_level": "low", "context_window": 1000, "default_verbosity": "low",
             "support_verbosity": True, "supports_parallel_tool_calls": False,
             "supported_reasoning_levels": [{"effort": "low"}, {"effort": "medium"}, {"effort": "high"}]}

    def setUp(self):
        import tempfile
        from pathlib import Path
        from openmcp.codex.model_settings import ModelSettings
        self.tmp = tempfile.TemporaryDirectory()
        catalog = Mock()
        catalog.entry.side_effect = lambda slug: self.ENTRY if slug == "m1" else None
        catalog.models.return_value = ["m1"]
        self.settings = ModelSettings(catalog, Path(self.tmp.name) / "s.json")

    def tearDown(self):
        self.tmp.cleanup()

    def _req(self, **extra):
        return {"model": "m1", "input": [{"type": "message", "role": "user",
                                          "content": [{"type": "input_text", "text": "x"}]}], **extra}

    def test_catalog_defaults_and_effort_clamping(self):
        spec = self.settings.spec("m1")
        self.assertEqual((spec["vision"], spec["efforts"], spec["context_window"]),
                         (False, ["low", "medium", "high"], 1000))
        self.assertEqual(self.settings.apply(self._req())["reasoning"]["effort"], "low")
        self.assertEqual(self.settings.apply(self._req(reasoning={"effort": "ultra"}))["reasoning"]["effort"], "high")
        self.assertEqual(self.settings.apply(self._req())["text"], {"verbosity": "low"})

    def test_overrides_persist_and_enforce(self):
        self.settings.update("m1", {"max_output_tokens": 100, "default_effort": "medium", "vision": True})
        out = self.settings.apply(self._req(max_output_tokens=5000))
        self.assertEqual((out["max_output_tokens"], out["reasoning"]["effort"]), (100, "medium"))
        self.settings.update("m1", {"files": False, "enabled": True})
        file_req = self._req()
        file_req["input"][0]["content"].append({"type": "input_file", "file_data": "x"})
        with self.assertRaises(InvalidInput):
            self.settings.apply(file_req)
        self.assertEqual(self.settings.reset("m1")["max_output_tokens"], None)

    def test_vision_disabled_model_rejects_images_and_disabled_model_rejected(self):
        req = self._req()
        req["input"][0]["content"].append({"type": "input_image", "image_url": "data:"})
        with self.assertRaises(InvalidInput):
            self.settings.apply(req)
        self.settings.update("m1", {"enabled": False})
        with self.assertRaises(InvalidInput):
            self.settings.apply(self._req())
        self.assertEqual(self.settings.all(include_disabled=False), [])

    def test_invalid_changes_rejected(self):
        for changes in ({"nope": 1}, {"default_effort": "turbo"}, {"max_output_tokens": -1},
                        {"vision": "yes"}):
            with self.assertRaises(InvalidInput):
                self.settings.update("m1", changes)

    def test_unknown_model_is_not_restricted(self):
        out = self.settings.apply({"model": "other", "input": [], "reasoning": {"effort": "ultra"}})
        self.assertEqual(out["reasoning"]["effort"], "ultra")

    def test_llm_info_shape(self):
        from openmcp.proxy.models import llm_info
        info = llm_info(self.settings.spec("m1"))
        self.assertEqual((info["kind"], info["endpoint"], info["capabilities"]["vision"]),
                         ("llm", "/v1/chat/completions", False))
        self.assertEqual(info["params"]["reasoning_effort"]["default"], "low")


class RealtimeTurnTests(unittest.TestCase):
    def test_tool_and_replay_helpers(self):
        from openmcp.realtime.turn import _replayable, _tool
        self.assertEqual(_tool({"type": "function", "function": {"name": "f"}})["name"], "f")
        with self.assertRaises(InvalidInput):
            _tool({"description": "isimsiz"})
        self.assertEqual(_replayable({"type": "function_call", "call_id": "c", "name": "f"})["arguments"], "{}")
        self.assertEqual(_replayable({"type": "message", "content": [{"transcript": "t"}]})["content"],
                         [{"type": "output_text", "text": "t"}])

    def test_run_requires_input(self):
        from openmcp.realtime.turn import RealtimeTurn
        with self.assertRaises(InvalidInput):
            RealtimeTurn(Mock()).run()


class RealtimeSessionsTests(unittest.TestCase):
    def _manager(self, replies):
        import queue as q
        from openmcp.realtime.sessions import RealtimeSessions
        incoming = q.Queue()

        class FakeWS:
            def __init__(self):
                self.sent = []

            def send(self, raw):
                self.sent.append(json.loads(raw))
                for event in replies.get(self.sent[-1]["type"], []):
                    incoming.put(json.dumps(event))

            def __iter__(self):
                while True:
                    item = incoming.get()
                    if item is None:
                        return
                    yield item

            def close(self):
                incoming.put(None)

        ws = FakeWS()
        up = Mock()
        up.connect.return_value = ws
        return RealtimeSessions(up), ws

    def test_open_send_tool_loop_and_close(self):
        audio = base64.b64encode(b"\x00\x00" * 10).decode()
        manager, ws = self._manager({
            "session.update": [{"type": "session.updated"}],
            "response.create": [
                {"type": "response.output_audio.delta", "delta": audio},
                {"type": "response.output_audio_transcript.delta", "delta": "Merhaba"},
                {"type": "response.function_call_arguments.done", "call_id": "c1", "name": "f",
                 "arguments": "{}"},
                {"type": "response.done"}]})
        opened = manager.open(tools=[{"name": "f"}])
        sid = opened["session_id"]
        self.assertIn("session.updated", opened["event_types"])
        out = manager.send(sid, text="selam", function_outputs=[{"call_id": "c0", "output": {"a": 1}}])
        self.assertEqual((out["text"], out["function_calls"][0]["name"]), ("Merhaba", "f"))
        self.assertTrue(out["audio_wav"].startswith(b"RIFF"))
        kinds = [e["type"] for e in ws.sent]
        self.assertEqual(kinds[-3:], ["conversation.item.create", "conversation.item.create",
                                       "response.create"])
        self.assertEqual(ws.sent[1]["item"]["output"], '{"a": 1}')
        self.assertEqual(manager.list()[0]["session_id"], sid)
        manager.close(sid)
        with self.assertRaises(InvalidInput):
            manager.send(sid, text="x")


class AttachmentAndChatParityTests(unittest.TestCase):
    def test_content_part_kinds(self):
        import base64 as b64
        import tempfile
        from pathlib import Path
        from openmcp.util.media import content_part
        from tests.helpers import rgb_png
        png = "data:image/png;base64," + b64.b64encode(rgb_png(2, 2, lambda x, y: (1, 2, 3))).decode()
        self.assertEqual(content_part(png)["type"], "input_image")
        self.assertEqual(content_part("https://x.y/a.pdf"), {"type": "input_file", "file_url": "https://x.y/a.pdf"})
        self.assertEqual(content_part("https://x.y/a.jpg")["type"], "input_image")
        pdf = content_part("data:application/pdf;base64," + b64.b64encode(b"%PDF").decode())
        self.assertEqual((pdf["type"], pdf["filename"]), ("input_file", "document.pdf"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "notes.txt"
            path.write_text("hi")
            with self.assertRaises(InvalidInput):
                content_part(str(path))
            self.assertEqual(content_part(str(path), allow_paths=True)["filename"], "notes.txt")

    def test_chat_service_sends_attachments_limit_and_format(self):
        from openmcp.codex.chat import ChatService
        from openmcp.codex.responses import ChatResult
        responses = Mock()
        responses.complete.return_value = ChatResult(text="ok")
        ChatService(responses).chat("soru", attachments=[{"type": "input_image", "image_url": "u"}],
                                    max_output_tokens=9, text={"format": {"type": "json_object"}})
        request = responses.complete.call_args.args[0]
        self.assertEqual(request["input"][-1]["content"][1], {"type": "input_image", "image_url": "u"})
        self.assertEqual((request["max_output_tokens"], request["text"]["format"]["type"]), (9, "json_object"))

    def test_translate_uses_chat(self):
        from openmcp.codex.chat import ChatService
        from openmcp.codex.responses import ChatResult
        responses = Mock()
        responses.complete.return_value = ChatResult(text="hello")
        self.assertEqual(ChatService(responses).translate("merhaba"), "hello")
        self.assertEqual(ChatService(responses).translate("  "), "  ")


class UsageTests(unittest.TestCase):
    def test_summary_and_remaining_percent(self):
        usage = parse_usage({"plan_type": "plus", "rate_limit": {
            "primary_window": {"used_percent": 20, "limit_window_seconds": 18000,
                               "reset_after_seconds": 3700, "reset_at": 1},
            "secondary_window": {"used_percent": 45, "limit_window_seconds": 604800,
                                 "reset_after_seconds": 90000}}})
        self.assertEqual(usage["primary"]["resets_in"], "1s 1dk")
        self.assertIn("5 saatlik %80 kaldı", usage["summary"])
        self.assertEqual(remaining_percent(usage), 55)


if __name__ == "__main__":
    unittest.main()
