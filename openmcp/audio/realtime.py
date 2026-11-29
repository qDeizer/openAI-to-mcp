"""Metinden sese (speak) ve sesten metne (listen) — GA Realtime WebSocket üzerinden.

WebRTC yolu (`wham/realtime/calls`) da yetki geçiyor ama ICE sunucuları her
ağdan erişilebilir değil; bu yüzden taşıma WebSocket.
"""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path

from openmcp.audio.codec import pcm_to_wav
from openmcp.errors import InvalidInput, UpstreamError
from openmcp.realtime.upstream import RealtimeUpstream

MODEL = "gpt-realtime"
TRANSCRIBE_MODEL = "gpt-4o-mini-transcribe"
TRANSCRIBE_MODELS = ("gpt-4o-mini-transcribe", "gpt-4o-transcribe", "whisper-1")
SAMPLE_RATE = 24000
VOICES = ("alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse", "marin", "cedar")
DEFAULT_VOICE = "marin"
VOICE_ALIASES = {"nova": "coral", "onyx": "ash", "fable": "ballad"}

# Yönerge olmadan model metni konuşma diline çevirip yorum katabiliyor (ölçüldü).
_READER_SESSION = ("Sen bir seslendirme motorusun. Sohbet etmez, soru sormaz, ekleme "
                   "yapmazsın; yalnızca verilen metni okursun.")
_READER_RESPONSE = ("Yalnızca verilen metni kelimesi kelimesine seslendir. Sohbet etme, "
                    "ekleme yapma, soru sorma, yorum katma.")
_CHUNK = 4800


class _Session:
    """Tek realtime WebSocket bağlantısı (kısa ömürlü: bir seslendirme ya da transkript)."""

    def __init__(self, upstream: RealtimeUpstream, account: str | None):
        self._ws = upstream.connect(f"model={MODEL}", account)
        self.receive(30)  # session.created

    def send(self, event: dict) -> None:
        self._ws.send(json.dumps(event, ensure_ascii=False))

    def receive(self, timeout: float) -> dict:
        try:
            event = json.loads(self._ws.recv(timeout=timeout))
        except TimeoutError:
            raise UpstreamError("realtime yanıt vermedi") from None
        if event.get("type") == "error":
            raise UpstreamError(str((event.get("error") or {}).get("message") or event))
        return event

    def __enter__(self) -> "_Session":
        return self

    def __exit__(self, *exc) -> None:
        self._ws.close()


def resolve_voice(voice: str | None) -> str:
    """OpenAI TTS ses adlarını realtime seslerine eşler (tts-1'deki nova/onyx/fable dahil)."""
    name = (voice or DEFAULT_VOICE).strip().lower()
    name = VOICE_ALIASES.get(name, name)
    if name not in VOICES:
        raise InvalidInput(f"Geçersiz ses: {voice} ({', '.join(VOICES)})")
    return name


class RealtimeAudio:
    def __init__(self, upstream: RealtimeUpstream):
        self._up = upstream

    def speak(self, text: str, *, voice: str = DEFAULT_VOICE, account: str | None = None,
              instructions: str | None = None, speed: float | None = None,
              timeout: float = 180) -> dict:
        """Metni 24 kHz mono PCM16'ya çevirir. Dönen sözlükte `pcm` ve `wav` baytları vardır.
        `instructions` üslup/ton (ör. "neşeli, hızlı"); okunan metin değişmez."""
        if not text or not text.strip():
            raise InvalidInput("`text` boş olamaz")
        voice = resolve_voice(voice)
        output: dict = {"voice": voice, "format": {"type": "audio/pcm", "rate": SAMPLE_RATE}}
        if speed:
            output["speed"] = max(0.25, min(1.5, float(speed)))
        session = _READER_SESSION + (f" Üslup: {instructions}" if instructions else "")
        with _Session(self._up, account) as rt:
            rt.send({"type": "session.update", "session": {
                "type": "realtime", "output_modalities": ["audio"], "instructions": session,
                "audio": {"output": output}}})
            rt.send({"type": "conversation.item.create", "item": {
                "type": "message", "role": "user", "content": [{
                    "type": "input_text",
                    "text": f"Yalnızca şu metni kelimesi kelimesine oku: «{text}»"}]}})
            rt.send({"type": "response.create", "response": {"instructions": _READER_RESPONSE}})
            pcm, response = self._collect_audio(rt, timeout)

        # Tek kaynak response.done içindeki transkript; delta'lar da toplanırsa metin iki kez birikir.
        transcript = "".join(part.get("transcript") or ""
                             for item in response.get("output") or []
                             for part in item.get("content") or [])
        return {"pcm": bytes(pcm), "wav": pcm_to_wav(bytes(pcm)), "audio_bytes": len(pcm),
                "seconds": round(len(pcm) / (2 * SAMPLE_RATE), 2),
                "transcript": transcript.strip(), "usage": response.get("usage") or {},
                "voice": voice}

    def listen(self, audio: bytes, *, rate: int = SAMPLE_RATE, account: str | None = None,
               language: str | None = None, prompt: str | None = None,
               model: str | None = None, timeout: float = 120) -> dict:
        """PCM16 mono sesi yazıya çevirir. Başka biçimler için önce `audio.codec.to_pcm`."""
        if not audio:
            raise InvalidInput("Ses verisi boş")
        transcription = {"model": model if model in TRANSCRIBE_MODELS else TRANSCRIBE_MODEL}
        if language:
            transcription["language"] = language
        if prompt:
            transcription["prompt"] = prompt
        with _Session(self._up, account) as rt:
            rt.send({"type": "session.update", "session": {
                "type": "realtime", "instructions": "Duyduğunu olduğu gibi yaz.",
                "audio": {"input": {"format": {"type": "audio/pcm", "rate": rate},
                                    "transcription": transcription, "turn_detection": None}}}})
            for i in range(0, len(audio), _CHUNK):
                rt.send({"type": "input_audio_buffer.append",
                         "audio": base64.b64encode(audio[i:i + _CHUNK]).decode("ascii")})
            rt.send({"type": "input_audio_buffer.commit"})
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                event = rt.receive(max(0.1, deadline - time.monotonic()))
                if event.get("type") == "conversation.item.input_audio_transcription.completed":
                    return {"text": event.get("transcript", ""), "usage": event.get("usage") or {},
                            "seconds": round(len(audio) / (2 * rate), 2),
                            "language": language, "model": transcription["model"]}
        raise UpstreamError("transkript zaman aşımına uğradı")

    @staticmethod
    def _collect_audio(rt: _Session, timeout: float) -> tuple[bytearray, dict]:
        pcm = bytearray()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            event = rt.receive(max(0.1, deadline - time.monotonic()))
            kind = event.get("type", "")
            if kind.endswith("audio.delta"):
                pcm.extend(base64.b64decode(event.get("delta", "")))
            elif kind == "response.done":
                return pcm, event.get("response") or {}
        raise UpstreamError("seslendirme zaman aşımına uğradı")


def save_wav(data: bytes, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path
