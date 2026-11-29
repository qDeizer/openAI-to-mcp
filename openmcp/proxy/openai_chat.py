"""OpenAI Chat Completions ↔ Codex Responses çevirisi (metin, görsel, araç çağrısı, akış)."""
from __future__ import annotations

import time
import uuid
from collections.abc import Iterable, Iterator

from openmcp.codex.events import (Citation, Completed, ReasoningDelta, StreamEvent, TextDelta,
                                  ToolCallReady)
from openmcp.codex.models import resolve_model
from openmcp.proxy.common import cached_tokens, function_call, function_output, function_tool, sse


# ---------------------------------------------------------------------- istek

def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text") or "" for p in content
                         if isinstance(p, dict) and p.get("type") in ("text", "input_text", "output_text"))
    return ""


def _parts(content, role: str) -> list[dict]:
    text_type = "output_text" if role == "assistant" else "input_text"
    if isinstance(content, str):
        return [{"type": text_type, "text": content}] if content else []
    parts = []
    for part in content or []:
        if not isinstance(part, dict):
            continue
        if part.get("type") in ("text", "input_text", "output_text") and part.get("text"):
            parts.append({"type": text_type, "text": part["text"]})
        elif part.get("type") in ("image_url", "input_image") and role != "assistant":
            image = part.get("image_url")
            url = image.get("url") if isinstance(image, dict) else image
            if url:
                item = {"type": "input_image", "image_url": url}
                detail = image.get("detail") if isinstance(image, dict) else part.get("detail")
                if detail in ("low", "high", "auto"):
                    item["detail"] = detail
                parts.append(item)
        elif part.get("type") == "file" and role != "assistant":
            file = part.get("file") or {}
            if file.get("file_data"):
                parts.append({"type": "input_file", "filename": file.get("filename") or "document.pdf",
                              "file_data": file["file_data"]})
    return parts


def _tool_choice(choice):
    if isinstance(choice, dict):
        name = (choice.get("function") or {}).get("name") or choice.get("name")
        return {"type": "function", "name": name} if name else None
    return choice if choice in ("auto", "none", "required") else None


def to_responses(body: dict) -> dict:
    instructions: list[str] = []
    items: list[dict] = []
    for message in body.get("messages") or []:
        role = str(message.get("role") or "user")
        content = message.get("content")
        if role in ("system", "developer"):
            if _text(content):
                instructions.append(_text(content))
        elif role == "tool":
            items.append(function_output(str(message.get("tool_call_id") or ""), _text(content)))
        else:
            role = "assistant" if role == "assistant" else "user"
            parts = _parts(content, role)
            if parts:
                items.append({"type": "message", "role": role, "content": parts})
            for call in message.get("tool_calls") or []:
                fn = call.get("function") or {}
                items.append(function_call(str(call.get("id") or ""), fn.get("name") or "",
                                           fn.get("arguments") or "{}"))

    tools = [function_tool(fn.get("name"), fn.get("description"), fn.get("parameters"))
             for fn in ((t.get("function") or {}) for t in body.get("tools") or []
                        if isinstance(t, dict) and t.get("type", "function") == "function")
             if fn.get("name")]
    if body.get("web_search_options") is not None or any(
            isinstance(t, dict) and str(t.get("type", "")).startswith("web_search")
            for t in body.get("tools") or []):
        tools.append({"type": "web_search"})
    effort = body.get("reasoning_effort") or (body.get("reasoning") or {}).get("effort")
    reasoning = None
    if effort:
        reasoning = {"effort": effort}
        if effort not in ("none", "minimal"):
            reasoning["summary"] = "auto"   # reasoning_content olarak akıtılır
    limit = body.get("max_completion_tokens") or body.get("max_tokens") or body.get("max_output_tokens")
    return {
        "model": resolve_model(body.get("model")),
        "instructions": "\n\n".join(instructions) or None,
        "input": items,
        "tools": tools or None,
        "tool_choice": _tool_choice(body.get("tool_choice")) if tools else None,
        "parallel_tool_calls": body.get("parallel_tool_calls"),
        "reasoning": reasoning,
        "max_output_tokens": int(limit) if limit else None,
        "text": text_options(body),
    }


def text_options(body: dict) -> dict | None:
    """`response_format` + `verbosity` → Responses `text` alanı."""
    fmt = body.get("response_format") or {}
    out: dict = {"verbosity": body.get("verbosity") or "low"}
    if fmt.get("type") == "json_object":
        out["format"] = {"type": "json_object"}
    elif fmt.get("type") == "json_schema":
        spec = fmt.get("json_schema") or {}
        out["format"] = {"type": "json_schema", "name": spec.get("name") or "response",
                         "schema": spec.get("schema") or {}, "strict": bool(spec.get("strict"))}
    return out if (out.get("format") or body.get("verbosity")) else None


# ---------------------------------------------------------------------- yanıt

def _usage(usage: dict) -> dict:
    prompt, completion = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
    details = usage.get("output_tokens_details") or {}
    reasoning = int(details.get("reasoning_tokens") or 0) if isinstance(details, dict) else 0
    return {"prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "prompt_tokens_details": {"cached_tokens": cached_tokens(usage)},
            "completion_tokens_details": {"reasoning_tokens": reasoning}}


def _finish(done: Completed | None, has_tools: bool) -> str:
    if has_tools:
        return "tool_calls"
    if done and done.incomplete_reason:
        return "length"
    return "stop"


def _tool_call(index: int, call) -> dict:
    return {"index": index, "id": call.id, "type": "function",
            "function": {"name": call.name, "arguments": call.arguments_raw or "{}"}}


def _annotation(cite: Citation) -> dict:
    return {"type": "url_citation", "url_citation": {
        "url": cite.url, "title": cite.title, "start_index": cite.start, "end_index": cite.end}}


def completion(model: str, events: Iterable[StreamEvent]) -> dict:
    text, thoughts, cites, calls, done = [], [], [], [], None
    for event in events:
        if isinstance(event, TextDelta):
            text.append(event.text)
        elif isinstance(event, ReasoningDelta):
            thoughts.append(event.text)
        elif isinstance(event, Citation):
            cites.append(_annotation(event))
        elif isinstance(event, ToolCallReady):
            calls.append(event.call)
        elif isinstance(event, Completed):
            done = event
    message: dict = {"role": "assistant", "content": "".join(text) or None}
    if thoughts:
        message["reasoning_content"] = "".join(thoughts)
    if cites:
        message["annotations"] = cites
    if calls:
        message["tool_calls"] = [{k: v for k, v in _tool_call(i, c).items() if k != "index"}
                                 for i, c in enumerate(calls)]
    return {"id": f"chatcmpl-{uuid.uuid4().hex[:24]}", "object": "chat.completion",
            "created": int(time.time()), "model": model,
            "choices": [{"index": 0, "message": message,
                         "finish_reason": _finish(done, bool(calls))}],
            "usage": _usage(done.usage if done else {})}


def stream(model: str, events: Iterator[StreamEvent], include_usage: bool) -> Iterator[bytes]:
    base = {"id": f"chatcmpl-{uuid.uuid4().hex[:24]}", "object": "chat.completion.chunk",
            "created": int(time.time()), "model": model}

    def chunk(delta: dict, finish: str | None = None) -> bytes:
        return sse({**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

    yield chunk({"role": "assistant", "content": ""})
    calls, done = 0, None
    try:
        for event in events:
            if isinstance(event, TextDelta):
                yield chunk({"content": event.text})
            elif isinstance(event, ReasoningDelta):
                yield chunk({"reasoning_content": event.text})
            elif isinstance(event, Citation):
                yield chunk({"annotations": [_annotation(event)]})
            elif isinstance(event, ToolCallReady):
                yield chunk({"tool_calls": [_tool_call(calls, event.call)]})
                calls += 1
            elif isinstance(event, Completed):
                done = event
    except Exception as exc:  # akış başladıktan sonra hata ancak olay olarak bildirilebilir
        yield sse({"error": {"message": str(exc), "type": "upstream_error"}})
        yield sse("[DONE]")
        return
    yield chunk({}, _finish(done, calls > 0))
    if include_usage:
        yield sse({**base, "choices": [], "usage": _usage(done.usage if done else {})})
    yield sse("[DONE]")


def wants_usage(body: dict) -> bool:
    return bool((body.get("stream_options") or {}).get("include_usage"))

