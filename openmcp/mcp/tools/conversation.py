"""Metin araçları: sohbet, araştırma, ajan, kota, modeller."""
from __future__ import annotations

from openmcp.codex.cli import SANDBOXES
from openmcp.codex.responses import TRANSPORTS
from openmcp.config import DEFAULT_CHAT_MODEL
from openmcp.container import Container
from openmcp.mcp.protocol import Tool, schema
from openmcp.proxy import anthropic
from openmcp.proxy.models import llm_info
from openmcp.proxy.openai_chat import text_options
from openmcp.util.media import content_part

EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"]
ACCOUNT = {"type": "string", "description": "Hesap kimliği (account_status). Boşsa etkin hesap."}


def tools(c: Container) -> list[Tool]:
    def chat(args: dict) -> dict:
        tools = list(args.get("tools") or [])
        if args.get("web_search"):
            tools.append({"type": "web_search"})
        attachments = [content_part(s, allow_paths=c.allows_local_paths)
                       for s in [*(args.get("images") or []), *(args.get("files") or [])]]
        return c.chat.chat(args["prompt"], account=args.get("account"), system=args.get("system"),
                           model=args.get("model") or DEFAULT_CHAT_MODEL, effort=args.get("effort"),
                           history=args.get("history"), tools=tools or None,
                           transport=args.get("transport") or "auto", attachments=attachments,
                           max_output_tokens=args.get("max_output_tokens"),
                           text=text_options(args))

    def research(args: dict) -> dict:
        result = c.chat.research(args["query"], depth=args.get("depth") or "deep",
                                 model=args.get("model") or DEFAULT_CHAT_MODEL,
                                 account=args.get("account"))
        return {k: result.get(k) for k in ("text", "results", "sources", "source_count", "usage")}

    def web_search(args: dict) -> dict:
        kwargs = {"max_results": int(args.get("max_results") or 5), "account": args.get("account")}
        if args.get("model"):
            kwargs["model"] = args["model"]
        return c.chat.search(args["query"], **kwargs)

    def model_settings(args: dict) -> dict:
        action = args.get("action") or "get"
        if action == "set":
            return c.model_settings.update(args["model"], args.get("changes") or {})
        if action == "reset":
            return c.model_settings.reset(args["model"])
        return c.model_settings.spec(args["model"])

    def agent(args: dict) -> dict:
        result = c.agent.run(args["prompt"], cwd=args.get("cwd"), model=args.get("model"),
                             effort=args.get("effort"), sandbox=args.get("sandbox") or "read-only",
                             session=args.get("session"), images=args.get("images"),
                             timeout=float(args.get("timeout") or 900))
        return {k: result[k] for k in ("text", "thread_id", "usage", "seconds")}

    return [
        Tool("chat", "LLM sohbeti (API'deki chat completions ile aynı yetenekler): görsel ve dosya "
             "(PDF vb.) girdisi, araç çağrısı, effort, max_output_tokens, JSON schema çıktısı, "
             "verbosity, web araması. Çok turlu bağlam için dönen `history`i sonraki çağrıya ver.",
             schema({"prompt": {"type": "string"}, "system": {"type": "string"},
                     "images": {"type": "array", "items": {"type": "string"},
                                "description": "Görseller: URL, data URL ya da mutlak yol"},
                     "files": {"type": "array", "items": {"type": "string"},
                               "description": "Dosyalar (PDF vb.): URL, data URL ya da mutlak yol"},
                     "max_output_tokens": {"type": "integer", "minimum": 1},
                     "response_format": {"type": "object", "description":
                                         "{type: json_object} ya da {type: json_schema, json_schema: "
                                         "{name, schema, strict}}"},
                     "verbosity": {"type": "string", "enum": ["low", "medium", "high"]},
                     "web_search": {"type": "boolean", "default": False},
                     "model": {"type": "string", "default": DEFAULT_CHAT_MODEL},
                     "effort": {"type": "string", "enum": EFFORTS},
                     "history": {"type": "array", "items": {"type": "object"},
                                 "description": "[{role: user|assistant, text}]"},
                     "tools": {"type": "array", "items": {"type": "object"}},
                     "transport": {"type": "string", "enum": list(TRANSPORTS), "default": "auto"},
                     "account": ACCOUNT}, ["prompt"]),
             chat),
        Tool("web_search", "Hızlı web araması: kaynak listesi (başlık, URL, alıntı) ve kısa yanıt.",
             schema({"query": {"type": "string"},
                     "max_results": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
                     "model": {"type": "string"}, "account": ACCOUNT}, ["query"]),
             web_search),
        Tool("research", "Derin araştırma: web'de çok kaynak tarar, kaynakçalı rapor yazar "
             "(`deep`, dakikalar sürebilir) ya da kısa kaynaklı yanıt (`quick`).",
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
        Tool("usage", "Kalan kullanım: plan, 5 saatlik ve haftalık pencerede kalan yüzde, "
             "yenilenme zamanı, kredi ve tek satır özet.",
             schema({"account": ACCOUNT, "fresh": {"type": "boolean", "default": False}}),
             lambda args: c.usage.usage(args.get("account"), fresh=bool(args.get("fresh")))),
        Tool("count_tokens", "Yaklaşık token sayımı (Anthropic `messages/count_tokens` ile aynı).",
             schema({"messages": {"type": "array", "items": {"type": "object"}},
                     "system": {"type": "string"}, "tools": {"type": "array"}}, ["messages"]),
             lambda args: anthropic.count_tokens(args)),
        Tool("models", "Modeller ve yetenekleri: vision, dosya, araç, effort seviyeleri, bağlam "
             "penceresi, çıktı sınırı (9router `models/info` biçimi).",
             schema({"model": {"type": "string", "description": "Boşsa hepsi"}}),
             lambda args: llm_info(c.model_settings.spec(args["model"])) if args.get("model")
             else {"models": [llm_info(s) for s in c.model_settings.all()]}),
        Tool("model_settings", "Model ayarlarını okur/değiştirir/sıfırlar. `changes`: enabled, "
             "default_effort, efforts, max_output_tokens, context_window, default_verbosity, "
             "vision, files, tools, web_search, parallel_tool_calls, display_name.",
             schema({"model": {"type": "string"},
                     "action": {"type": "string", "enum": ["get", "set", "reset"], "default": "get"},
                     "changes": {"type": "object"}}, ["model"]),
             model_settings),
    ]
