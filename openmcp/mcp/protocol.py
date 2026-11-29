"""Bağımlılıksız MCP sunucusu: stdio üzerinden satır başına bir JSON-RPC 2.0 mesajı.

Araçlar `Tool` nesneleriyle kaydedilir; protokol katmanı araçların ne yaptığını bilmez.
"""
from __future__ import annotations

import base64
import json
import sys
import traceback
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import IO

from openmcp.errors import OpenMCPError

PROTOCOL_VERSION = "2025-06-18"


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    schema: dict
    handler: Callable[[dict], "ToolResult | dict | str"]

    def describe(self) -> dict:
        return {"name": self.name, "description": self.description, "inputSchema": self.schema}


class ToolResult:
    """MCP `content` listesi kurucusu."""

    def __init__(self) -> None:
        self.content: list[dict] = []

    @classmethod
    def json(cls, payload) -> "ToolResult":
        return cls().text(payload if isinstance(payload, str)
                          else json.dumps(payload, ensure_ascii=False))

    def text(self, value: str) -> "ToolResult":
        self.content.append({"type": "text", "text": value})
        return self

    def binary(self, kind: str, data: bytes, mime: str) -> "ToolResult":
        self.content.append({"type": kind, "data": base64.b64encode(data).decode("ascii"),
                             "mimeType": mime})
        return self

    def to_dict(self, is_error: bool = False) -> dict:
        return {"content": self.content, "isError": is_error}


def schema(properties: dict, required: Iterable[str] = ()) -> dict:
    out = {"type": "object", "properties": properties}
    if required:
        out["required"] = list(required)
    return out


class McpServer:
    def __init__(self, name: str, version: str, tools: Iterable[Tool], instructions: str = ""):
        self._info = {"name": name, "version": version}
        self._instructions = instructions
        self._tools = {tool.name: tool for tool in tools}

    # ------------------------------------------------------------------ yöntemler
    def handle(self, message: dict) -> dict | None:
        """Tek mesajı işler; bildirimler için None döner."""
        method, rid = message.get("method"), message.get("id")
        is_notification = "id" not in message
        try:
            result = self._dispatch(method, message.get("params") or {})
        except _RpcError as exc:
            return None if is_notification else _error(rid, exc.code, str(exc))
        except Exception as exc:  # protokol katmanı asla çökmemeli
            log(traceback.format_exc())
            return None if is_notification else _error(rid, -32603, f"{type(exc).__name__}: {exc}")
        return None if is_notification or result is None else {"jsonrpc": "2.0", "id": rid,
                                                                "result": result}

    def _dispatch(self, method: str | None, params: dict) -> dict | None:
        if method == "initialize":
            return {"protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": self._info, "instructions": self._instructions}
        if method and method.startswith("notifications/"):
            return None
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [t.describe() for t in self._tools.values()]}
        if method == "tools/call":
            return self._call(params)
        if method in ("resources/list", "prompts/list"):
            return {method.split("/")[0]: []}
        raise _RpcError(-32601, f"desteklenmeyen yöntem: {method}")

    def _call(self, params: dict) -> dict:
        tool = self._tools.get(params.get("name"))
        if tool is None:
            raise _RpcError(-32602, f"bilinmeyen araç: {params.get('name')}")
        args = params.get("arguments")
        try:
            out = tool.handler(args if isinstance(args, dict) else {})
        except (OpenMCPError, ValueError, KeyError) as exc:
            return ToolResult().text(_describe(exc)).to_dict(is_error=True)
        except Exception as exc:
            log(traceback.format_exc())
            return ToolResult().text(f"{type(exc).__name__}: {exc}").to_dict(is_error=True)
        if isinstance(out, ToolResult):
            return out.to_dict()
        return ToolResult.json(out).to_dict()

    # ------------------------------------------------------------------ stdio döngüsü
    def serve(self, stdin: IO[str] | None = None, stdout: IO[str] | None = None) -> None:
        stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
        for stream in (stdin, stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except AttributeError:
                pass
        for line in stdin:
            if not line.strip():
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            messages = payload if isinstance(payload, list) else [payload]
            for message in messages:
                if not isinstance(message, dict):
                    continue
                reply = self.handle(message)
                if reply is not None:
                    stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
                    stdout.flush()


class _RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


def _error(rid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _describe(exc: Exception) -> str:
    if isinstance(exc, KeyError):
        return f"eksik parametre: {exc.args[0]}"
    return str(exc)


def log(*parts) -> None:
    print(*parts, file=sys.stderr, flush=True)
