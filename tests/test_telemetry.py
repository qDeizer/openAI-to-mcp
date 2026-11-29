"""Telemetri üreticilerinin kayıttaki gerçek isteklerle şekil uyumu."""
from __future__ import annotations

import json
import unittest
from unittest.mock import Mock, patch

from openmcp.codex import telemetry


class AnalyticsShapeTests(unittest.TestCase):
    def test_thread_initialized_matches_captured_keys(self):
        # Kayıttaki codex_thread_initialized event_params anahtar kümesi (13 alan).
        captured = {"thread_id", "session_id", "app_server_client", "runtime", "model",
                    "ephemeral", "is_worktree", "thread_source", "initialization_mode",
                    "subagent_source", "parent_thread_id", "forked_from_thread_id", "created_at"}
        ev = telemetry.thread_initialized_event(thread_id="t", model="gpt-6.2-sol")
        self.assertEqual(set(ev["event_params"]), captured)
        self.assertEqual(ev["event_type"], "codex_thread_initialized")
        self.assertEqual(ev["event_params"]["app_server_client"]["client_name"], "Codex Desktop")

    def test_turn_event_matches_captured_key_count(self):
        # Kayıttaki codex_turn_event event_params 77 alan taşıyor.
        ev = telemetry.turn_event(thread_id="t", turn_id="u", model="m")
        self.assertEqual(ev["event_type"], "codex_turn_event")
        self.assertEqual(len(ev["event_params"]), 77)
        # Kritik yol ölçülmediğinde null (sıfır değil).
        self.assertEqual(ev["event_params"]["critical_path_status"], "disabled")
        self.assertIsNone(ev["event_params"]["critical_path_duration_ms"])

    def test_turn_event_token_math(self):
        ev = telemetry.turn_event(thread_id="t", turn_id="u", model="m",
                                  input_tokens=100, output_tokens=10,
                                  reasoning_output_tokens=2)
        p = ev["event_params"]
        self.assertEqual(p["input_tokens"], 100)
        self.assertEqual(p["output_tokens"], 10)
        self.assertEqual(p["total_tokens"], 112)

    def test_analytics_body_is_single_events_array(self):
        body = json.loads(telemetry.analytics_body([telemetry.thread_initialized_event(
            thread_id="t", model="m")]))
        self.assertEqual(list(body), ["events"])
        self.assertEqual(len(body["events"]), 1)

    def test_analytics_headers_bearer_and_account(self):
        h = dict(telemetry.analytics_headers("tok", "acc"))
        self.assertEqual(h["authorization"], "Bearer tok")
        self.assertEqual(h["chatgpt-account-id"], "acc")
        self.assertEqual(h["content-type"], "application/json")


class CesShapeTests(unittest.TestCase):
    def test_ces_body_is_ndjson_lines(self):
        body = telemetry.ces_body("sid-1", telemetry.ces_default_startup_lines("sid-1"))
        lines = body.decode().strip().split("\n")
        self.assertEqual(len(lines), 2)
        for line in lines:
            obj = json.loads(line)
            self.assertEqual(obj["codex.app_session_id"], "sid-1")
            self.assertEqual(obj["source"], "codex-desktop")
            self.assertEqual(obj["service"], "codex-desktop")
            self.assertEqual(obj["env"], "prod")
            self.assertIn("date", obj)

    def test_ces_intake_url_carries_forwarded_request_id(self):
        url = telemetry.CES_INTAKE_URL.format(request_id="abc")
        self.assertIn("ddforward=", url)
        self.assertIn("abc", url)
        # sabit önek doğru mu?
        self.assertTrue(url.startswith("https://chat.openai.com/ces/v1/telemetry/intake?"))


class OtlpShapeTests(unittest.TestCase):
    def test_otlp_body_resource_and_scope(self):
        body = json.loads(telemetry.otlp_body([telemetry.otlp_counter("codex.process.start", value=1)]))
        rm = body["resourceMetrics"][0]
        attrs = {a["key"]: a["value"].get("stringValue") for a in rm["resource"]["attributes"]}
        self.assertEqual(attrs["service.name"], "codex-app-server")
        self.assertEqual(attrs["telemetry.sdk.language"], "rust")
        metric = rm["scopeMetrics"][0]["metrics"][0]
        self.assertEqual(metric["name"], "codex.process.start")
        self.assertEqual(metric["sum"]["dataPoints"][0]["asInt"], "1")
        self.assertTrue(metric["sum"]["isMonotonic"])

    def test_otlp_headers_use_statsig_key(self):
        h = dict(telemetry.otlp_headers())
        self.assertEqual(h["statsig-api-key"], telemetry.STATSIG_API_KEY)
        self.assertEqual(h["content-type"], "application/json")

    def test_histogram_point_fields(self):
        body = json.loads(telemetry.otlp_body([telemetry.otlp_histogram(
            "codex.turn.duration", value=12.5)]))
        dp = body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][0]["histogram"]["dataPoints"][0]
        self.assertEqual(dp["count"], "1")
        self.assertEqual(dp["sum"], 12.5)
        self.assertEqual(dp["min"], 12.5)


class TrackerEmissionTests(unittest.TestCase):
    def test_turn_finished_normalizes_malformed_usage(self):
        from openmcp.codex.tracker import TelemetryTracker

        tracker = TelemetryTracker(Mock(), "sid")
        cases = (
            ({"input_tokens": None, "output_tokens_details": None}, (0, 0, 0, 0)),
            ({"input_tokens": "invalid", "input_tokens_details": [1],
              "output_tokens": 7, "output_tokens_details": {"reasoning_tokens": {}}}, (0, 0, 7, 0)),
            ([1], (0, 0, 0, 0)),
            ({"input_tokens": "10", "cached_input_tokens": 4, "output_tokens": 7,
              "input_tokens_details": {"cached_tokens": 2},
              "output_tokens_details": {"reasoning_tokens": 3}}, (10, 4, 7, 3)),
        )
        fields = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
        for usage, expected in cases:
            with (self.subTest(usage=usage), patch.object(tracker, "_spawn", lambda run: run()),
                  patch.object(tracker, "_send_analytics"), patch.object(tracker, "_send_ces"),
                  patch.object(tracker, "_send_turn_metrics") as metrics):
                tracker.turn_finished(thread_id="th", turn_id="tu", model="m", usage=usage)
                counts = metrics.call_args.kwargs
                self.assertEqual(tuple(counts[field] for field in fields), expected)

    def test_turn_emits_all_three_flows(self):
        """Bir tur tamamlandığında analytics + OTLP + CES akışlarının üçü de gider."""
        from openmcp.auth import Credentials
        from openmcp.codex.tracker import TelemetryTracker
        import openmcp.codex.tracker as trk

        calls = []
        original = trk.http.request
        trk.http.request = lambda method, url, *a, **k: (calls.append(url),
                                                        type("R", (), {"status": 202, "body": b""})())[1]

        class _Auth:
            def credentials(self, *a, **k):
                return Credentials(access_token="t", account_id="a")

        try:
            tracker = TelemetryTracker(_Auth(), "sid", enabled=True)
            tracker.startup()
            tracker.thread_open("th", "gpt-6.2-sol")
            tracker.turn_finished(thread_id="th", turn_id="tu", model="gpt-6.2-sol",
                                  usage={"input_tokens": 1}, duration_ms=5)
            for _ in range(50):
                if len(calls) >= 4:
                    break
                import time
                time.sleep(0.02)
        finally:
            trk.http.request = original

        endpoints = [u.split("?")[0] for u in calls]
        self.assertTrue(any("analytics-events" in e for e in endpoints))
        self.assertTrue(any("otlp" in e for e in endpoints))
        self.assertTrue(any("ces/v1/telemetry" in e for e in endpoints))

    def test_telemetry_failure_is_swallowed(self):
        """Gönderim hata verse bile istisna sızmaz (sohbet başarısını etkilemez)."""
        from openmcp.auth import Credentials
        from openmcp.codex.tracker import TelemetryTracker
        import openmcp.codex.tracker as trk

        original = trk.http.request
        trk.http.request = lambda *a, **k: (_ for _ in ()).throw(OSError("ağ yok"))

        class _Auth:
            def credentials(self, *a, **k):
                return Credentials(access_token="t")

        try:
            tracker = TelemetryTracker(_Auth(), "sid", enabled=True)
            tracker.startup()
            tracker.turn_finished(thread_id="th", turn_id="tu", model="m")
            import time
            time.sleep(0.3)   # daemon iş parçacıkları hatayı yutar
        finally:
            trk.http.request = original


if __name__ == "__main__":
    unittest.main()
