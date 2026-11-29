"""EventParser: metin deltası, araç çağrısı birikimi, terminal/hata olayları."""
from __future__ import annotations

import unittest

from openmcp.codex.events import Completed, EventParser, TextDelta, ToolCall, ToolCallReady
from openmcp.errors import UpstreamError


class TextTests(unittest.TestCase):
    def test_delta(self):
        events = EventParser().feed({"type": "response.output_text.delta", "delta": "Mer"})
        self.assertEqual(events, [TextDelta("Mer")])

    def test_empty_delta_ignored(self):
        self.assertEqual(EventParser().feed({"type": "response.output_text.delta", "delta": ""}), [])

    def test_unknown_event_ignored(self):
        self.assertEqual(EventParser().feed({"type": "response.in_progress"}), [])


class ToolCallTests(unittest.TestCase):
    def test_accumulates_deltas_and_emits_on_done(self):
        p = EventParser()
        self.assertEqual(p.feed({"type": "response.output_item.added",
                                 "item": {"type": "function_call", "id": "s1",
                                          "call_id": "c1", "name": "exec"}}), [])
        p.feed({"type": "response.function_call_arguments.delta", "item_id": "s1",
                "delta": '{"cmd":'})
        p.feed({"type": "response.function_call_arguments.delta", "item_id": "s1",
                "delta": ' "ls"}'})
        events = p.feed({"type": "response.output_item.done",
                         "item": {"type": "function_call", "id": "s1", "call_id": "c1",
                                  "name": "exec"}})
        self.assertEqual(len(events), 1)
        ready = events[0]
        self.assertIsInstance(ready, ToolCallReady)
        self.assertEqual(ready.call.name, "exec")
        self.assertEqual(ready.call.arguments, {"cmd": "ls"})

    def test_full_arguments_in_done_item(self):
        p = EventParser()
        events = p.feed({"type": "response.output_item.done",
                         "item": {"type": "function_call", "id": "s", "call_id": "c",
                                  "name": "f", "arguments": '{"x":1}'}})
        self.assertEqual(events[0].call.arguments, {"x": 1})

    def test_invalid_json_arguments_preserved_raw(self):
        call = ToolCall("c", "f", "{not json")
        self.assertEqual(call.arguments, {"_raw": "{not json"})

    def test_non_dict_json_becomes_value(self):
        self.assertEqual(ToolCall("c", "f", "[1,2]").arguments, {"value": [1, 2]})

    def test_empty_arguments(self):
        self.assertEqual(ToolCall("c", "f", "").arguments, {})


class TerminalTests(unittest.TestCase):
    def test_completed_emits_pending_and_completion(self):
        p = EventParser()
        p.feed({"type": "response.output_item.added",
                "item": {"type": "function_call", "id": "s", "call_id": "c", "name": "f"}})
        events = p.feed({"type": "response.completed",
                         "response": {"id": "r1", "usage": {"input_tokens": 5}}})
        self.assertTrue(any(isinstance(e, ToolCallReady) for e in events))
        done = [e for e in events if isinstance(e, Completed)][0]
        self.assertEqual(done.response_id, "r1")
        self.assertEqual(done.usage, {"input_tokens": 5})

    def test_incomplete_reason(self):
        p = EventParser()
        events = p.feed({"type": "response.incomplete",
                         "response": {"id": "r2", "incomplete_details": {"reason": "max_output_tokens"}}})
        self.assertEqual(events[-1].incomplete_reason, "max_output_tokens")

    def test_error_raises(self):
        with self.assertRaises(UpstreamError):
            EventParser().feed({"type": "error", "error": {"message": "boom"}})

    def test_response_failed_raises(self):
        with self.assertRaises(UpstreamError):
            EventParser().feed({"type": "response.failed",
                                "response": {"error": {"message": "nope"}}})


if __name__ == "__main__":
    unittest.main()
