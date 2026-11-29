"""Klasik `/backend-api/conversation` istek gövdesinin **tek** kurucusu.

Gövde şekli ölçülerek sabitlendi:
  {action:'next', messages:[{id, author:{role:'user'}, content:{content_type:'text',
   parts:[...]}}], parent_message_id:'client-created-root', model:'auto'}

Kurallar (canlı ölçüm):
  - `conversation_mode` EKLENMEZ → 403 "Unusual activity"
  - `client_contextual_info` EKLENMEZ → 500
  - `timezone_offset_min`, `history_and_training_disabled` GEREKSİZ (eklenirse risk)
Bu yüzden gövde **kasıtlı olarak minimal** tutulur.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

ROOT_PARENT = "client-created-root"


@dataclass(frozen=True)
class ConversationRequest:
    """Tek turluk klasik sohbet isteği."""
    prompt: str
    model: str = "auto"
    parent_message_id: str = ROOT_PARENT
    message_id: str | None = None

    def message(self) -> dict:
        return {
            "id": self.message_id or str(uuid.uuid4()),
            "author": {"role": "user"},
            "content": {"content_type": "text", "parts": [self.prompt]},
        }

    def payload(self) -> dict:
        """`/backend-api/conversation` için JSON gövdesi."""
        return {
            "action": "next",
            "messages": [self.message()],
            "parent_message_id": self.parent_message_id,
            "model": self.model,
        }
