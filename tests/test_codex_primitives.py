"""Yeni ayrıştırılmış modüller: conversation_parse / conversation_request / proof_of_work."""
from __future__ import annotations

import unittest

from openmcp.codex.conversation_parse import parse_conversation_stream
from openmcp.codex.conversation_request import ConversationRequest
from openmcp.codex import proof_of_work as pow


class ParseTests(unittest.TestCase):
    def test_final_assistant_text_and_ids(self):
        body = (
            'data: {"conversation_id":"c1","message":{"author":{"role":"assistant"},'
            '"content":{"parts":["taslak"]},"status":"in_progress"}}\n\n'
            'data: {"conversation_id":"c1","message":{"author":{"role":"assistant"},'
            '"content":{"parts":["Merhaba"]},"status":"finished_successfully"}}\n\n'
            'data: [DONE]\n\n'
        )
        r = parse_conversation_stream(body)
        self.assertEqual(r.text, "Merhaba")
        self.assertEqual(r.conversation_id, "c1")

    def test_bytes_input(self):
        r = parse_conversation_stream(b'data: {"message":{"author":{"role":"assistant"},'
                                      b'"content":{"parts":["x"]},"status":"finished_successfully"}}\n')
        self.assertEqual(r.text, "x")

    def test_ignores_non_data_lines(self):
        self.assertEqual(parse_conversation_stream("event: ping\n\n").text, "")


class RequestTests(unittest.TestCase):
    def test_payload_is_minimal_and_correct(self):
        req = ConversationRequest(prompt="selam", model="auto")
        p = req.payload()
        self.assertEqual(p["action"], "next")
        self.assertEqual(p["parent_message_id"], "client-created-root")
        self.assertEqual(p["model"], "auto")
        self.assertEqual(p["messages"][0]["content"]["parts"], ["selam"])
        # Yasaklı alanlar eklenmemiş olmalı (403/500 tetikliyorlardı)
        self.assertNotIn("conversation_mode", p)
        self.assertNotIn("client_contextual_info", p)

    def test_unique_message_ids(self):
        self.assertNotEqual(ConversationRequest("a").message()["id"],
                            ConversationRequest("a").message()["id"])


class ProofOfWorkTests(unittest.TestCase):
    def test_solution_shape_and_prefix(self):
        sol = pow.solve({"seed": "0.21924811777753617", "difficulty": "07a120"})
        self.assertIsNotNone(sol)
        self.assertTrue(sol.startswith("gAAAAAB"))
        self.assertTrue(sol.endswith("~S"))
        body = sol[len("gAAAAAB"):-2]
        self.assertLessEqual(pow.fnv1a(f"0.21924811777753617{body}")[:6], "07a120")

    def test_missing_seed_returns_none(self):
        self.assertIsNone(pow.solve({"difficulty": "07a120"}))
        self.assertIsNone(pow.solve({"seed": "0.1"}))

    def test_prepare_token_prefix(self):
        self.assertTrue(pow.prepare_token().startswith("gAAAAAC"))


if __name__ == "__main__":
    unittest.main()
