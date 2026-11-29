"""Sesli oturumdan devredilen işleri sohbet modeline yaptırır ve sonucu sesli okunacak metin olarak verir."""
from __future__ import annotations

import threading

from openmcp.codex.chat import ChatService
from openmcp.config import DEFAULT_CHAT_MODEL

SYSTEM = ("Sen sesli bir asistanın arka plan işçisisin. Kullanıcı sesli konuşurken sana iş "
          "devrediyor. Sonucu sesli okunacak şekilde kısa, düz metin olarak ver. Kod bloğu, "
          "markdown, liste kullanma.")
BUSY = "Şu anda başka bir görev çalışıyor; bitince söyleyeceğim."
MAX_HISTORY_TURNS = 40


class DelegationRunner:
    def __init__(self, chat: ChatService, *, model: str = DEFAULT_CHAT_MODEL, effort: str = "medium"):
        self._chat = chat
        self._model = model
        self._effort = effort
        self._history: list[dict] = []
        self._lock = threading.Lock()

    def run(self, request: str) -> str:
        if not self._lock.acquire(blocking=False):
            return BUSY
        try:
            result = self._chat.chat(request, model=self._model, effort=self._effort,
                                     history=self._history, system=SYSTEM)
            self._history = result["history"][-MAX_HISTORY_TURNS:]
            return result["text"].strip() or "Görev tamamlandı ama sonuç boş döndü."
        finally:
            self._lock.release()
