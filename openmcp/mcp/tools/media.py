"""Medya araçları: görsel üretim/düzenleme/animasyon, galeri, seslendirme, transkripsiyon."""
from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

from openmcp.audio import codec
from openmcp.audio.realtime import DEFAULT_VOICE, VOICES, save_wav
from openmcp.container import Container
from openmcp.errors import InvalidInput
from openmcp.images.gif import LAYOUTS
from openmcp.mcp.protocol import Tool, ToolResult, schema
from openmcp.proxy.media import subtitles
from openmcp.util.media import decode_data_url, is_data_url

ACCOUNT = {"type": "string", "description": "Hesap kimliği. Boşsa etkin hesap."}
_IMAGE = {
    "prompt": {"type": "string"},
    "references": {"type": "array", "items": {"type": "string"},
                   "description": "Galeri adı, mutlak dosya yolu ya da data:image/...;base64,... "
                                  "(en fazla 16, toplam 64 MB)"},
    "size": {"type": "string", "default": "auto",
             "description": "auto ya da GENxYUK (kenar ≤3840, 16'nın katı, oran ≤3:1)"},
    "quality": {"type": "string", "enum": ["low", "medium", "high", "auto"], "default": "auto"},
    "background": {"type": "string", "enum": ["opaque", "transparent", "auto"], "default": "opaque"},
    "format": {"type": "string", "enum": ["png", "jpeg", "webp"], "default": "png"},
    "n": {"type": "integer", "minimum": 1, "maximum": 4, "default": 1},
    "account": ACCOUNT,
}
_ANIMATION = {k: v for k, v in _IMAGE.items() if k not in ("size", "format", "n")} | {
    "frames": {"type": "integer", "enum": sorted(LAYOUTS), "default": 9},
    "frame_delay": {"type": "integer", "minimum": 20, "maximum": 2000, "default": 120},
}


def tools(c: Container) -> list[Tool]:
    def image_result(produced: dict, spec_prompt: str) -> ToolResult:
        result = ToolResult.json({**produced, "prompt": spec_prompt})
        for item in produced["files"]:
            path = c.gallery.path(item["name"])
            if path:
                result.binary("image", path.read_bytes(),
                              mimetypes.guess_type(path.name)[0] or "image/png")
        return result

    def produce(args: dict, *, fmt: str | None = None, need_refs: bool = False) -> ToolResult:
        spec = c.images.build_spec({**args, "format": fmt or args.get("format") or "png"})
        if need_refs and not spec.references:
            raise InvalidInput("Düzenleme için en az bir referans gerekli")
        return image_result(c.images.produce(spec), spec.prompt)

    def list_gallery(args: dict) -> dict:
        limit = max(1, min(500, int(args.get("limit") or 40)))
        items = c.gallery.items(limit, str(args.get("query") or ""))
        return {"count": len(items), "items": items}

    def get_image(args: dict) -> ToolResult:
        path = c.gallery.path(str(args.get("name") or ""))
        if path is None:
            raise InvalidInput(f"Görsel yok: {args.get('name')}")
        data = path.read_bytes()
        return (ToolResult.json({"name": path.name, "bytes": len(data),
                                 "meta": c.gallery.meta(path.name)})
                .binary("image", data, mimetypes.guess_type(path.name)[0] or "image/png"))

    def speak(args: dict) -> ToolResult:
        fmt = str(args.get("format") or "wav").lower()
        result = c.audio.speak(args["text"], voice=args.get("voice") or DEFAULT_VOICE,
                               account=args.get("account"), instructions=args.get("instructions"),
                               speed=args.get("speed"))
        audio, mime = codec.encode(result.pop("pcm"), fmt)
        result.pop("wav", None)
        name = Path(str(args.get("name") or "speech")).stem + "." + fmt
        path = save_wav(audio, c.settings.data_dir / "audio" / name)
        return ToolResult.json({**result, "path": str(path), "format": fmt}).binary("audio", audio, mime)

    def listen(args: dict) -> dict:
        data, filename = _audio_source(str(args["audio"]))
        pcm, rate = codec.to_pcm(data, filename)
        result = c.audio.listen(pcm, rate=rate, account=args.get("account"),
                                language=None if args.get("translate") else args.get("language"),
                                prompt=args.get("prompt"), model=args.get("model"))
        if args.get("translate"):
            result["text"] = c.chat.translate(result["text"], str(args.get("target") or "English"))
        if args.get("response_format") in ("srt", "vtt"):
            result["subtitles"] = subtitles(result["text"], result["seconds"], args["response_format"])
        return result

    def delete_image(args: dict) -> dict:
        name = str(args.get("name") or "")
        if not c.gallery.delete(name):
            raise InvalidInput(f"Görsel yok: {name}")
        return {"ok": True, "deleted": name}

    return [
        Tool("generate_image", "İstemden görsel üretir; dosyayı galeriye kaydeder ve görseli döndürür.",
             schema(_IMAGE, ["prompt"]), lambda a: produce(a)),
        Tool("edit_image", "Referans görselleri istemdeki değişiklikle düzenler.",
             schema(_IMAGE, ["prompt", "references"]), lambda a: produce(a, need_refs=True)),
        Tool("animate_image", "Model tek bir sprite sheet çizer, kareler yerelde animasyonlu "
             "GIF'e kodlanır. Referans verilirse var olan görsel canlandırılır.",
             schema(_ANIMATION, ["prompt"]), lambda a: produce(a, fmt="gif")),
        Tool("list_gallery", "Kayıtlı görselleri listeler (yeniden eskiye).",
             schema({"limit": {"type": "integer", "default": 40},
                     "query": {"type": "string", "description": "İstemde ya da adda ara"}}),
             list_gallery),
        Tool("get_image", "Galerideki görseli ve metasını döndürür.",
             schema({"name": {"type": "string"}}, ["name"]), get_image),
        Tool("delete_image", "Galeriden görseli siler.",
             schema({"name": {"type": "string"}}, ["name"]), delete_image),
        Tool("speak", "Metni sese çevirir (TTS); dosyayı kaydeder ve sesi MCP içeriği olarak döndürür.",
             schema({"text": {"type": "string"},
                     "voice": {"type": "string", "enum": list(VOICES), "default": DEFAULT_VOICE},
                     "format": {"type": "string", "enum": list(codec.OUTPUT_FORMATS), "default": "wav"},
                     "speed": {"type": "number", "minimum": 0.25, "maximum": 1.5},
                     "name": {"type": "string", "description": "Dosya adı (uzantısız)"},
                     "instructions": {"type": "string", "description": "Üslup/ton"},
                     "account": ACCOUNT}, ["text"]),
             speak),
        Tool("listen", "Sesi yazıya çevirir (STT). WAV/MP3/OGG/M4A/WEBM: dosya yolu, data URL "
             "ya da base64.",
             schema({"audio": {"type": "string"}, "language": {"type": "string"},
                     "prompt": {"type": "string", "description": "Bağlam/özel isimler"},
                     "model": {"type": "string", "enum": ["gpt-4o-mini-transcribe",
                                                          "gpt-4o-transcribe", "whisper-1"]},
                     "response_format": {"type": "string", "enum": ["json", "srt", "vtt"],
                                         "default": "json"},
                     "translate": {"type": "boolean", "default": False,
                                   "description": "Transkripti `target` diline çevir (translations)"},
                     "target": {"type": "string", "default": "English"},
                     "account": ACCOUNT}, ["audio"]),
             listen),
    ]


def _audio_source(source: str) -> tuple[bytes, str | None]:
    """Ses girdisi: data URL, dosya yolu ya da çıplak base64 → (baytlar, dosya adı)."""
    if is_data_url(source):
        return decode_data_url(source)[0], None
    path = Path(source).expanduser()
    if len(source) < 1024 and path.is_file():
        return path.read_bytes(), path.name
    try:
        return base64.b64decode(source, validate=True), None
    except ValueError:
        raise InvalidInput(f"Ses dosyası yok: {source[:120]}") from None
