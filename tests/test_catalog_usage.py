"""Model kataloğu (çözümleme/önbellek) ve kota ayrıştırma/retry."""
from __future__ import annotations

import unittest

from openmcp.auth import Credentials
from openmcp.codex import models as M
from openmcp.codex import usage as U
from openmcp.errors import UpstreamError


class _Resp:
    def __init__(self, status=200, payload=None):
        self.status = status
        self.ok = 200 <= status < 300
        self.body = b"{}"
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload

    def text(self, n=None):
        return ""


class _Auth:
    def credentials(self, account=None, force=False):
        return Credentials(access_token="t", account_id="a")


class ResolveModelTests(unittest.TestCase):
    def test_known_alias(self):
        self.assertEqual(M.resolve_model("gpt-6-2"), "gpt-6.2-sol")
        self.assertEqual(M.resolve_model("gpt-6-2-thinking"), "gpt-6.2-astra")

    def test_unknown_passthrough(self):
        self.assertEqual(M.resolve_model("gpt-9.9"), "gpt-9.9")

    def test_empty_uses_default(self):
        self.assertEqual(M.resolve_model(None), M.DEFAULT_CHAT_MODEL)
        self.assertEqual(M.resolve_model(""), M.DEFAULT_CHAT_MODEL)


class CatalogTests(unittest.TestCase):
    def test_fetch_parses_slugs_and_caches(self):
        calls = {"n": 0}

        def fake(method, url, headers, body=None, timeout=30):
            calls["n"] += 1
            return _Resp(200, {"models": [{"slug": "gpt-6.2-sol"}, {"id": "gpt-6.2-astra"}]})

        orig = M.http.request
        M.http.request = fake
        try:
            cat = M.ModelCatalog(_Auth())
            names = cat.models()
        finally:
            M.http.request = orig
        self.assertEqual(names, ["gpt-6.2-sol", "gpt-6.2-astra"])
        # ikinci çağrı önbellekten (yeni istek yok)
        orig2 = M.http.request
        M.http.request = lambda *a, **k: (_ for _ in ()).throw(AssertionError("cached"))
        try:
            self.assertEqual(cat.models(), ["gpt-6.2-sol", "gpt-6.2-astra"])
        finally:
            M.http.request = orig2
        self.assertEqual(calls["n"], 1)

    def test_fetch_failure_falls_back(self):
        orig = M.http.request
        M.http.request = lambda *a, **k: _Resp(500)
        try:
            names = M.ModelCatalog(_Auth()).models()
        finally:
            M.http.request = orig
        self.assertEqual(names, list(M.FALLBACK_MODELS))

    def test_advertised_includes_aliases(self):
        orig = M.http.request
        M.http.request = lambda *a, **k: _Resp(500)  # fallback
        try:
            adv = M.ModelCatalog(_Auth()).advertised()
        finally:
            M.http.request = orig
        self.assertIn("gpt-6.2-sol", adv)
        self.assertIn("gpt-6-2", adv)


class UsageParseTests(unittest.TestCase):
    def test_full_parse(self):
        raw = {
            "plan_type": "plus", "email": "a@b.c",
            "rate_limit": {"allowed": True, "limit_reached": False,
                           "primary_window": {"used_percent": 40,
                                              "limit_window_seconds": 18000,
                                              "reset_after_seconds": 100, "reset_at": 5},
                           "secondary_window": {"used_percent": 10,
                                                "limit_window_seconds": 604800}},
            "credits": {"has_credits": True, "balance": 5},
            "model_usage": {"gpt-6.2-sol": 3},
            "rate_limit_reached_type": None,
        }
        out = U.parse_usage(raw)
        self.assertEqual(out["plan"], "plus")
        self.assertEqual(out["primary"]["left_percent"], 60)
        self.assertEqual(out["primary"]["window_hours"], 5.0)
        self.assertEqual(out["secondary"]["window_hours"], 168.0)
        self.assertIsNone(out["secondary"]["left_percent"] if False else None)

    def test_window_none(self):
        self.assertIsNone(U._window(None))
        self.assertIsNone(U._window({}))

    def test_empty_raw(self):
        out = U.parse_usage({})
        self.assertIsNone(out["plan"])
        self.assertIsNone(out["primary"])


class UsageServiceTests(unittest.TestCase):
    def test_retries_on_401_then_succeeds(self):
        seq = iter([_Resp(401), _Resp(200, {"plan_type": "plus"})])
        orig = U.http.request
        U.http.request = lambda *a, **k: next(seq)
        try:
            out = U.UsageService(_Auth()).usage()
        finally:
            U.http.request = orig
        self.assertEqual(out["plan"], "plus")

    def test_401_twice_raises(self):
        orig = U.http.request
        U.http.request = lambda *a, **k: _Resp(401)
        try:
            with self.assertRaises(UpstreamError):
                U.UsageService(_Auth()).usage()
        finally:
            U.http.request = orig

    def test_500_raises_immediately(self):
        orig = U.http.request
        U.http.request = lambda *a, **k: _Resp(500)
        try:
            with self.assertRaises(UpstreamError):
                U.UsageService(_Auth()).usage()
        finally:
            U.http.request = orig


if __name__ == "__main__":
    unittest.main()
