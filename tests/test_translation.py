import json
import unittest

from openmcp.codex.events import Completed, EventParser, TextDelta, ToolCall, ToolCallReady
from openmcp.errors import UpstreamError
from openmcp.proxy import anthropic, openai_chat


def _sse_events(chunks) -> list[dict]:
    out = []
    for chunk in chunks:
        for line in chunk.decode().splitlines():
            if line.startswith("data: ") and line != "data: [DONE]":
                out.append(json.loads(line[6:]))
    return out


class EventParserTests(unittest.TestCase):
    def test_text_tool_and_completion(self):
        p = EventParser()
        events = []
        for raw in [
            {"type": "response.output_text.delta", "delta": "Mer"},
            {"type": "response.output_text.delta", "delta": "haba"},
            {"type": "response.output_item.added", "item": {"type": "function_call", "id": "fc1",
                                                            "call_id": "call_1", "name": "Read"}},
            {"type": "response.function_call_arguments.delta", "item_id": "fc1", "delta": '{"pa'},
            {"type": "response.function_call_arguments.delta", "item_id": "fc1", "delta": 'th":"a"}'},
            {"type": "response.output_item.done", "item": {"type": "function_call", "id": "fc1",
                                                           "call_id": "call_1", "name": "Read"}},
            {"type": "response.completed", "response": {"id": "r1", "usage": {"input_tokens": 5}}},
        ]:
            events += p.feed(raw)
        self.assertEqual([e.text for e in events if isinstance(e, TextDelta)], ["Mer", "haba"])
        calls = [e.call for e in events if isinstance(e, ToolCallReady)]
        self.assertEqual(calls, [ToolCall("call_1", "Read", '{"path":"a"}')])
        self.assertEqual(calls[0].arguments, {"path": "a"})
        self.assertEqual(events[-1], Completed("r1", {"input_tokens": 5}, None))

    def test_incomplete_and_failure(self):
        done = EventParser().feed({"type": "response.incomplete", "response": {
            "id": "r", "incomplete_details": {"reason": "max_output_tokens"}}})
        self.assertEqual(done[0].incomplete_reason, "max_output_tokens")
        with self.assertRaises(UpstreamError):
            EventParser().feed({"type": "response.failed", "response": {"error": {"message": "x"}}})


class OpenAIChatTests(unittest.TestCase):
    def test_request_translation(self):
        req = openai_chat.to_responses({
            "model": "gpt-6-2",
            "messages": [
                {"role": "system", "content": "kısa ol"},
                {"role": "user", "content": [{"type": "text", "text": "bu ne?"},
                                             {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}}]},
                {"role": "assistant", "content": None, "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "ara", "arguments": '{"q":1}'}}]},
                {"role": "tool", "tool_call_id": "c1", "content": "sonuç"},
            ],
            "tools": [{"type": "function", "function": {"name": "ara", "description": "d",
                                                        "parameters": {"type": "object"}}}],
            "tool_choice": {"type": "function", "function": {"name": "ara"}},
            "reasoning_effort": "high",
        })
        self.assertEqual(req["model"], "gpt-6.2-sol")
        self.assertEqual(req["instructions"], "kısa ol")
        self.assertEqual(req["input"][0]["content"][1], {"type": "input_image",
                                                         "image_url": "data:image/png;base64,AA"})
        self.assertEqual(req["input"][1], {"type": "function_call", "call_id": "c1", "name": "ara",
                                           "arguments": '{"q":1}'})
        self.assertEqual(req["input"][2], {"type": "function_call_output", "call_id": "c1",
                                           "output": "sonuç"})
        self.assertEqual(req["tools"], [{"type": "function", "name": "ara", "description": "d",
                                         "parameters": {"type": "object"}}])
        self.assertEqual(req["tool_choice"], {"type": "function", "name": "ara"})
        self.assertEqual(req["reasoning"], {"effort": "high", "summary": "auto"})

    def test_completion_and_stream_with_tools(self):
        events = [TextDelta("bakıyorum"), ToolCallReady(ToolCall("c9", "ara", '{"q":2}')),
                  Completed("r", {"input_tokens": 10, "output_tokens": 3,
                                  "input_tokens_details": {"cached_tokens": 8}})]
        done = openai_chat.completion("m", events)
        choice = done["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertEqual(choice["message"]["tool_calls"][0]["function"],
                         {"name": "ara", "arguments": '{"q":2}'})
        self.assertEqual(done["usage"]["prompt_tokens_details"]["cached_tokens"], 8)

        chunks = list(openai_chat.stream("m", iter(events), include_usage=True))
        self.assertEqual(chunks[-1], b"data: [DONE]\n\n")
        data = _sse_events(chunks)
        deltas = [d["choices"][0]["delta"] for d in data if d["choices"]]
        self.assertEqual(deltas[1], {"content": "bakıyorum"})
        self.assertEqual(deltas[2]["tool_calls"][0]["id"], "c9")
        self.assertEqual(data[-2]["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(data[-1]["usage"]["total_tokens"], 13)


class AnthropicTests(unittest.TestCase):
    def test_request_translation(self):
        req = anthropic.to_responses({
            "model": "gpt-6.2-sol",
            "system": [{"type": "text", "text": "sistem"}],
            "messages": [
                {"role": "user", "content": "dosyayı oku"},
                {"role": "assistant", "content": [
                    {"type": "text", "text": "okuyorum"},
                    {"type": "tool_use", "id": "tu1", "name": "Read", "input": {"file_path": "a.png"}}]},
                {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "tu1", "content": [
                        {"type": "text", "text": "görsel"},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                     "data": "AA"}}]},
                    {"type": "text", "text": "ne görüyorsun?"}]},
            ],
            "tools": [{"name": "Read", "description": "oku", "input_schema": {"type": "object"}},
                      {"type": "web_search_20250305", "name": "web_search"}],
            "tool_choice": {"type": "any"},
        })
        items = req["input"]
        self.assertEqual(req["instructions"], "sistem")
        self.assertEqual([i["type"] for i in items],
                         ["message", "message", "function_call", "function_call_output", "message"])
        self.assertEqual(items[2]["arguments"], '{"file_path": "a.png"}')
        self.assertEqual(items[3], {"type": "function_call_output", "call_id": "tu1", "output": "görsel"})
        self.assertEqual([p["type"] for p in items[4]["content"]], ["input_image", "input_text"])
        self.assertEqual(req["tools"][1], {"type": "web_search"})
        self.assertEqual(req["tool_choice"], "required")

    def test_stream_never_opens_empty_text_block(self):
        events = [ToolCallReady(ToolCall("tu", "Bash", '{"command":"ls"}')),
                  Completed("r", {"input_tokens": 4, "output_tokens": 2})]
        data = _sse_events(anthropic.stream("m", iter(events)))
        kinds = [d["type"] for d in data]
        self.assertEqual(kinds, ["message_start", "content_block_start", "content_block_delta",
                                 "content_block_stop", "message_delta", "message_stop"])
        self.assertEqual(data[1]["content_block"]["type"], "tool_use")
        self.assertEqual(data[4]["delta"]["stop_reason"], "tool_use")

    def test_stream_text_then_tool_indices(self):
        events = [TextDelta("a"), TextDelta("b"), ToolCallReady(ToolCall("tu", "X", "{}")),
                  Completed("r", {})]
        data = _sse_events(anthropic.stream("m", iter(events)))
        starts = [d for d in data if d["type"] == "content_block_start"]
        self.assertEqual([s["index"] for s in starts], [0, 1])
        stops = [d["index"] for d in data if d["type"] == "content_block_stop"]
        self.assertEqual(stops, [0, 1])

    def test_message_cache_usage(self):
        msg = anthropic.message("m", [TextDelta("ok"), Completed("r", {
            "input_tokens": 100, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 90}})])
        self.assertEqual(msg["usage"]["input_tokens"], 10)
        self.assertEqual(msg["usage"]["cache_read_input_tokens"], 90)
        self.assertEqual(msg["stop_reason"], "end_turn")


if __name__ == "__main__":
    unittest.main()


class NormalizeTests(unittest.TestCase):
    def test_instructions_become_developer_message_and_defaults(self):
        from openmcp.codex.responses import ResponsesClient
        req = ResponsesClient._normalize({"model": "m", "instructions": "sistem", "tools": None,
                                          "input": [{"type": "message", "role": "user", "content": []}]})
        self.assertNotIn("instructions", req)
        self.assertNotIn("tools", req)
        self.assertEqual(req["input"][0]["role"], "developer")
        self.assertEqual(req["reasoning"], {"effort": "medium", "context": "all_turns"})
        self.assertEqual((req["tool_choice"], req["parallel_tool_calls"], req["store"]), ("auto", False, False))

    def test_conversation_id_is_stable_across_turns(self):
        from openmcp.codex.responses import ResponsesClient

        class Ids:
            def get(self, account):
                return "hesap"
        client = ResponsesClient.__new__(ResponsesClient)
        client._session_ids = Ids()
        from collections import OrderedDict
        import threading
        client._conversations, client._lock = OrderedDict(), threading.Lock()

        def msg(role, text):
            return {"type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}
        dev = msg("developer", "sistem")
        turn1 = {"model": "m", "input": [dev, msg("user", "a")]}
        turn2 = {"model": "m", "input": [dev, msg("user", "a"), msg("assistant", "b"), msg("user", "c")]}
        other = {"model": "m", "input": [dev, msg("user", "başka")]}
        first = client._conversation_id(turn1, None)
        self.assertEqual(first, client._conversation_id(turn2, None))
        self.assertNotEqual(first, client._conversation_id(other, None))
        self.assertEqual(first[14], "7")  # UUIDv7


class DeltaTests(unittest.TestCase):
    def test_only_new_items_after_echoed_output(self):
        from openmcp.codex.responses import _delta
        dev = {"type": "message", "role": "developer", "content": []}
        user = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "a"}]}
        call = {"type": "function_call", "call_id": "c", "name": "f", "arguments": "{}"}
        out = {"type": "function_call_output", "call_id": "c", "output": "x"}
        self.assertEqual(_delta([dev, user], [dev, user, call, out]), [out])
        self.assertIsNone(_delta([dev, user], [dev, user, call]))           # yeni öğe yok
        self.assertIsNone(_delta([dev, user], [dev, out]))                  # geçmiş değişmiş
