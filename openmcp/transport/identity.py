"""İstemci kimlik profilleri: her uç, Codex'in o uca giden istemcisinin başlıklarını bekler.

Değerler Codex 0.171.0-alpha.13.2'nin ağdan yakalanmış isteklerinden alınmıştır.
Sürüm yükseltmesi gerektiğinde değişecek tek yer burasıdır.
"""
from __future__ import annotations

import platform
from dataclasses import dataclass

CODEX_VERSION = "0.171.0-alpha.13.2"
DESKTOP_APP_VERSION = "26.1120.50957"
RESPONSES_WS_BETA = "responses_websockets=2026-02-06"


def platform_tag() -> str:
    system = platform.system() or "Windows"
    version = platform.version() or "10.0.19044"
    machine = platform.machine() or "AMD64"
    arch = {"AMD64": "x86_64", "x86_64": "x86_64", "ARM64": "aarch64"}.get(machine, machine)
    return f"{system} {version}; {arch}"


@dataclass(frozen=True)
class ClientProfile:
    originator: str
    user_agent: str


def _profile(originator: str, suffix: str) -> ClientProfile:
    return ClientProfile(
        originator=originator,
        user_agent=f"{originator}/{CODEX_VERSION} ({platform_tag()}) xterm-256color{suffix}",
    )


# `codex exec` — görsel uçları
EXEC = _profile("codex_exec", f" (codex_exec; {CODEX_VERSION})")
# Codex masaüstü uygulaması — sohbet WebSocket'i
DESKTOP = _profile("Codex Desktop", f" (Codex Desktop; {DESKTOP_APP_VERSION})")
# Codex CLI — SSE sohbet, kota, model kataloğu, realtime
CLI = _profile("codex_cli_rs", "")
