"""Anthropic Messages ↔ Codex Responses çevirisi (Claude Code ve Anthropic SDK istemcileri için).

Ölçülmüş kurallar:
- Araç çağrısı varken boş metin bloğu açılmaz; Claude Code akış ortasında kilitleniyor.
- Görseller `input_image` olarak iletilir; metne indirgenirse model göremiyor.
- `tool_use` / `tool_result` çiftleri `call_id` üzerinden eşlenir; düz metne
  çevrilirse araç döngüsü kopuyor.
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Iterable, Iterator

from openmcp.codex.events import Completed, StreamEvent, TextDelta, ToolCallReady
from openmcp.codex.models import resolve_model
from openmcp.proxy.common import cached_tokens, function_call, function_output, function_tool, sse


# ---------------------------------------------------------------------- istek

def _blocks(content) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    return [b for b in content or [] if isinstance(b, dict)]


def _image(block: dict) -> dict | None:
    source = block.get("source") or {}
    if source.get("type") == "base64" and source.get("data"):
        mime = source.get("media_type") or "image/png"
        return {"type": "input_image", "image_url": f"data:{mime};base64,{source['data']}"}
    if source.get("type") == "url" and source.get("url"):
        return {"type": "input_image", "image_url": source["url"]}
    return None


def _document(block: dict) -> dict | None:
    """Anthropic `document` bloğu → Codex `input_file` (PDF) ya da düz metin."""
    source = block.get("source") or {}
    kind, data = source.get("type"), source.get("data")
    if kind == "base64" and data:
        mime = source.get("media_type") or "application/pdf"
        return {"type": "input_file", "filename": block.get("title") or "document.pdf",
                "file_data": f"data:{mime};base64,{data}"}
    if kind == "text" and data:
        return {"type": "input_text", "text": data}
    if kind == "url" and source.get("url"):
        return {"type": "input_file", "file_url": source["url"]}
    return None


def _media(block: dict) -> dict | None:
    if block.get("type") == "image":
        return _image(block)
    if block.get("type") == "document":
        return _document(block)
    return None


def _system(system) -> str | None:
    text = "\n\n".join(b.get("text") or "" for b in _blocks(system) if b.get("type") == "text")
    return text or None


class _InputBuilder:
    """Ardışık içerik parçalarını tek mesajda toplar; araç öğeleri araya girince mesajı kapatır."""

    def __init__(self) -> None:
        self.items: list[dict] = []
        self._role: str | None = None
        self._parts: list[dict] = []

    def part(self, role: str, part: dict) -> None:
        if role != self._role:
            self.flush()
            self._role = role
        self._parts.append(part)

    def item(self, item: dict) -> None:
        self.flush()
        self.items.append(item)

    def flush(self) -> None:
        if self._parts:
            self.items.append({"type": "message", "role": self._role, "content": self._parts})
        self._role, self._parts = None, []


def _add_tool_result(builder: _InputBuilder, block: dict) -> None:
    content = block.get("content")
    blocks = _blocks(content)
    text = "\n".join(b.get("text") or "" for b in blocks if b.get("type") == "text")
    if block.get("is_error"):
        text = f"[hata] {text}"
    builder.item(function_output(str(block.get("tool_use_id") or ""), text))
    # Araç çıktısındaki görsel ve belgeler (ör. Read ile açılan resim/PDF) modelin
    # görebilmesi için hemen ardından kullanıcı içeriği olarak eklenir.
    for b in blocks:
        media = _media(b)
        if media:
            builder.part("user", media)


def _tools(tools: list) -> list[dict]:
    out = []
    for tool in tools or []:
        if not isinstance(tool, dict) or not tool.get("name"):
            continue
        if str(tool.get("type") or "").startswith("web_search"):
            out.append({"type": "web_search"})   # Anthropic sunucu aracı → Codex web_search
        elif "input_schema" in tool or tool.get("type") in (None, "custom"):
            out.append(function_tool(tool["name"], tool.get("description"), tool.get("input_schema")))
    return out


def _tool_choice(choice):
    kind = (choice or {}).get("type") if isinstance(choice, dict) else None
    if kind == "tool" and choice.get("name"):
        return {"type": "function", "name": choice["name"]}
    return {"auto": "auto", "any": "required", "none": "none"}.get(kind)


def to_responses(body: dict) -> dict:
    builder = _InputBuilder()
    for message in body.get("messages") or []:
        role = "assistant" if message.get("role") == "assistant" else "user"
        for block in _blocks(message.get("content")):
            kind = block.get("type")
            if kind == "text" and block.get("text"):
                builder.part(role, {"type": "output_text" if role == "assistant" else "input_text",
                                    "text": block["text"]})
            elif kind in ("image", "document") and role == "user" and _media(block):
                builder.part(role, _media(block))
            elif kind == "tool_use":
                builder.item(function_call(str(block.get("id") or ""), block.get("name") or "",
                                           block.get("input") or {}))
            elif kind == "tool_result":
                _add_tool_result(builder, block)
    builder.flush()

    tools = _tools(body.get("tools"))
    thinking = body.get("thinking") or {}
    return {
        "model": resolve_model(body.get("model")),
        "instructions": _system(body.get("system")),
        "input": builder.items,
        "tools": tools or None,
        "tool_choice": _tool_choice(body.get("tool_choice")) if tools else None,
        "reasoning": {"effort": "high"} if thinking.get("type") == "enabled" else None,
    }


def count_tokens(body: dict) -> dict:
    """Yaklaşık sayım (≈4 karakter/token); uçta token sayma ucu yok."""
    size = len(json.dumps([body.get("system"), body.get("messages"), body.get("tools")],
                          ensure_ascii=False))
    return {"input_tokens": max(1, size // 4)}


# ---------------------------------------------------------------------- yanıt

def _usage(usage: dict) -> dict:
    cached = cached_tokens(usage)
    return {"input_tokens": max(0, int(usage.get("input_tokens") or 0) - cached),
            "cache_read_input_tokens": cached, "cache_creation_input_tokens": 0,
            "output_tokens": int(usage.get("output_tokens") or 0)}


def _stop_reason(done: Completed | None, has_tools: bool) -> str:
    if has_tools:
        return "tool_use"
    return "max_tokens" if done and done.incomplete_reason else "end_turn"


def _message_id() -> str:
    return f"msg_{uuid.uuid4().hex[:24]}"


def message(model: str, events: Iterable[StreamEvent]) -> dict:
    text, blocks, done = [], [], None
    for event in events:
        if isinstance(event, TextDelta):
            text.append(event.text)
        elif isinstance(event, ToolCallReady):
            blocks.append({"type": "tool_use", "id": event.call.id, "name": event.call.name,
                           "input": event.call.arguments})
        elif isinstance(event, Completed):
            done = event
    has_tools = bool(blocks)
    if text:
        blocks.insert(0, {"type": "text", "text": "".join(text)})
    return {"id": _message_id(), "type": "message", "role": "assistant", "model": model,
            "content": blocks or [{"type": "text", "text": ""}],
            "stop_reason": _stop_reason(done, has_tools), "stop_sequence": None,
            "usage": _usage(done.usage if done else {})}


def stream(model: str, events: Iterator[StreamEvent]) -> Iterator[bytes]:
    def emit(name: str, payload: dict) -> bytes:
        return sse({"type": name, **payload}, event=name)

    yield emit("message_start", {"message": {
        "id": _message_id(), "type": "message", "role": "assistant", "model": model,
        "content": [], "stop_reason": None, "stop_sequence": None,
        "usage": {"input_tokens": 0, "output_tokens": 0}}})
    index, text_open, tools, done = 0, False, 0, None
    try:
        for event in events:
            if isinstance(event, TextDelta):
                if not text_open:   # metin bloğu ilk gerçek metinde açılır, boş blok açılmaz
                    yield emit("content_block_start", {"index": index,
                                                       "content_block": {"type": "text", "text": ""}})
                    text_open = True
                yield emit("content_block_delta", {"index": index, "delta": {
                    "type": "text_delta", "text": event.text}})
            elif isinstance(event, ToolCallReady):
                if text_open:
                    yield emit("content_block_stop", {"index": index})
                    index, text_open = index + 1, False
                call = event.call
                yield emit("content_block_start", {"index": index, "content_block": {
                    "type": "tool_use", "id": call.id, "name": call.name, "input": {}}})
                yield emit("content_block_delta", {"index": index, "delta": {
                    "type": "input_json_delta",
                    "partial_json": json.dumps(call.arguments, ensure_ascii=False)}})
                yield emit("content_block_stop", {"index": index})
                index, tools = index + 1, tools + 1
            elif isinstance(event, Completed):
                done = event
    except Exception as exc:  # akış başladıktan sonra hata ancak olay olarak bildirilebilir
        yield emit("error", {"error": {"type": "api_error", "message": str(exc)}})
        return
    if text_open:
        yield emit("content_block_stop", {"index": index})
    yield emit("message_delta", {"delta": {"stop_reason": _stop_reason(done, tools > 0),
                                           "stop_sequence": None},
                                 "usage": _usage(done.usage if done else {})})
    yield emit("message_stop", {})
