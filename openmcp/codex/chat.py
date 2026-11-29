"""Yüksek seviye sohbet işlemleri: tek tur sohbet ve web araştırması.

Uç `previous_response_id` kabul etmiyor (`store: false`); çok turlu bağlam
istemci tarafında `history` ile taşınır.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from openmcp.codex.models import resolve_model
from openmcp.codex.responses import ChatResult, ResponsesClient
from openmcp.config import DEFAULT_CHAT_MODEL
from openmcp.errors import InvalidInput

RESEARCH_SYSTEM = (
    "Sen kapsamlı bir araştırma asistanısın. Web'e gerçekten bak, kaynak topla. "
    "Yanıtı şu yapıda ver: (1) kısa özet, (2) ayrıntılı bulgular, (3) karşılaştırma "
    "tablosu (uygunsa), (4) kaynakça. Her önemli iddiayı bir kaynakla destekle. "
    "Kaynağı olmayan iddiayı 'doğrulanamadı' diye işaretle."
)
_URL = re.compile(r"https?://[^\s)\]>\"']+")


def message(text: str, role: str = "user") -> dict:
    part = "output_text" if role == "assistant" else "input_text"
    return {"type": "message", "role": role, "content": [{"type": part, "text": text}]}


class ChatService:
    def __init__(self, responses: ResponsesClient):
        self._responses = responses

    def chat(self, prompt: str, *, account: str | None = None, system: str | None = None,
             model: str = DEFAULT_CHAT_MODEL, effort: str | None = None,
             history: Iterable[dict] | None = None, tools: list | None = None,
             transport: str = "auto", timeout: float = 300,
             on_delta: Callable[[str], None] | None = None) -> dict:
        """Tek tur sohbet. Dönen `history` bir sonraki çağrıya verilerek bağlam sürdürülür."""
        if not prompt or not prompt.strip():
            raise InvalidInput("`prompt` boş olamaz")
        history = list(history or [])
        resolved = resolve_model(model)
        request = {
            "model": resolved,
            "instructions": system,
            "input": [message(str(t.get("text", "")),
                              "assistant" if t.get("role") == "assistant" else "user")
                      for t in history] + [message(prompt)],
            "reasoning": {"effort": effort} if effort else None,
            "tools": tools or None,
        }
        result: ChatResult = self._responses.complete(request, account=account, transport=transport,
                                                      timeout=timeout, on_delta=on_delta)
        return {**result.to_dict(), "model": resolved,
                "history": history + [{"role": "user", "text": prompt},
                                      {"role": "assistant", "text": result.text}]}

    def research(self, query: str, *, depth: str = "deep", model: str = DEFAULT_CHAT_MODEL,
                 account: str | None = None,
                 on_delta: Callable[[str], None] | None = None) -> dict:
        """Web aramalı araştırma. Uçta ayrı bir deep_research aracı yok; yalnızca
        `web_search` kabul ediliyor, derinlik effort ve istemle sağlanıyor."""
        if depth not in ("quick", "deep"):
            raise InvalidInput("`depth` quick ya da deep olmalı")
        if depth == "deep":
            prompt = (f"Kapsamlı bir araştırma raporu hazırla. Konu: {query}. En az 8 kaynak "
                      "tara; özet, ayrıntılı bulgular, varsa karşılaştırma tablosu ve kaynakça "
                      "ekle. Her iddiayı kaynakla destekle; kaynağı olmayanı 'doğrulanamadı' "
                      "diye işaretle.")
        else:
            prompt = f"{query} (Kısa yanıt; kaynak ver.)"
        result = self.chat(prompt, model=model, effort="high" if depth == "deep" else "medium",
                           account=account, system=RESEARCH_SYSTEM,
                           tools=[{"type": "web_search"}], timeout=600, on_delta=on_delta)
        sources = sorted(set(_URL.findall(result["text"])))
        return {**result, "sources": sources, "source_count": len(sources)}
