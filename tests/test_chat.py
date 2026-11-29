"""ChatService: istek kurma, geçmiş taşıma, research akışı, doğrulama."""
from __future__ import annotations

import unittest

from openmcp.codex.chat import ChatService, message
from openmcp.codex.responses import ChatResult
from openmcp.errors import InvalidInput


class _FakeResponses:
    def __init__(self, result=None):
        self.calls = []
        self._result = result or ChatResult(text="yanit", response_id="r1",
                                            usage={"input_tokens": 1}, transport="sse")

    def complete(self, request, *, account=None, transport="auto", timeout=300, on_delta=None):
        self.calls.append({"request": request, "account": account,
                           "transport": transport, "timeout": timeout})
        if on_delta:
            on_delta(self._result.text)
        return self._result


class MessageTests(unittest.TestCase):
    def test_user_and_assistant_part_types(self):
        self.assertEqual(message("x")["content"][0]["type"], "input_text")
        self.assertEqual(message("x", "assistant")["content"][0]["type"], "output_text")


class ChatTests(unittest.TestCase):
    def test_empty_prompt_rejected(self):
        with self.assertRaises(InvalidInput):
            ChatService(_FakeResponses()).chat("   ")

    def test_builds_request_and_history(self):
        fake = _FakeResponses()
        svc = ChatService(fake)
        out = svc.chat("merhaba", system="SYS", effort="low",
                       history=[{"role": "user", "text": "once"},
                                {"role": "assistant", "text": "cevap"}])
        req = fake.calls[0]["request"]
        self.assertEqual(req["instructions"], "SYS")
        self.assertEqual(req["reasoning"], {"effort": "low"})
        # geçmiş + yeni mesaj = 3 input
        self.assertEqual(len(req["input"]), 3)
        self.assertEqual(req["input"][1]["role"], "assistant")
        # dönen history büyür
        self.assertEqual(out["history"][-2:], [{"role": "user", "text": "merhaba"},
                                               {"role": "assistant", "text": "yanit"}])

    def test_no_effort_means_no_reasoning(self):
        fake = _FakeResponses()
        ChatService(fake).chat("x")
        self.assertIsNone(fake.calls[0]["request"]["reasoning"])

    def test_on_delta_forwarded(self):
        seen = []
        ChatService(_FakeResponses()).chat("x", on_delta=seen.append)
        self.assertEqual(seen, ["yanit"])


class ResearchTests(unittest.TestCase):
    def test_invalid_depth(self):
        with self.assertRaises(InvalidInput):
            ChatService(_FakeResponses()).research("q", depth="medium")

    def test_deep_uses_high_effort_and_web_search(self):
        fake = _FakeResponses(result=ChatResult(
            text="kaynak https://a.com ve https://b.org", response_id="r"))
        out = ChatService(fake).research("konu", depth="deep")
        req = fake.calls[0]["request"]
        self.assertEqual(req["reasoning"], {"effort": "high"})
        self.assertEqual(req["tools"], [{"type": "web_search"}])
        self.assertEqual(out["sources"], ["https://a.com", "https://b.org"])
        self.assertEqual(out["source_count"], 2)

    def test_quick_uses_medium(self):
        fake = _FakeResponses()
        ChatService(fake).research("konu", depth="quick")
        self.assertEqual(fake.calls[0]["request"]["reasoning"], {"effort": "medium"})


if __name__ == "__main__":
    unittest.main()
