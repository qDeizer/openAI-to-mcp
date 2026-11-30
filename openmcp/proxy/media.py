"""OpenAI uyumlu medya uçları: görsel üretme/düzenleme, seslendirme, transkripsiyon.

    POST /v1/images/generations     {prompt, n, size, quality, background, output_format,
                                     output_compression, response_format: b64_json|url}
    POST /v1/images/edits           multipart (image / image[], prompt, …) ya da
                                    JSON {images: [{image_url}], prompt, …}
    POST /v1/images/animations      {prompt, frames, frame_delay, images?} → animasyonlu GIF
    GET  /v1/images                 galeri (?limit, ?q)   ·   GET|DELETE /v1/images/{ad}
    POST /v1/audio/speech           {input, voice, instructions, speed, response_format}
    POST /v1/audio/transcriptions   multipart (file, model, language, prompt, response_format)
    POST /v1/audio/translations     multipart (file) → İngilizce metin
    GET  /v1/audio/voices           ses listesi
"""
from __future__ import annotations

import base64
import mimetypes
import time

from openmcp.audio import codec
from openmcp.audio.realtime import DEFAULT_VOICE, VOICE_ALIASES, VOICES
from openmcp.config import DEFAULT_IMAGE_MODEL
from openmcp.container import Container
from openmcp.errors import InvalidInput
from openmcp.web.http_app import Request, Response, Router

_FORMAT_ALIASES = {"jpg": "jpeg"}


def base_url(r: Request) -> str:
    proto = r.headers.get("x-forwarded-proto") or "http"
    return f"{proto}://{r.headers.get('x-forwarded-host') or r.headers.get('host') or '127.0.0.1'}"


def _fields(r: Request) -> tuple[dict, list[str]]:
    """JSON ya da multipart gövdeden (alanlar, data URL olarak görseller)."""
    if not r.is_multipart:
        body = r.json()
        images = []
        for item in body.get("images") or body.get("image") or []:
            url = item.get("image_url") if isinstance(item, dict) else item
            url = url.get("url") if isinstance(url, dict) else url
            if url:
                images.append(str(url))
        return body, images
    form = r.form()
    body = {name: parts[0].text for name, parts in form.items() if parts[0].filename is None}
    images = [f"data:{p.content_type or 'image/png'};base64," + base64.b64encode(p.data).decode()
              for key in ("image", "image[]") for p in form.get(key, []) if p.data]
    return body, images


def register(c: Container):
    def produce(r: Request, body: dict, references: list[str]) -> Response:
        if not str(body.get("prompt") or "").strip():
            raise InvalidInput("`prompt` gerekli")
        fmt = str(body.get("output_format") or body.get("format") or "png").lower()
        spec = c.images.build_spec({
            "prompt": body["prompt"], "n": body.get("n") or 1, "size": body.get("size") or "auto",
            "quality": {"standard": "medium", "hd": "high"}.get(body.get("quality"),
                                                                  body.get("quality") or "auto"),
            "background": body.get("background") or "auto",
            "format": _FORMAT_ALIASES.get(fmt, fmt),
            "compression": body.get("output_compression"), "references": references,
            "frames": body.get("frames"), "frame_delay": body.get("frame_delay"),
            "account": body.get("account") or body.get("user_account")})
        produced = c.images.produce(spec)
        as_url = body.get("response_format") == "url"
        data = []
        for item in produced["files"]:
            entry = {"revised_prompt": spec.prompt}
            if as_url:
                entry["url"] = f"{base_url(r)}/img/{item['name']}"
            else:
                path = c.gallery.path(item["name"])
                entry["b64_json"] = base64.b64encode(path.read_bytes()).decode() if path else ""
            data.append(entry)
        return Response.json({"created": int(time.time()), "data": data,
                              "model": DEFAULT_IMAGE_MODEL, "output_format": spec.format,
                              "size": spec.size, "quality": spec.quality,
                              "background": spec.background,
                              "usage": {"seconds": produced["seconds"]}})

    def generations(r: Request) -> Response:
        body, images = _fields(r)
        return produce(r, body, images)

    def edits(r: Request) -> Response:
        body, images = _fields(r)
        if not images:
            raise InvalidInput("Düzenleme için en az bir `image` gerekli")
        return produce(r, body, images)

    def animations(r: Request) -> Response:
        body, images = _fields(r)
        return produce(r, {**body, "output_format": "gif"}, images)

    def gallery(r: Request) -> Response:
        try:
            limit = max(1, min(500, int(r.arg("limit", "40"))))
        except ValueError:
            raise InvalidInput("`limit` sayı olmalı") from None
        items = c.gallery.items(limit, r.arg("q"))
        return Response.json({"object": "list", "data": [
            {**item, "url": f"{base_url(r)}/img/{item['name']}"} for item in items]})

    def delete_image(r: Request) -> Response:
        if not c.gallery.delete(r.params["name"]):
            return Response.json({"error": {"message": "bulunamadı"}}, 404)
        return Response.json({"deleted": True, "name": r.params["name"]})

    # ------------------------------------------------------------------ ses
    def speech(r: Request) -> Response:
        body = r.json()
        fmt = str(body.get("response_format") or "mp3").lower()
        if fmt not in codec.OUTPUT_FORMATS:
            raise InvalidInput(f"response_format: {', '.join(codec.OUTPUT_FORMATS)}")
        result = c.audio.speak(str(body.get("input") or ""), voice=body.get("voice") or DEFAULT_VOICE,
                               instructions=body.get("instructions"), speed=body.get("speed"),
                               account=body.get("account"))
        audio, mime = codec.encode(result["pcm"], fmt)
        return Response(200, audio, mime, {"X-Audio-Seconds": str(result["seconds"])})

    def transcribe(r: Request, *, translate: bool = False) -> Response:
        form = r.form()
        upload = (form.get("file") or [None])[0]
        if upload is None or not upload.data:
            raise InvalidInput("`file` gerekli")
        field = {k: v[0].text for k, v in form.items() if v[0].filename is None}
        pcm, rate = codec.to_pcm(upload.data, upload.filename)
        result = c.audio.listen(pcm, rate=rate, language=None if translate else field.get("language"),
                                prompt=field.get("prompt"), model=field.get("model"))
        text = result["text"]
        if translate:
            text = c.chat.translate(text)
        fmt = field.get("response_format") or "json"
        if fmt == "text":
            return Response(200, text.encode(), "text/plain; charset=utf-8")
        if fmt in ("srt", "vtt"):
            return Response(200, subtitles(text, result["seconds"], fmt).encode(),
                            "text/plain; charset=utf-8")
        usage = {"type": "duration", "seconds": result["seconds"]}
        if fmt == "verbose_json":
            return Response.json({"task": "translate" if translate else "transcribe",
                                  "language": "english" if translate else (field.get("language") or ""),
                                  "duration": result["seconds"], "text": text,
                                  "segments": [{"id": 0, "start": 0.0, "end": result["seconds"],
                                                "text": text}], "usage": usage})
        return Response.json({"text": text, "usage": usage})

    def voices(r: Request) -> Response:
        return Response.json({"voices": [{"id": v, "name": v} for v in VOICES],
                              "aliases": VOICE_ALIASES, "default": DEFAULT_VOICE,
                              "formats": list(codec.OUTPUT_FORMATS)})

    def gallery_image(r: Request) -> Response:
        path = c.gallery.path(r.params["name"])
        if not path:
            return Response.json({"error": {"message": "bulunamadı"}}, 404)
        response = Response.file(path)
        response.content_type = mimetypes.guess_type(path.name)[0] or "image/png"
        return response

    def register_routes(router: Router) -> None:
        for prefix in ("/v1", ""):
            router.add("POST", f"{prefix}/images/generations", generations)
            router.add("POST", f"{prefix}/images/edits", edits)
            router.add("POST", f"{prefix}/images/animations", animations)
            router.add("GET", f"{prefix}/images", gallery)
            router.add("DELETE", f"{prefix}/images/{{name}}", delete_image)
            router.add("POST", f"{prefix}/audio/speech", speech)
            router.add("POST", f"{prefix}/audio/transcriptions", transcribe)
            router.add("POST", f"{prefix}/audio/translations", lambda r: transcribe(r, translate=True))
            router.add("GET", f"{prefix}/audio/voices", voices)
        router.add("GET", "/v1/images/{name}", gallery_image)
    return register_routes


def subtitles(text: str, seconds: float, fmt: str) -> str:
    def stamp(t: float) -> str:
        h, rem = divmod(t, 3600)
        m, s = divmod(rem, 60)
        sep = "," if fmt == "srt" else "."
        return f"{int(h):02d}:{int(m):02d}:{int(s):02d}{sep}{int((s % 1) * 1000):03d}"
    cue = f"{stamp(0)} --> {stamp(seconds)}\n{text.strip()}\n"
    return f"1\n{cue}" if fmt == "srt" else f"WEBVTT\n\n{cue}"
