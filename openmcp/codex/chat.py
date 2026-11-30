"""Yüksek seviye sohbet işlemleri: tek tur sohbet ve web araştırması.

Uç `previous_response_id` kabul etmiyor (`store: false`); çok turlu bağlam
istemci tarafında `history` ile taşınır.
"""
from __future__ import annotations

import re
import time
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
_CITE_MARK = re.compile(r"\(\[[^\]]*\]\([^)]*\)\)|[*_`]")
_UTM = re.compile(r"(?<=[?&])utm_source=openai&?")
SEARCH_MODEL = "gpt-6-luna"     # ölçüldü: web aramalı kısa yanıt ~4 sn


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
             on_delta: Callable[[str], None] | None = None,
             attachments: list[dict] | None = None, max_output_tokens: int | None = None,
             text: dict | None = None) -> dict:
        """Tek tur sohbet. Dönen `history` bir sonraki çağrıya verilerek bağlam sürdürülür.
        `attachments`: Responses içerik parçaları (input_image / input_file); `text`: format,
        verbosity (Responses `text` alanı)."""
        if not prompt or not prompt.strip():
            raise InvalidInput("`prompt` boş olamaz")
        history = list(history or [])
        resolved = resolve_model(model)
        request = {
            "model": resolved,
            "instructions": system,
            "input": [message(str(t.get("text", "")),
                              "assistant" if t.get("role") == "assistant" else "user")
                      for t in history] + [_with_parts(message(prompt), attachments)],
            "reasoning": {"effort": effort} if effort else None,
            "tools": tools or None,
            "max_output_tokens": max_output_tokens,
            "text": text,
        }
        result: ChatResult = self._responses.complete(request, account=account, transport=transport,
                                                      timeout=timeout, on_delta=on_delta)
        return {**result.to_dict(), "model": resolved,
                "history": history + [{"role": "user", "text": prompt},
                                      {"role": "assistant", "text": result.text}]}

    def translate(self, text: str, language: str = "English") -> str:
        """Metni hedef dile çevirir (STT `translations` ve MCP `listen translate` ortak yolu)."""
        if not text.strip():
            return text
        return self.chat(text, system=f"Translate the user's text into natural {language}. "
                                      "Output only the translation.", effort="low")["text"]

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
                           tools=[{"type": "web_search"}], timeout=900, on_delta=on_delta)
        results = search_results(result)
        sources = list(dict.fromkeys([r["url"] for r in results] + _URL.findall(result["text"])))
        return {**result, "results": results, "sources": sources, "source_count": len(sources)}

    def search(self, query: str, *, max_results: int = 5, model: str = SEARCH_MODEL,
               account: str | None = None) -> dict:
        """Hızlı web araması; 9router `/v1/search` yanıt biçimi (results + answer)."""
        if not query or not query.strip():
            raise InvalidInput("`query` boş olamaz")
        started = time.monotonic()
        result = self.chat(f"{query.strip()}\n\n(Web'de ara. En fazla {max_results} farklı "
                           "kaynaktan kısa ve kaynaklı yanıt ver.)",
                           model=model, effort="low", account=account,
                           tools=[{"type": "web_search"}], timeout=300)
        elapsed = int((time.monotonic() - started) * 1000)
        results = search_results(result)[:max(1, max_results)]
        return {"provider": "openai-web-search", "query": query.strip(), "results": results,
                "answer": result["text"].strip() or None, "model": result["model"],
                "usage": {"queries_used": 1, "search_cost_usd": 0, **(result.get("usage") or {})},
                "metrics": {"response_time_ms": elapsed, "upstream_latency_ms": elapsed,
                            "total_results_available": len(results)},
                "errors": []}


def _with_parts(item: dict, parts: list[dict] | None) -> dict:
    if parts:
        item["content"] = item["content"] + list(parts)
    return item


def search_results(result: dict) -> list[dict]:
    """Yanıttaki `url_citation`ları tekilleştirip 9router sonuç biçimine çevirir."""
    text, seen, out = result.get("text") or "", set(), []
    for cite in result.get("citations") or []:
        url = _UTM.sub("", cite.get("url") or "").rstrip("?&")
        if not url or url in seen:
            continue
        seen.add(url)
        out.append({"title": cite.get("title") or "", "url": url,
                    "display_url": re.sub(r"^https?://(www\.)?", "", url).split("?")[0],
                    "snippet": _snippet(text, cite.get("start_index")), "position": len(out) + 1})
    return out


def _snippet(text: str, start) -> str:
    """Kaynak işaretinden önceki cümle: citation indeksleri işaretin kendisini gösterir."""
    if not isinstance(start, int) or start <= 0:
        return ""
    before = _CITE_MARK.sub("", text[:start]).rstrip()
    cut = max(before.rfind(". ", 0, len(before) - 1), before.rfind("\n"))
    return before[cut + 1:].strip()[-300:]
