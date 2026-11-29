"""Uygulama ayarları: dosya yolları, uç noktalar ve sabitler tek yerde.

Yollar ortam değişkenleriyle değiştirilebilir:
    OPENMCP_HOME   veri klasörü (hesap deposu, galeri, oturum kimlikleri)
    CODEX_HOME     Codex CLI klasörü (auth.json, config.toml, installation_id)
    CODEX_BIN      codex çalıştırılabilirinin yolu
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = PACKAGE_DIR.parent

DEFAULT_CHAT_MODEL = "gpt-6.2-sol"
DEFAULT_IMAGE_MODEL = "gpt-image-2"


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    codex_home: Path
    codex_bin: str | None = None

    # --------------------------------------------------------------- türetilmiş yollar
    @property
    def account_store(self) -> Path:
        return self.data_dir / "accounts.json"

    @property
    def codex_cookies(self) -> Path:
        return self.data_dir / "codex_cookies.json"

    @property
    def session_ids(self) -> Path:
        return self.data_dir / "sessions.json"

    @property
    def gallery_dir(self) -> Path:
        return self.data_dir / "out"

    @property
    def codex_auth(self) -> Path:
        return self.codex_home / "auth.json"

    @property
    def codex_config(self) -> Path:
        return self.codex_home / "config.toml"

    @property
    def installation_id_file(self) -> Path:
        return self.codex_home / "installation_id"

    @classmethod
    def from_env(cls) -> "Settings":
        data = Path(os.environ.get("OPENMCP_HOME") or PROJECT_DIR / "data")
        codex = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        return cls(data_dir=data.expanduser(), codex_home=codex.expanduser(),
                   codex_bin=os.environ.get("CODEX_BIN") or None)
