"""Model ayarları: katalog varsayılanları + model başına kalıcı geçersiz kılmalar + istek politikası.

Varsayılanlar Codex kataloğundan gelir (girdi türleri, effort seviyeleri, bağlam penceresi,
paralel araç, verbosity). `model_settings.json` ile model başına değiştirilebilir. `apply()`
her isteğe tek noktada uygulanır (API, MCP ve sesli devirler aynı yoldan geçer):

    enabled         kapalı model reddedilir ve listelenmez
    default_effort  istekte effort yoksa kullanılır
    efforts         izinli effort seviyeleri; dışındaki istek en yakın izinliye çekilir
    max_output_tokens  üst sınır (istek daha büyükse kısılır, yoksa bu değer konur)
    default_verbosity  low | medium | high
    vision / files  görsel / dosya girdisi izni (kapalıysa istek 400)
    tools / web_search / parallel_tool_calls  araç izinleri
"""
from __future__ import annotations

import threading
from pathlib import Path

from openmcp.codex.models import ModelCatalog, resolve_model
from openmcp.errors import InvalidInput
from openmcp.util.files import read_json, write_json

EFFORT_ORDER = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")
VERBOSITY = ("low", "medium", "high")
EDITABLE = {
    "enabled": bool, "display_name": str, "default_effort": str, "efforts": list,
    "max_output_tokens": int, "context_window": int, "default_verbosity": str,
    "vision": bool, "files": bool, "tools": bool, "web_search": bool,
    "parallel_tool_calls": bool,
}


def defaults_from_catalog(entry: dict) -> dict:
    """Katalog kaydı → ayar varsayılanları."""
    # Katalog kaydı yoksa (uç erişilemez) hiçbir şeyi kısıtlama: her effort ve görsel serbest.
    modalities = entry.get("input_modalities") or ["text", "image"]
    efforts = [e.get("effort") for e in entry.get("supported_reasoning_levels") or [] if e.get("effort")]
    return {
        "enabled": True,
        "display_name": entry.get("display_name") or entry.get("slug"),
        "description": entry.get("description") or "",
        "default_effort": entry.get("default_reasoning_level") or "medium",
        "efforts": efforts or list(EFFORT_ORDER),
        "max_output_tokens": None,
        "context_window": entry.get("context_window"),
        "max_context_window": entry.get("max_context_window"),
        "default_verbosity": entry.get("default_verbosity") or "low",
        "supports_verbosity": bool(entry.get("support_verbosity", True)),
        "vision": "image" in modalities,
        "files": True,
        "tools": True,
        "web_search": bool(entry.get("web_search_tool_type") or entry.get("supports_search_tool", True)),
        "parallel_tool_calls": bool(entry.get("supports_parallel_tool_calls", False)),
        "reasoning_summaries": bool(entry.get("supports_reasoning_summaries", True)),
        "input_modalities": modalities,
    }


def _nearest_effort(wanted: str, allowed: list[str]) -> str:
    if wanted in allowed or not allowed:
        return wanted
    rank = {e: i for i, e in enumerate(EFFORT_ORDER)}
    target = rank.get(wanted, rank["medium"])
    return min(allowed, key=lambda e: (abs(rank.get(e, target) - target), -rank.get(e, 0)))


class ModelSettings:
    def __init__(self, catalog: ModelCatalog, path: Path):
        self._catalog = catalog
        self._path = path
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ okuma
    def _overrides(self) -> dict:
        data = read_json(self._path, {})
        return data if isinstance(data, dict) else {}

    def spec(self, model: str) -> dict:
        slug = resolve_model(model)
        entry = self._catalog.entry(slug) or {"slug": slug}
        merged = {**defaults_from_catalog(entry), **self._overrides().get(slug, {})}
        return {"id": slug, **merged}

    def all(self, include_disabled: bool = True) -> list[dict]:
        specs = [self.spec(m) for m in self._catalog.models()]
        return specs if include_disabled else [s for s in specs if s["enabled"]]

    # ------------------------------------------------------------------ yazma
    def update(self, model: str, changes: dict) -> dict:
        slug = resolve_model(model)
        clean = {}
        for key, value in (changes or {}).items():
            if key not in EDITABLE:
                raise InvalidInput(f"Değiştirilemez alan: {key} ({', '.join(EDITABLE)})")
            if value is None:
                clean[key] = None
                continue
            if EDITABLE[key] is int:
                value = int(value)
                if value <= 0:
                    raise InvalidInput(f"`{key}` pozitif olmalı")
            elif not isinstance(value, EDITABLE[key]):
                raise InvalidInput(f"`{key}` {EDITABLE[key].__name__} olmalı")
            clean[key] = value
        if clean.get("default_verbosity") not in (None, *VERBOSITY):
            raise InvalidInput(f"default_verbosity: {', '.join(VERBOSITY)}")
        for effort in [clean.get("default_effort"), *(clean.get("efforts") or [])]:
            if effort is not None and effort not in EFFORT_ORDER:
                raise InvalidInput(f"Geçersiz effort: {effort} ({', '.join(EFFORT_ORDER)})")
        with self._lock:
            data = self._overrides()
            current = {**data.get(slug, {}), **clean}
            data[slug] = {k: v for k, v in current.items() if v is not None}
            write_json(self._path, data)
        return self.spec(slug)

    def reset(self, model: str) -> dict:
        slug = resolve_model(model)
        with self._lock:
            data = self._overrides()
            data.pop(slug, None)
            write_json(self._path, data)
        return self.spec(slug)

    # ------------------------------------------------------------------ politika
    def apply(self, request: dict) -> dict:
        """Ayarları Responses isteğine uygular; izin dışı girdi için InvalidInput."""
        spec = self.spec(request.get("model") or "")
        if not spec["enabled"]:
            raise InvalidInput(f"Model kapalı: {spec['id']}")
        out = dict(request)
        reasoning = dict(out.get("reasoning") or {})
        reasoning["effort"] = _nearest_effort(reasoning.get("effort") or spec["default_effort"],
                                              spec["efforts"])
        if not spec["reasoning_summaries"]:
            reasoning.pop("summary", None)
        out["reasoning"] = reasoning
        limit = spec.get("max_output_tokens")
        if limit:
            out["max_output_tokens"] = min(int(out.get("max_output_tokens") or limit), limit)
        text = dict(out.get("text") or {})
        if spec["supports_verbosity"]:
            text.setdefault("verbosity", spec["default_verbosity"])
        else:
            text.pop("verbosity", None)
        if text:
            out["text"] = text
        kinds = _input_kinds(out.get("input") or [])
        if "input_image" in kinds and not spec["vision"]:
            raise InvalidInput(f"{spec['id']} görsel girdisini desteklemiyor (vision kapalı)")
        if "input_file" in kinds and not spec["files"]:
            raise InvalidInput(f"{spec['id']} dosya girdisine kapalı")
        tools = out.get("tools") or []
        if tools:
            if not spec["web_search"]:
                tools = [t for t in tools if t.get("type") != "web_search"]
            if not spec["tools"] and any(t.get("type") in ("function", "custom") for t in tools):
                raise InvalidInput(f"{spec['id']} için araç çağrısı kapalı")
            out["tools"] = tools or None
        if out.get("parallel_tool_calls") and not spec["parallel_tool_calls"]:
            out["parallel_tool_calls"] = False
        return out


def _input_kinds(items: list) -> set[str]:
    return {part.get("type") for item in items if isinstance(item, dict)
            for part in (item.get("content") if isinstance(item.get("content"), list) else [])
            if isinstance(part, dict)}
