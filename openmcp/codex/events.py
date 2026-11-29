"""Responses akış olaylarını taşımadan bağımsız, sade olaylara çevirir.

WebSocket ve SSE aynı ham olayları taşır; ikisi de bu ayrıştırıcıdan geçer.
Böylece metin, araç çağrısı ve kullanım bilgisi her taşımada aynı şekilde elde edilir.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from openmcp.errors import UpstreamError

FINAL_EVENTS = ("response.completed", "response.incomplete")
TERMINAL_EVENTS = (*FINAL_EVENTS, "response.failed")
_TOOL_ITEMS = ("function_call", "custom_tool_call")
_TOOL_DELTAS = ("response.function_call_arguments.delta", "response.custom_tool_call_input.delta")


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments_raw: str = ""

    @property
    def arguments(self) -> dict:
        if not self.arguments_raw.strip():
            return {}
        try:
            value = json.loads(self.arguments_raw)
        except json.JSONDecodeError:
            return {"_raw": self.arguments_raw}
        return value if isinstance(value, dict) else {"value": value}

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "arguments": self.arguments}


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCallReady:
    call: ToolCall


@dataclass(frozen=True)
class ReasoningDelta:
    """Akıl yürütme özeti parçası (`reasoning.summary` istenince gelir)."""
    text: str


@dataclass(frozen=True)
class Citation:
    """Web aramasının metne bağladığı kaynak (`url_citation`)."""
    url: str
    title: str = ""
    start: int | None = None
    end: int | None = None

    def to_dict(self) -> dict:
        return {"url": self.url, "title": self.title, "start_index": self.start,
                "end_index": self.end}


@dataclass(frozen=True)
class Completed:
    response_id: str | None
    usage: dict
    incomplete_reason: str | None = None   # ör. "max_output_tokens"


StreamEvent = TextDelta | ReasoningDelta | Citation | ToolCallReady | Completed


@dataclass
class _Slot:
    call_id: str
    name: str = ""
    arguments: str = ""
    emitted: bool = False


@dataclass
class EventParser:
    _slots: dict[str, _Slot] = field(default_factory=dict)

    def feed(self, event: dict) -> list[StreamEvent]:
        kind = event.get("type", "")
        if kind == "response.output_text.delta":
            delta = event.get("delta") or ""
            return [TextDelta(delta)] if delta else []
        if kind == "response.reasoning_summary_text.delta":
            delta = event.get("delta") or ""
            return [ReasoningDelta(delta)] if delta else []
        if kind == "response.output_text.annotation.added":
            note = event.get("annotation") or {}
            if note.get("type") == "url_citation" and note.get("url"):
                return [Citation(note["url"], note.get("title") or "", note.get("start_index"),
                                 note.get("end_index"))]
            return []
        if kind in ("response.output_item.added", "response.output_item.done"):
            return self._on_item(event.get("item") or {}, done=kind.endswith("done"))
        if kind in _TOOL_DELTAS:
            slot = self._slot(event.get("item_id") or event.get("call_id") or "")
            slot.arguments += event.get("delta") or ""
            return []
        if kind in FINAL_EVENTS:
            response = event.get("response") or {}
            reason = (response.get("incomplete_details") or {}).get("reason")
            pending = [self._emit(s) for s in self._slots.values() if s.name and not s.emitted]
            return [*pending, Completed(response.get("id"), response.get("usage") or {}, reason)]
        if kind in ("error", "codex.error", "response.failed"):
            raise UpstreamError(_error_message(event))
        return []

    def _slot(self, key: str) -> _Slot:
        return self._slots.setdefault(key, _Slot(call_id=key))

    def _on_item(self, item: dict, *, done: bool) -> list[StreamEvent]:
        if item.get("type") not in _TOOL_ITEMS:
            return []
        slot = self._slot(item.get("id") or item.get("call_id") or str(len(self._slots)))
        slot.call_id = item.get("call_id") or slot.call_id
        slot.name = item.get("name") or slot.name
        full = item.get("arguments") or item.get("input")
        if full:
            slot.arguments = full
        if done and slot.name and not slot.emitted:
            return [self._emit(slot)]
        return []

    @staticmethod
    def _emit(slot: _Slot) -> ToolCallReady:
        slot.emitted = True
        return ToolCallReady(ToolCall(slot.call_id, slot.name, slot.arguments))


def _error_message(event: dict) -> str:
    error = event.get("error") or (event.get("response") or {}).get("error") or event
    if isinstance(error, dict):
        return str(error.get("message") or error)[:600]
    return str(error)[:600]
