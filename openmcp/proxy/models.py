"""Model listesi, bilgisi ve ayarları (9router `/v1/models` + `/v1/models/info` biçimi).

    GET    /v1/models                 OpenAI listesi + yetenekler (kapalı modeller gizli)
    GET    /v1/models/info            tüm türler: llm, image, tts, stt, webSearch, realtime, live
    GET    /v1/models/{id}            tek modelin ayarları ve yetenekleri
    GET    /v1/models/{id}/settings   ayarlar
    PUT    /v1/models/{id}/settings   {default_effort, efforts, max_output_tokens, vision, …}
    DELETE /v1/models/{id}/settings   katalog varsayılanına dön
"""
from __future__ import annotations

import time

from openmcp.audio import codec
from openmcp.audio.realtime import TRANSCRIBE_MODELS, VOICES
from openmcp.codex.chat import SEARCH_MODEL
from openmcp.codex.models import WEB_TO_CODEX
from openmcp.config import DEFAULT_IMAGE_MODEL
from openmcp.container import Container
from openmcp.realtime.live import DEFAULT_LIVE_MODEL, LIVE_VOICES, REALTIME_MODEL
from openmcp.web.http_app import Request, Response, Router

KIND_ENDPOINT = {
    "llm": "/v1/chat/completions", "image": "/v1/images/generations", "tts": "/v1/audio/speech",
    "stt": "/v1/audio/transcriptions", "webSearch": "/v1/search", "deepResearch": "/v1/research",
    "realtime": "/v1/realtime", "live": "/v1/live/sessions",
}


def llm_info(spec: dict) -> dict:
    """Ayar kaydı → 9router model bilgisi."""
    return {
        "id": spec["id"], "object": "model", "name": spec.get("display_name") or spec["id"],
        "kind": "llm", "owned_by": "openai", "endpoint": KIND_ENDPOINT["llm"],
        "enabled": spec["enabled"], "description": spec.get("description", ""),
        "contextWindow": spec.get("context_window"), "maxContextWindow": spec.get("max_context_window"),
        "capabilities": {"vision": spec["vision"], "files": spec["files"], "tools": spec["tools"],
                         "parallel_tool_calls": spec["parallel_tool_calls"],
                         "web_search": spec["web_search"], "reasoning": bool(spec["efforts"]),
                         "reasoning_summaries": spec["reasoning_summaries"],
                         "verbosity": spec["supports_verbosity"], "json_schema": True,
                         "streaming": True},
        "params": {"reasoning_effort": {"values": spec["efforts"], "default": spec["default_effort"]},
                   "verbosity": {"values": ["low", "medium", "high"],
                                 "default": spec["default_verbosity"]},
                   "max_output_tokens": spec.get("max_output_tokens")},
        "settingsUrl": f"/v1/models/{spec['id']}/settings",
    }


def media_infos() -> list[dict]:
    def entry(id_, kind, **extra):
        return {"id": id_, "object": "model", "name": id_, "kind": kind, "owned_by": "openai",
                "endpoint": KIND_ENDPOINT[kind], **extra}
    return [
        entry(DEFAULT_IMAGE_MODEL, "image", capabilities={"edit": True, "gif": True, "transparent": True},
              params={"size": "auto | GENxYUK", "quality": ["low", "medium", "high", "auto"],
                      "output_format": ["png", "jpeg", "webp"], "n": [1, 4]}),
        entry("gpt-4o-mini-tts", "tts", voicesUrl="/v1/audio/voices",
              params={"voice": list(VOICES), "response_format": list(codec.OUTPUT_FORMATS),
                      "speed": [0.25, 1.5]}),
        *[entry(m, "stt", params={"response_format": ["json", "text", "verbose_json", "srt", "vtt"]})
          for m in TRANSCRIBE_MODELS],
        entry(SEARCH_MODEL, "webSearch", maxResults=20),
        entry("deep-research", "deepResearch", params={"depth": ["deep", "quick"], "stream": True}),
        entry(REALTIME_MODEL, "realtime", capabilities={"tools": True, "audio": True, "webrtc": True},
              params={"voice": list(VOICES)}),
        entry(DEFAULT_LIVE_MODEL, "live", capabilities={"delegation": ["server", "client"]},
              params={"voice": list(LIVE_VOICES)}),
    ]


def register(c: Container):
    def models(r: Request) -> Response:
        now = int(time.time())
        specs = c.model_settings.all(include_disabled=False)
        data = [{**llm_info(s), "created": now} for s in specs]
        known = {s["id"] for s in c.model_settings.all()}
        data += [{"id": alias, "object": "model", "created": now, "owned_by": "openai",
                  "kind": "llm", "alias_of": target}
                 for alias, target in WEB_TO_CODEX.items() if target in known and alias not in known]
        return Response.json({"object": "list", "data": data})

    def info(r: Request) -> Response:
        llms = [llm_info(s) for s in c.model_settings.all()]
        return Response.json({"object": "list", "data": llms + media_infos()})

    def one(r: Request) -> Response:
        return Response.json(llm_info(c.model_settings.spec(r.params["id"])))

    def settings(r: Request) -> Response:
        model = r.params["id"]
        if r.method == "PUT":
            return Response.json(c.model_settings.update(model, r.json()))
        if r.method == "DELETE":
            return Response.json(c.model_settings.reset(model))
        return Response.json(c.model_settings.spec(model))

    def register_routes(router: Router) -> None:
        for prefix in ("/v1", ""):
            router.add("GET", f"{prefix}/models", models)
            router.add("GET", f"{prefix}/models/info", info)
            router.add("GET", f"{prefix}/models/{{id}}/settings", settings)
            router.add("PUT", f"{prefix}/models/{{id}}/settings", settings)
            router.add("DELETE", f"{prefix}/models/{{id}}/settings", settings)
            router.add("GET", f"{prefix}/models/{{id}}", one)
    return register_routes
