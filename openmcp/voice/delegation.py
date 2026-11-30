"""Sesli oturumdan devredilen işleri sohbet modeline yaptırır ve sonucu sesli okunacak metin olarak verir.

ChatGPT'deki gibi tek sohbet: ses modeli konuşur, iş gerektiren istekleri devreder;
burada LLM (web araması açık) işi yapar, kısa düz metin döner ve ses modeli bunu söyler.
Konuşma geçmişi oturum kimliğiyle tutulur, böylece devirler birbirinin bağlamını bilir.
"""
from __future__ import annotations

import threading
from collections import OrderedDict

from openmcp.codex.chat import ChatService
from openmcp.config import DEFAULT_CHAT_MODEL

SYSTEM = ("Sen sesli bir asistanın arka plan işçisisin. Kullanıcı sesli konuşurken sana iş "
          "devrediyor; metin bir ses transkripti olabilir (yanlış duyulmuş kelimeler, düzeltmeler "
          "içerebilir, son niyeti esas al). Gerekirse web'de ara. Sonucu sesli okunacak şekilde "
          "kısa, düz metin olarak ver: markdown, liste, kod bloğu, uzun URL kullanma. Yapmadığın "
          "bir işi yapılmış gibi söyleme.")
BUSY = "Şu anda başka bir görev çalışıyor; bitince söyleyeceğim."
MAX_HISTORY_TURNS = 40
MAX_SESSIONS = 64


class DelegationRunner:
    # Sesli sohbette kullanıcı bekliyor: düşük effort (web aramalı devir ~7 sn). Mobil denemede
    # medium effort'ta sonuç, kullanıcı oturumu kapattıktan sonra hazır olmuştu.
    def __init__(self, chat: ChatService, *, model: str = DEFAULT_CHAT_MODEL, effort: str = "low"):
        self._chat = chat
        self._model = model
        self._effort = effort
        self._histories: OrderedDict[str, list[dict]] = OrderedDict()
        self._busy: set[str] = set()
        self._lock = threading.Lock()

    def run(self, request: str, *, session: str = "default", context: str = "",
            model: str | None = None, effort: str | None = None) -> str:
        with self._lock:
            if session in self._busy:
                return BUSY
            self._busy.add(session)
            history = list(self._histories.get(session, []))
        prompt = request if not context.strip() else (
            f"{request}\n\n[Son konuşma, en yenisi sonda:\n{context.strip()}]")
        try:
            result = self._chat.chat(prompt, model=model or self._model,
                                     effort=effort or self._effort, history=history,
                                     system=SYSTEM, tools=[{"type": "web_search"}])
            with self._lock:
                self._histories[session] = result["history"][-MAX_HISTORY_TURNS:]
                self._histories.move_to_end(session)
                while len(self._histories) > MAX_SESSIONS:
                    self._histories.popitem(last=False)
            return result["text"].strip() or "Görev tamamlandı ama sonuç boş döndü."
        finally:
            with self._lock:
                self._busy.discard(session)
