"""Metin araçları: sohbet, araştırma, ajan, kota, modeller."""
from __future__ import annotations

from openmcp.codex.cli import SANDBOXES
from openmcp.codex.responses import TRANSPORTS
from openmcp.config import DEFAULT_CHAT_MODEL
from openmcp.container import Container
from openmcp.mcp.protocol import Tool, schema

EFFORTS = ["low", "medium", "high", "xhigh"]
ACCOUNT = {"type": "string", "description": "Hesap kimliği (account_status). Boşsa etkin hesap."}


def tools(c: Container) -> list[Tool]:
    def chat(args: dict) -> dict:
        return c.chat.chat(args["prompt"], account=args.get("account"), system=args.get("system"),
                           model=args.get("model") or DEFAULT_CHAT_MODEL, effort=args.get("effort"),
                           history=args.get("history"), tools=args.get("tools"),
                           transport=args.get("transport") or "auto")

    def research(args: dict) -> dict:
        result = c.chat.research(args["query"], depth=args.get("depth") or "deep",
                                 model=args.get("model") or DEFAULT_CHAT_MODEL,
                                 account=args.get("account"))
        return {k: result[k] for k in ("text", "sources", "source_count", "usage")}

    def agent(args: dict) -> dict:
        result = c.agent.run(args["prompt"], cwd=args.get("cwd"), model=args.get("model"),
                             effort=args.get("effort"), sandbox=args.get("sandbox") or "read-only",
                             session=args.get("session"), images=args.get("images"),
                             timeout=float(args.get("timeout") or 900))
        return {k: result[k] for k in ("text", "thread_id", "usage", "seconds")}

    return [
        Tool("chat", "Metin sohbeti (Codex ucu). Çok turlu bağlam için dönen `history`i bir "
             "sonraki çağrıya ver. `tools` verilirse modelin araç çağrıları `tool_calls`ta döner.",
             schema({"prompt": {"type": "string"}, "system": {"type": "string"},
                     "model": {"type": "string", "default": DEFAULT_CHAT_MODEL},
                     "effort": {"type": "string", "enum": EFFORTS},
                     "history": {"type": "array", "items": {"type": "object"},
                                 "description": "[{role: user|assistant, text}]"},
                     "tools": {"type": "array", "items": {"type": "object"}},
                     "transport": {"type": "string", "enum": list(TRANSPORTS), "default": "auto"},
                     "account": ACCOUNT}, ["prompt"]),
             chat),
        Tool("research", "Web'de gerçekten arayarak araştırma. `deep` kapsamlı rapor + kaynakça, "
             "`quick` kısa yanıt.",
             schema({"query": {"type": "string"},
                     "depth": {"type": "string", "enum": ["quick", "deep"], "default": "deep"},
                     "model": {"type": "string", "default": DEFAULT_CHAT_MODEL},
                     "account": ACCOUNT}, ["query"]),
             research),
        Tool("agent", "Codex ajanı: dosya okur, komut çalıştırır, kod yazar. `session` ile önceki "
             "oturum sürdürülür.",
             schema({"prompt": {"type": "string"}, "cwd": {"type": "string"},
                     "model": {"type": "string"},
                     "effort": {"type": "string", "enum": EFFORTS},
                     "sandbox": {"type": "string", "enum": list(SANDBOXES), "default": "read-only"},
                     "session": {"type": "string"},
                     "images": {"type": "array", "items": {"type": "string"}},
                     "timeout": {"type": "integer", "default": 900}}, ["prompt"]),
             agent),
        Tool("usage", "Plan ve kota: 5 saatlik ve haftalık pencere, kredi, model erişimi.",
             schema({"account": ACCOUNT}),
             lambda args: c.usage.usage(args.get("account"))),
        Tool("models", "Kullanılabilir sohbet modelleri (canlı katalog + web takma adları).",
             schema({}),
             lambda args: {"models": c.models.advertised()}),
    ]
