"""`x-oai-attestation` üreticisinin kayda ve Rust birim testlerine karşı doğruluğu.

Gerçek örnek: mitm kaydındaki 7 Windows attestation'ı da aynı yapıyı taşır
(`error_code=1`, `bundle_id`, iç `f`). Burada tam baytlar yeniden üretilir.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from openmcp.codex.attestation import (
    AttestationStrategy,
    S_MALFORMED_RESPONSE,
    S_OK,
    S_REQUEST_CANCELED,
    S_REQUEST_FAILED,
    S_TIMEOUT,
    Signals,
    encode_payload,
    encode_signals,
    envelope,
    header_value_from_client_payload,
)

# Kayıttan alınmış gerçek başlık değeri (session-4, Windows, tr/Europe-Istanbul).
CAPTURED_HEADER = (
    '{"v":1,"s":0,"t":"v1.o2plcnJvcl9jb2RlAWlidW5kbGVfaWRwY29tLm9wZW5haS5jb2Rl'
    "eGFmWEqnAAEBgWJ0cgJidHIDb0V1cm9wZS9Jc3RhbmJ1bAQZCFYFAQZ4JDNjZGRhOGVkLWYx"
    'YTYtNDQwZS04OTU1LWQ0ZTE1ZTEyNDM2MA"}'
)

CAPTURED_SIGNALS = Signals(
    preferred_languages=("tr",),
    locale="tr",
    timezone="Europe/Istanbul",
    screen_size_sum=0x0856,   # 2134
    screen_scale=1,
    app_session_id="3cdda8ed-f1a6-440e-8955-d4e15e124360",
)


class EncodingTests(unittest.TestCase):
    def test_macos_arm64_header_reports_native_unsupported(self):
        with patch("openmcp.codex.attestation.build_signals", return_value=CAPTURED_SIGNALS):
            strategy = AttestationStrategy(app_session_id=CAPTURED_SIGNALS.app_session_id,
                                           platform="darwin", arch="arm64")
        expected = envelope(S_OK, encode_payload(error_code=3, signals=CAPTURED_SIGNALS))
        self.assertEqual(strategy.header(chatgpt_auth=True), expected)

    def test_inner_payload_matches_capture_byte_for_byte(self):
        payload = encode_payload(error_code=1, signals=CAPTURED_SIGNALS)
        expected = CAPTURED_HEADER.split('"t":"', 1)[1].rstrip('"}')
        self.assertEqual(payload, expected)

    def test_full_envelope_matches_capture(self):
        payload = encode_payload(error_code=1, signals=CAPTURED_SIGNALS)
        self.assertEqual(envelope(S_OK, payload), CAPTURED_HEADER)

    def test_signals_cbor_map_shape(self):
        # map(7) + [uint key, value] ... ; ilk bayt 0xa7 (7 alanlı map)
        body = encode_signals(CAPTURED_SIGNALS)
        self.assertEqual(body[0], 0xA7)
        self.assertEqual(len(body), len(encode_signals(CAPTURED_SIGNALS)))

    def test_rust_envelope_status_codes_have_no_token(self):
        # Rust birim testlerinden birebir (attestation.rs).
        self.assertEqual(envelope(S_TIMEOUT), '{"v":1,"s":1}')
        self.assertEqual(envelope(S_REQUEST_FAILED), '{"v":1,"s":2}')
        self.assertEqual(envelope(S_REQUEST_CANCELED), '{"v":1,"s":3}')
        self.assertEqual(envelope(S_MALFORMED_RESPONSE), '{"v":1,"s":4}')

    def test_rust_ok_envelope_wraps_opaque_payload(self):
        # attestation.rs::app_server_attestation_header_value_wraps_opaque_client_payloads
        self.assertEqual(
            header_value_from_client_payload("v1.opaque-client-payload"),
            '{"v":1,"s":0,"t":"v1.opaque-client-payload"}',
        )

    def test_token_branch_vs_error_branch_are_exclusive(self):
        with self.assertRaises(ValueError):
            encode_payload()
        with self.assertRaises(ValueError):
            encode_payload(error_code=1, token="x")

    def test_token_branch_encodes_token_field(self):
        payload = encode_payload(token="abc123", signals=CAPTURED_SIGNALS)
        self.assertTrue(payload.startswith("v1."))
        # "token" anahtarı CBOR'da metin olarak bulunmalı
        import base64
        raw = base64.urlsafe_b64decode(payload[3:] + "=" * (-len(payload[3:]) % 4))
        self.assertIn(b"token", raw)
        self.assertIn(b"abc123", raw)


if __name__ == "__main__":
    unittest.main()
