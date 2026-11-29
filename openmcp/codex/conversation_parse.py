"""Klasik `/backend-api/conversation` SSE akışının **tek** ayrıştırıcısı.

Daha önce aynı mantık iki yerde kopyalanmıştı (`webview._parse_conversation_stream`
ve `browser_solver._parse_sse`). Tek kaynak: burada.

Akış satırları `data: {json}` biçimindedir; nihai asistan metni, `status` alanı
`finished_successfully` olan son asistan mesajının `content.parts` birleşimidir.
`resume_conversation_token`, `conversation_detail_metadata` gibi yardımcı
olaylar yok sayılır.
"""
from __future__ import annotations

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class ConversationReply:
    """Ayrıştırılmış yanıt: nihai metin ve konuşma kimliği."""
    text: str
    conversation_id: str | None


def parse_conversation_stream(body: bytes | str) -> ConversationReply:
    """SSE gövdesinden nihai asistan metnini ve conversation_id'yi çıkarır."""
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")

    text = ""
    conversation_id: str | None = None
    for line in body.split("\n"):
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload in ("", "[DONE]"):
            continue
        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue

        conversation_id = conversation_id or _as_str(event.get("conversation_id"))
        message = event.get("message") or {}
        if (message.get("author") or {}).get("role") != "assistant":
            continue
        parts = (message.get("content") or {}).get("parts") or []
        candidate = "".join(p for p in parts if isinstance(p, str))
        if candidate and (message.get("status") == "finished_successfully"
                          or candidate != text):
            text = candidate
    return ConversationReply(text=text, conversation_id=conversation_id)


def _as_str(value) -> str | None:
    return str(value) if value is not None else None
