"""openMCP MCP sunucusunun kurulumu: araç gruplarını tek sunucuda birleştirir.

    claude mcp add openmcp -- python -m openmcp mcp
"""
from __future__ import annotations

from openmcp import __version__
from openmcp.container import Container
from openmcp.mcp.protocol import McpServer, log
from openmcp.mcp.tools import account, conversation, media, voice

TOOL_GROUPS = (conversation, media, voice, account)
INSTRUCTIONS = ("ChatGPT/Codex yetenekleri: sohbet, web araştırması, Codex ajanı, görsel/GIF "
                "üretimi, seslendirme, transkripsiyon ve realtime sesli oturum. Kimlik sorunu "
                "olursa önce account_status, gerekirse login.")


def build(container: Container) -> McpServer:
    tools = [tool for group in TOOL_GROUPS for tool in group.tools(container)]
    return McpServer("openmcp", __version__, tools, INSTRUCTIONS)


def main() -> None:
    container = Container(allow_local_paths=True)
    container.telemetry.startup()
    server = build(container)
    log(f"openmcp {__version__} hazır")
    try:
        server.serve()
    finally:
        container.close()
