"""Metinden sese (speak) ve sesten metne (listen) — `wss://api.openai.com/v1/realtime`.

WebRTC yolu (`wham/realtime/calls`) da yetki geçiyor ama ICE sunucuları her
ağdan erişilebilir değil; bu yüzden taşıma WebSocket.
"""
from __future__ import annotations

import base64
import io
import json
import time
import wave
from pathlib import Path

from openmcp.auth import AuthService
from openmcp.codex.attestation import AttestationStrategy
from openmcp.errors import InvalidInput, TransportUnavailable, UpstreamError
from openmcp.transport.identity import CLI

REALTIME_URL = "wss://api.openai.com/v1/realtime"
MODEL = "gpt-realtime"
TRANSCRIBE_MODEL = "gpt-4o-mini-transcribe"
SAMPLE_RATE = 24000
VOICES = ("alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse", "marin", "cedar")
DEFAULT_VOICE = "marin"

# Yönerge olmadan model metni konuşma diline çevirip yorum katabiliyor (ölçüldü).
_READER_SESSION = ("Sen bir seslendirme motorusun. Sohbet etmez, soru sormaz, ekleme "
                   "yapmazsın; yalnızca verilen metni okursun.")
_READER_RESPONSE = ("Yalnızca verilen metni kelimesi kelimesine seslendir. Sohbet etme, "
                    "ekleme yapma, soru sorma, yorum katma.")
_CHUNK = 4800


def pcm_to_wav(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def wav_to_pcm(data: bytes) -> tuple[bytes, int]:
    """WAV → (mono PCM16, örnekleme hızı)."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if w.getsampwidth() != 2 or w.getnchannels() != 1:
                raise InvalidInput("Ses 16 bit mono WAV olmalı")
            return w.readframes(w.getnframes()), w.getframerate()
    except wave.Error as exc:
        raise InvalidInput(f"WAV okunamadı: {exc}") from None


class _Session:
    """Tek realtime WebSocket bağlantısı."""

    def __init__(self, auth: AuthService, account: str | None,
                 app_session_id: str | None = None):
        try:
            from websockets.sync.client import connect
        except ImportError:
            raise TransportUnavailable("realtime için `pip install websockets` gerekli") from None
        creds = auth.credentials(account)
        headers = creds.auth_headers() + [("originator", CLI.originator),
                                          ("user-agent", CLI.user_agent)]
        # Gerçek istemci realtime sideband WebSocket'lerinde de `x-oai-attestation` taşır
        # (kayıt: api.openai.com/v1/live/<id> ilk 10/10 örnekte başlık var).
        if creds.is_chatgpt:
            value = AttestationStrategy(
                app_session_id=app_session_id or "unknown-session").header(chatgpt_auth=True)
            if value:
                headers.append(("x-oai-attestation", value))
        if creds.cookies:
            headers.append(("cookie", creds.cookie_header()))
        try:
            self._ws = connect(f"{REALTIME_URL}?model={MODEL}", additional_headers=headers,
                               user_agent_header=None, open_timeout=30, max_size=None)
        except Exception as exc:  # websockets farklı türlerde handshake hatası fırlatır
            raise UpstreamError(f"realtime bağlanamadı: {exc}") from None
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


class RealtimeAudio:
    def __init__(self, auth: AuthService, app_session_id: str | None = None):
        self._auth = auth
        self._app_session_id = app_session_id

    def speak(self, text: str, *, voice: str = DEFAULT_VOICE, account: str | None = None,
              instructions: str | None = None, timeout: float = 180) -> dict:
        """Metni 24 kHz mono WAV'a çevirir. Dönen sözlükte `wav` baytları da vardır."""
        if not text.strip():
            raise InvalidInput("`text` boş olamaz")
        if voice not in VOICES:
            raise InvalidInput(f"Geçersiz ses: {voice} ({', '.join(VOICES)})")
        with _Session(self._auth, account, self._app_session_id) as rt:
            rt.send({"type": "session.update", "session": {
                "type": "realtime", "instructions": instructions or _READER_SESSION,
                "audio": {"output": {"voice": voice,
                                     "format": {"type": "audio/pcm", "rate": SAMPLE_RATE}}}}})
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
        return {"wav": pcm_to_wav(bytes(pcm)), "audio_bytes": len(pcm),
                "seconds": round(len(pcm) / (2 * SAMPLE_RATE), 2),
                "transcript": transcript.strip(), "usage": response.get("usage") or {},
                "voice": voice}

    def listen(self, audio: bytes, *, rate: int = SAMPLE_RATE, account: str | None = None,
               language: str | None = None, timeout: float = 60) -> dict:
        """PCM16 mono sesi yazıya çevirir. WAV için önce `wav_to_pcm` kullan."""
        if not audio:
            raise InvalidInput("Ses verisi boş")
        transcription = {"model": TRANSCRIBE_MODEL, **({"language": language} if language else {})}
        with _Session(self._auth, account, self._app_session_id) as rt:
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
                            "seconds": round(len(audio) / (2 * rate), 2)}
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
