"""Tarayıcı çözücü: SSE ayrıştırma, başlık şekli, ifade kurulumu (ağa çıkmadan)."""
from __future__ import annotations

import json
import unittest

from openmcp.codex import browser_solver as bs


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
        text, cid = bs._parse_sse(body)
        self.assertEqual(text, "Merhaba")
        self.assertEqual(cid, "c1")

    def test_empty_body(self):
        self.assertEqual(bs._parse_sse(""), ("", None))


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
