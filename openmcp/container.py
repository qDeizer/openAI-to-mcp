"""Kompozisyon kökü: bütün servisler burada bir kez kurulur ve bağımlılıkları enjekte edilir.

Arayüzler (MCP, web, proxy, CLI) servisleri yalnızca bu kapsayıcıdan alır;
hiçbir modül başka bir modülün nesnesini kendisi kurmaz.
"""
from __future__ import annotations

from functools import cached_property

from openmcp.audio.realtime import RealtimeAudio
from openmcp.auth import AccountStore, AuthService, LoginManager
from openmcp.codex.chat import ChatService
from openmcp.codex.cli import AppServer, CodexAgent
from openmcp.codex.environment import CodexEnvironment, SessionIds
from openmcp.codex.models import ModelCatalog
from openmcp.codex.responses import ResponsesClient
from openmcp.codex.usage import UsageService
from openmcp.config import Settings
from openmcp.images.client import ImageClient
from openmcp.images.gallery import Gallery
from openmcp.images.service import ImageService
from openmcp.voice.broker import VoiceBroker
from openmcp.voice.delegation import DelegationRunner


class Container:
    def __init__(self, settings: Settings | None = None, *, allow_local_paths: bool = False):
        self.settings = settings or Settings.from_env()
        self._allow_local_paths = allow_local_paths

    # ------------------------------------------------------------------ kimlik
    @cached_property
    def auth(self) -> AuthService:
        s = self.settings
        return AuthService(AccountStore(s.account_store, s.codex_auth, s.codex_cookies))

    @cached_property
    def login(self) -> LoginManager:
        return LoginManager(self.auth)

    # ------------------------------------------------------------------ codex
    @cached_property
    def environment(self) -> CodexEnvironment:
        return CodexEnvironment(self.settings)

    @cached_property
    def responses(self) -> ResponsesClient:
        return ResponsesClient(self.auth, self.environment, SessionIds(self.settings.session_ids))

    @cached_property
    def chat(self) -> ChatService:
        return ChatService(self.responses)

    @cached_property
    def models(self) -> ModelCatalog:
        return ModelCatalog(self.auth)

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
    def audio(self) -> RealtimeAudio:
        return RealtimeAudio(self.auth)

    # ------------------------------------------------------------------ sesli oturum
    @cached_property
    def voice(self) -> VoiceBroker:
        return VoiceBroker(AppServer(self.settings))

    @cached_property
    def delegation(self) -> DelegationRunner:
        return DelegationRunner(self.chat)

    def close(self) -> None:
        if "voice" in self.__dict__:
            self.voice.close()
