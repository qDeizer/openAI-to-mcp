"""Proxy çevirmenlerinin ortak parçaları."""
from __future__ import annotations

import json
from collections.abc import Iterator
from itertools import chain
from typing import TypeVar

T = TypeVar("T")


def sse(data: dict | str, event: str | None = None) -> bytes:
    payload = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    head = f"event: {event}\n" if event else ""
    return f"{head}data: {payload}\n\n".encode("utf-8")


def prime(iterator: Iterator[T]) -> Iterator[T]:
    """İlk öğeyi hemen üretir: bağlantı/kimlik hataları HTTP başlıkları gönderilmeden
    yakalanır ve doğru durum koduyla dönebilir."""
    try:
        first = next(iterator)
    except StopIteration:
        return iter(())
    return chain([first], iterator)


def function_call(call_id: str, name: str, arguments) -> dict:
    """Responses girdisinde önceki araç çağrısı."""
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments or {}, ensure_ascii=False)
    return {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}


def function_output(call_id: str, output: str) -> dict:
    return {"type": "function_call_output", "call_id": call_id, "output": output}


def function_tool(name: str, description: str, parameters: dict | None) -> dict:
    """Codex araç tanımı: `type: function` + `parameters` (custom/input_schema reddediliyor)."""
    return {"type": "function", "name": name, "description": description or "",
            "parameters": parameters or {"type": "object", "properties": {}}}


def cached_tokens(usage: dict) -> int:
    details = usage.get("input_tokens_details") or {}
    return int(details.get("cached_tokens") or 0) if isinstance(details, dict) else 0
