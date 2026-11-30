"""API ↔ MCP özellik eşitliği: her yetenek iki arayüzde de kayıtlı olmalı.

Yeni bir yetenek bir tarafa eklenip diğerine eklenmezse bu test kırılır.
"""
from __future__ import annotations

import re
import unittest

from openmcp.container import Container
from openmcp.mcp.server import build as build_mcp
from openmcp.server import build
from tests.test_services import TempSettings

# yetenek: (API rotaları "YÖNTEM /yol", MCP araçları)
CAPABILITIES = {
    "sohbet (görsel, dosya, araç, effort, sınır, şema, web)": (
        ["POST /v1/chat/completions", "POST /v1/responses", "POST /v1/messages"], ["chat"]),
    "token sayımı": (["POST /v1/messages/count_tokens"], ["count_tokens"]),
    "modeller ve yetenekler": (["GET /v1/models", "GET /v1/models/info", "GET /v1/models/{id}"], ["models"]),
    "model ayarları": (["GET /v1/models/{id}/settings", "PUT /v1/models/{id}/settings",
                        "DELETE /v1/models/{id}/settings"], ["model_settings"]),
    "web araması": (["POST /v1/search"], ["web_search"]),
    "derin araştırma": (["POST /v1/research"], ["research"]),
    "görsel üretme": (["POST /v1/images/generations"], ["generate_image"]),
    "görsel düzenleme": (["POST /v1/images/edits"], ["edit_image"]),
    "GIF animasyon": (["POST /v1/images/animations"], ["animate_image"]),
    "galeri listesi": (["GET /v1/images"], ["list_gallery"]),
    "galeri görseli": (["GET /v1/images/{name}"], ["get_image"]),
    "galeri silme": (["DELETE /v1/images/{name}"], ["delete_image"]),
    "TTS": (["POST /v1/audio/speech"], ["speak"]),
    "STT": (["POST /v1/audio/transcriptions"], ["listen"]),
    "STT çeviri": (["POST /v1/audio/translations"], ["listen"]),
    "ses listesi": (["GET /v1/audio/voices"], ["voices"]),
    "realtime tek tur": (["POST /v1/realtime/turn"], ["realtime"]),
    "realtime kalıcı oturum": (["WS /v1/realtime"], ["realtime_open", "realtime_send", "realtime_close"]),
    "canlı ses oturumu (WebRTC)": (["POST /v1/realtime/calls", "POST /v1/live/sessions"], ["voice_session"]),
    "çağrı kapatma": (["POST /v1/realtime/calls/{call_id}/{action}"], ["voice_hangup"]),
    "sesli devretme": (["POST /v1/voice/delegate"], ["voice_delegate"]),
    "kalan kullanım": (["GET /v1/usage", "GET /v1/key/status"], ["usage"]),
    "Codex ajanı": (["POST /v1/agent"], ["agent"]),
    "hesaplar": (["GET /v1/accounts"], ["account_status"]),
    "hesap etkinleştir/yenile": (["POST /v1/accounts/{id}/{action}"], ["use_account", "refresh_account"]),
    "hesap içe aktar": (["POST /v1/accounts/import"], ["import_account"]),
    "hesap sil": (["DELETE /v1/accounts/{id}"], ["remove_account"]),
    "OAuth girişi": (["POST /v1/accounts/login", "GET /v1/accounts/login/{state}"], ["login", "login_status"]),
}


class ParityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempSettings()
        settings = self.tmp.__enter__()
        container = Container(settings)
        api = build(container)._api
        self.routes = {f"{m} {r.pattern.strip('^$')}" for m, r, _ in api._routes}
        self.routes |= {f"WS {r.pattern.strip('^$')}" for r, _ in api._sockets}
        self.tools = set(build_mcp(container)._tools)

    def tearDown(self):
        self.tmp.__exit__(None, None, None)

    @staticmethod
    def _pattern(route: str) -> str:
        method, path = route.split(" ", 1)
        return f"{method} " + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", path)

    def test_every_capability_has_api_route_and_mcp_tool(self):
        for name, (routes, tools) in CAPABILITIES.items():
            with self.subTest(capability=name):
                for route in routes:
                    self.assertIn(self._pattern(route), self.routes, f"API eksik: {route}")
                for tool in tools:
                    self.assertIn(tool, self.tools, f"MCP eksik: {tool}")

    def test_every_mcp_tool_is_mapped(self):
        mapped = {t for _, tools in CAPABILITIES.values() for t in tools}
        self.assertEqual(self.tools - mapped, set(), "eşleştirilmemiş MCP aracı")


if __name__ == "__main__":
    unittest.main()
