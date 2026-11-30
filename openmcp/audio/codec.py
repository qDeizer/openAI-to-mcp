"""Ses biçimi dönüşümleri: her girdi → 24 kHz mono PCM16, PCM16 → istenen çıktı biçimi.

WAV (16 bit, mono/stereo) saf Python ile işlenir; MP3/OGG/OPUS/M4A/WEBM/FLAC ve
WAV dışı çıktılar `ffmpeg` gerektirir (`OPENMCP_FFMPEG` ya da PATH).
"""
from __future__ import annotations

import io
import os
import shutil
import struct
import subprocess
import wave

from openmcp.errors import InvalidInput, OpenMCPError

SAMPLE_RATE = 24000
OUTPUT_FORMATS = {"wav": "audio/wav", "pcm": "audio/pcm", "mp3": "audio/mpeg",
                  "opus": "audio/ogg", "aac": "audio/aac", "flac": "audio/flac"}
_FFMPEG_OUT = {"mp3": ["-f", "mp3", "-b:a", "96k"], "opus": ["-c:a", "libopus", "-b:a", "48k", "-f", "ogg"],
               "aac": ["-c:a", "aac", "-b:a", "96k", "-f", "adts"], "flac": ["-f", "flac"]}


def ffmpeg_path() -> str | None:
    found = os.environ.get("OPENMCP_FFMPEG") or shutil.which("ffmpeg")
    if found:
        return found
    try:
        import imageio_ffmpeg  # isteğe bağlı
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _ffmpeg(args: list[str], data: bytes, timeout: float = 120) -> bytes:
    exe = ffmpeg_path()
    if not exe:
        raise InvalidInput("Bu ses biçimi için ffmpeg gerekli (OPENMCP_FFMPEG ya da PATH); "
                           "WAV ya da PCM kullanın")
    try:
        proc = subprocess.run([exe, "-hide_banner", "-loglevel", "error", *args], input=data,
                              capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OpenMCPError(f"ffmpeg çalışmadı: {exc}") from None
    if proc.returncode != 0 or not proc.stdout:
        raise InvalidInput("Ses çözülemedi: " + proc.stderr.decode("utf-8", "replace")[-300:])
    return proc.stdout


def _wav_pcm(data: bytes) -> tuple[bytes, int] | None:
    """16 bit WAV → (mono PCM16, hız); başka bir WAV türü için None."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            if w.getsampwidth() != 2 or w.getnchannels() not in (1, 2):
                return None
            frames, channels, rate = w.readframes(w.getnframes()), w.getnchannels(), w.getframerate()
    except (wave.Error, EOFError):
        return None
    if channels == 2:
        samples = struct.unpack(f"<{len(frames) // 2}h", frames)
        frames = struct.pack(f"<{len(samples) // 2}h",
                             *((samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2)))
    return frames, rate


def to_pcm(data: bytes, filename: str | None = None) -> tuple[bytes, int]:
    """Herhangi bir ses dosyası → (mono PCM16, örnekleme hızı)."""
    if not data:
        raise InvalidInput("Ses verisi boş")
    if (filename or "").lower().endswith((".pcm", ".raw")):
        return data, SAMPLE_RATE
    if data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        decoded = _wav_pcm(data)
        if decoded:
            # Realtime en fazla 24 kHz kabul eder; iPhone 44.1/48 kHz kaydeder (mobil Hermes).
            return (decoded[0] if decoded[1] == SAMPLE_RATE
                    else resample(decoded[0], decoded[1], SAMPLE_RATE)), SAMPLE_RATE
    pcm = _ffmpeg(["-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "pipe:1"], data)
    return pcm, SAMPLE_RATE


def resample(pcm: bytes, src: int, dst: int = SAMPLE_RATE) -> bytes:
    """Mono PCM16 doğrusal örnekleme hızı dönüşümü (konuşma için yeterli, bağımlılıksız)."""
    if src == dst or not pcm:
        return pcm
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm[:len(pcm) // 2 * 2])
    count = max(1, int(len(samples) * dst / src))
    step, last, out = src / dst, len(samples) - 1, []
    for i in range(count):
        pos = i * step
        j = int(pos)
        frac = pos - j
        a = samples[min(j, last)]
        b = samples[min(j + 1, last)]
        out.append(int(a + (b - a) * frac))
    return struct.pack(f"<{len(out)}h", *out)


def pcm_to_wav(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def encode(pcm: bytes, fmt: str = "wav", rate: int = SAMPLE_RATE) -> tuple[bytes, str]:
    """PCM16 → (baytlar, MIME). Biçimler: wav, pcm, mp3, opus, aac, flac."""
    fmt = (fmt or "wav").lower()
    if fmt not in OUTPUT_FORMATS:
        raise InvalidInput(f"Desteklenmeyen biçim: {fmt} ({', '.join(OUTPUT_FORMATS)})")
    if fmt == "pcm":
        return pcm, OUTPUT_FORMATS[fmt]
    wav = pcm_to_wav(pcm, rate)
    if fmt == "wav":
        return wav, OUTPUT_FORMATS[fmt]
    return _ffmpeg(["-i", "pipe:0", *_FFMPEG_OUT[fmt], "pipe:1"], wav), OUTPUT_FORMATS[fmt]
