"""Yerel Codex kurulumuna ait bilgiler: config.toml, installation_id, oturum kimlikleri."""
from __future__ import annotations

import threading
import tomllib
import uuid
from pathlib import Path

from openmcp.config import Settings
from openmcp.util.files import read_json, write_json


class CodexEnvironment:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._installation_id: str | None = None
        self._app_session_id = str(uuid.uuid4())   # attestation `f.appSessionId`; süreç açılışında bir kez

    def config(self) -> dict:
        """`~/.codex/config.toml` (model, model_reasoning_effort, sandbox_mode…); yoksa boş."""
        try:
            with self._settings.codex_config.open("rb") as fh:
                return tomllib.load(fh)
        except (OSError, tomllib.TOMLDecodeError):
            return {}

    def installation_id(self) -> str:
        """Codex'in kurulum kimliği; yoksa süreç boyunca sabit kalan yeni bir kimlik."""
        if self._installation_id is None:
            try:
                value = self._settings.installation_id_file.read_text(encoding="utf-8").strip()
            except OSError:
                value = ""
            self._installation_id = value or str(uuid.uuid4())
        return self._installation_id

    def app_session_id(self) -> str:
        """Masaüstü istemcisinin `a6.P` karşılığı: süreç boyunca sabit uygulama oturumu."""
        return self._app_session_id


class SessionIds:
    """Hesap başına kalıcı oturum kimliği.

    `prompt_cache_key` ve `session-id` sabit kaldığında sunucu önek önbelleğini
    yeniden kullanır; her istekte yeni kimlik üretmek önbelleği kırar
    (ölçüldü: cached_tokens = 0).
    """

    def __init__(self, path: Path):
        self._path = path
        self._cache: dict[str, str] = {}
        self._lock = threading.Lock()

    def get(self, account: str | None) -> str:
        key = account or "default"
        with self._lock:
            if key not in self._cache:
                data = read_json(self._path, {}) or {}
                value = data.get(key)
                if not value:
                    value = str(uuid.uuid4())
                    data[key] = value
                    try:
                        write_json(self._path, data)
                    except OSError:
                        pass
                self._cache[key] = value
            return self._cache[key]
