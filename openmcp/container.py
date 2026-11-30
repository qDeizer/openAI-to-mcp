"""Kompozisyon kökü: bütün servisler burada bir kez kurulur ve bağımlılıkları enjekte edilir.

Arayüzler (MCP, web, proxy, CLI) servisleri yalnızca bu kapsayıcıdan alır;
hiçbir modül başka bir modülün nesnesini kendisi kurmaz.
"""
from __future__ import annotations

from functools import cached_property
from typing import TYPE_CHECKING

from openmcp.audio.realtime import RealtimeAudio
from openmcp.auth import AccountStore, AuthService, DeviceStore, LoginManager
from openmcp.codex.chat import ChatService
from openmcp.codex.cli import CodexAgent
from openmcp.codex.environment import CodexEnvironment, SessionIds
from openmcp.codex.model_settings import ModelSettings
from openmcp.codex.models import ModelCatalog
from openmcp.codex.responses import ResponsesClient
from openmcp.codex.tracker import TelemetryTracker
from openmcp.codex.usage import UsageService
from openmcp.config import Settings
from openmcp.images.client import ImageClient
from openmcp.images.gallery import Gallery
from openmcp.images.service import ImageService
from openmcp.realtime.live import VoiceSessions
from openmcp.realtime.relay import RealtimeRelay
from openmcp.realtime.sideband import SidebandAgent
from openmcp.realtime.sessions import RealtimeSessions
from openmcp.realtime.turn import RealtimeTurn
from openmcp.realtime.upstream import RealtimeUpstream
from openmcp.voice.delegation import DelegationRunner

if TYPE_CHECKING:
    from openmcp.codex.webview import WebviewChat, WebviewClient


class Container:
    def __init__(self, settings: Settings | None = None, *, allow_local_paths: bool = False):
        self.settings = settings or Settings.from_env()
        self._allow_local_paths = allow_local_paths

    @property
    def allows_local_paths(self) -> bool:
        """Yerel dosya yolu kabulü (yalnız stdio MCP/CLI; HTTP sunucusunda kapalı)."""
        return self._allow_local_paths

    # ------------------------------------------------------------------ kimlik
    @cached_property
    def device(self) -> DeviceStore:
        s = self.settings
        return DeviceStore.from_env(s.data_dir, installation_id_file=s.installation_id_file)

    @cached_property
    def auth(self) -> AuthService:
        s = self.settings
        return AuthService(AccountStore(s.account_store, s.codex_auth, s.codex_cookies),
                           device=self.device)

    @cached_property
    def login(self) -> LoginManager:
        return LoginManager(self.auth)

    # ------------------------------------------------------------------ codex
    @cached_property
    def environment(self) -> CodexEnvironment:
        return CodexEnvironment(self.settings)

    @cached_property
    def webview(self) -> "WebviewClient":
        from openmcp.codex.webview import WebviewClient
        return WebviewClient(self.device.load())

    @cached_property
    def webview_chat(self) -> "WebviewChat":
        from openmcp.codex.webview import WebviewChat

        def fallback(prompt: str, *, model: str, account, system):
            result = self.chat.chat(prompt, model=model if model != "auto" else "gpt-6.2-sol",
                                    account=account, system=system)
            return {"status": 200, "ok": True, "text": result.get("text", ""),
                    "model": result.get("model"), "usage": result.get("usage")}

        return WebviewChat(self.auth, self.webview, fallback=fallback)

    @cached_property
    def probe(self) -> "object":
        from openmcp.codex.probe import Probe
        return Probe(self.auth, self.webview,
                     results_path=self.settings.data_dir / "probe_results.jsonl")

    @cached_property
    def telemetry(self) -> TelemetryTracker:
        return TelemetryTracker(self.auth, self.environment.app_session_id(),
                                webview=self.webview)

    @cached_property
    def responses(self) -> ResponsesClient:
        return ResponsesClient(self.auth, self.environment,
                               SessionIds(self.settings.session_ids), telemetry=self.telemetry,
                               policy=self.model_settings.apply)

    @cached_property
    def chat(self) -> ChatService:
        return ChatService(self.responses)

    @cached_property
    def models(self) -> ModelCatalog:
        return ModelCatalog(self.auth)

    @cached_property
    def model_settings(self) -> ModelSettings:
        return ModelSettings(self.models, self.settings.data_dir / "model_settings.json")

    @cached_property
    def usage(self) -> UsageService:
        return UsageService(self.auth)

    @cached_property
    def agent(self) -> CodexAgent:
        return CodexAgent(self.settings)

    # ------------------------------------------------------------------ medya
    @cached_property
    def gallery(self) -> Gallery:
        return Gallery(self.settings.gallery_dir)

    @cached_property
    def images(self) -> ImageService:
        return ImageService(ImageClient(self.auth, self.environment), self.gallery,
                            allow_paths=self._allow_local_paths)

    @cached_property
    def realtime(self) -> RealtimeUpstream:
        return RealtimeUpstream(self.auth, self.environment.app_session_id())

    @cached_property
    def audio(self) -> RealtimeAudio:
        return RealtimeAudio(self.realtime)

    # ------------------------------------------------------------------ sesli oturum
    @cached_property
    def voice(self) -> VoiceSessions:
        agent = SidebandAgent(self.realtime,
                              lambda request, session: self.delegation.run(request, session=session))
        return VoiceSessions(self.realtime, agent)

    @cached_property
    def realtime_turn(self) -> RealtimeTurn:
        return RealtimeTurn(self.realtime)

    @cached_property
    def realtime_sessions(self) -> RealtimeSessions:
        return RealtimeSessions(self.realtime)

    @cached_property
    def relay(self) -> RealtimeRelay:
        return RealtimeRelay(self.realtime)

    @cached_property
    def delegation(self) -> DelegationRunner:
        return DelegationRunner(self.chat)

    def close(self) -> None:
        """Açık realtime oturumlarını kapatır."""
        if "realtime_sessions" in self.__dict__:
            for item in self.realtime_sessions.list():
                self.realtime_sessions.close(item["session_id"])
