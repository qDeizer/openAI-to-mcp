"""`x-oai-attestation` başlığının birebir üreticisi.

Codex masaüstü istemcisi (ChatGPT.exe 26.1120.6357.0 / Codex Desktop
0.171.0-alpha.13.2) her `/codex/responses` isteğine iki katmanlı bir atıf
başlığı ekliyor:

    başlık değeri : {"v":1,"s":<durum>,"t":"<payload>"}
    payload (`t`) : "v1." + padding'siz base64url(CBOR map)

İç CBOR gövdesi Electron tarafında (`early-bootstrap-*.js`, `t9()`), dış zarf
ise Rust çekirdeğinde (`codex-rs/app-server/src/attestation.rs`) üretiliyor.
Aşağıdaki kod her iki katmanı da kaynaktan çıkarıldığı gibi yeniden üretir;
`s=0,error_code=1` örnek kaydı bayt bayt eşleşir (`tests/test_attestation.py`).

Üretim anlamı: başlık, uygulamanın native DeviceCheck modülünden aldığı cihaz
kanıtını (`tokenBase64`, yalnız macOS arm64 üzerinde mevcut) taşır. Diğer
platformlarda native modül yüklenemediği için gövde `token` yerine
`error_code` taşır — yani başlık *üretiminin başarısız olduğunu* bildiren,
yine de biçimsel olarak geçerli bir zarf olur. İç `f` sinyalleri (dil, saat
dilimi, ekran ölçüsü, uygulama oturum kimliği) cihazı parmak izler.
"""
from __future__ import annotations

import base64
import json
import struct
from dataclasses import dataclass

# ---------------------------------------------------------------------- sabitler

BUNDLE_ID = "com.openai.codex"
SCHEMA_VERSION = 1

# İç CBOR `error_code` dalları (`t8`/handler): her biri farklı hata sınıfı.
ERROR_UNSUPPORTED_PLATFORM = 1   # platform darwin/win32 değil, ya da darwin değil
ERROR_UNSUPPORTED_ARCH = 2       # darwin ama arm64 değil
ERROR_NATIVE_UNSUPPORTED = 3     # native modül `supported=false`
ERROR_CALL_FAILED = 4            # modül yüklenemedi / generateToken hatası / token yok

# Dış zarf `s` durum kodları (`AppServerAttestationStatus::code`).
S_OK = 0
S_TIMEOUT = 1
S_REQUEST_FAILED = 2
S_REQUEST_CANCELED = 3
S_MALFORMED_RESPONSE = 4


# ---------------------------------------------------------------------- CBOR yazımı

def _head(major: int, n: int) -> bytes:
    """CBOR ilk baytı + uzunluk (JS `rn` ile aynı: 23/255/65535 eşikleri)."""
    if n < 24:
        return bytes([(major << 5) | n])
    if n <= 0xFF:
        return bytes([(major << 5) | 24, n])
    if n <= 0xFFFF:
        return bytes([(major << 5) | 25]) + n.to_bytes(2, "big")
    if n <= 0xFFFFFFFF:
        return bytes([(major << 5) | 26]) + n.to_bytes(4, "big")
    raise ValueError(f"CBOR uzunluğu çok büyük: {n}")


def _cbor_text(value: str) -> bytes:
    raw = value.encode("utf-8")
    return _head(3, len(raw)) + raw


def _cbor_uint(value: int) -> bytes:
    if not isinstance(value, int) or value < 0:
        raise ValueError(f"Geçersiz CBOR tamsayı: {value}")
    return _head(0, value)


def _cbor_float(value: float) -> bytes:
    """IEEE-754 double (JS `rr`: 0xfb + 8 bayt big-endian)."""
    return b"\xfb" + struct.pack(">d", value)


def _cbor_bytes(raw: bytes) -> bytes:
    return _head(2, len(raw)) + raw


def _cbor_uint_or_float(value) -> bytes:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return _cbor_uint(value)
    return _cbor_float(float(value))


# ---------------------------------------------------------------------- sinyaller

@dataclass(frozen=True)
class Signals:
    """`f` alanı: cihaz parmak izi. Alan sırası kaynakta sabit (0..6)."""

    preferred_languages: tuple[str, ...]
    locale: str
    timezone: str
    screen_size_sum: int
    screen_scale: int | float
    app_session_id: str
    schema_version: int = SCHEMA_VERSION


def encode_signals(signals: Signals) -> bytes:
    """`f` iç gövdesini (iç CBOR map) üretir."""
    langs = tuple(signals.preferred_languages)[:16]
    entries = [
        (0, _cbor_uint(signals.schema_version)),
        (1, _head(4, len(langs)) + b"".join(_cbor_text(x[:64]) for x in langs)),
        (2, _cbor_text(signals.locale[:64])),
        (3, _cbor_text(signals.timezone[:64])),
        (4, _cbor_uint(max(0, int(signals.screen_size_sum)))),
        (5, _cbor_uint_or_float(signals.screen_scale)),
        (6, _cbor_text(signals.app_session_id[:128])),
    ]
    body = b"".join(_cbor_uint(k) + v for k, v in entries)
    return _head(5, len(entries)) + body


# ---------------------------------------------------------------------- iç payload

def encode_payload(*, error_code: int | None = None, token: str | None = None,
                   bundle_id: str = BUNDLE_ID, signals: Signals | None = None,
                   latency_ms: float | None = None) -> str:
    """`t` alanını üretir: "v1." + base64url(CBOR map).

    `token` verilirse `token` alanı, aksi halde `error_code` alanı yazılır;
    ikisi birbirini dışlar (kaynakta `"token" in e` ile seçilir).
    """
    if (token is None) == (error_code is None):
        raise ValueError("token veya error_code alanlarından tam olarak biri gerekli")

    items: list[bytes] = []
    if token is not None:
        items.append(_cbor_text("token") + _cbor_text(token))
    else:
        items.append(_cbor_text("error_code") + _cbor_uint(error_code))
    items.append(_cbor_text("bundle_id") + _cbor_text(bundle_id))
    if signals is not None:
        items.append(_cbor_text("f") + _cbor_bytes(encode_signals(signals)))
    if latency_ms is not None:
        items.append(_cbor_text("t") + _cbor_float(float(latency_ms)))

    payload = _head(5, len(items)) + b"".join(items)
    encoded = base64.b64encode(payload).decode("ascii")
    encoded = encoded.replace("+", "-").replace("/", "_").rstrip("=")
    return "v1." + encoded


# ---------------------------------------------------------------------- dış zarf

def envelope(status: int = S_OK, token: str | None = None) -> str:
    """Rust `app_server_attestation_header_value` çıktısı.

    `s != 0` durumlarında `t` alanı hiç yazılmaz (serde
    `skip_serializing_if = "Option::is_none"`).
    """
    data: dict[str, object] = {"v": 1, "s": int(status)}
    if token is not None:
        data["t"] = token
    return json.dumps(data, separators=(",", ":"))


def header_value_from_client_payload(client_payload: str) -> str:
    """Electron'un `attestation/generate` dönüşünü (`{token: t9(...)}`) zarfa sarar."""
    return envelope(S_OK, client_payload)


# ---------------------------------------------------------------------- ortamdan sinyal

def _platform_languages(locale_name: str) -> tuple[str, ...]:
    import os
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        raw = os.environ.get(var)
        if raw:
            parts = [p.split(".")[0].split("_")[0] for p in raw.split(":") if p]
            parts = [p for p in parts if p and p not in ("C", "POSIX")]
            if parts:
                return tuple(parts)
    return (locale_name,)


def _screen(sum_value: int = 0, scale: int | float = 1) -> tuple[int, int | float]:
    """Birincil ekranın (genişlik+yükseklik) toplamı ve ölçek çarpanı; en iyi çaba."""
    try:  # Windows
        import ctypes

        user32 = ctypes.windll.user32
        user32.SetProcessDPIAware()
        width = user32.GetSystemMetrics(0)
        height = user32.GetSystemMetrics(1)
        if width and height:
            scale = ctypes.windll.shcore.GetScaleFactorForDevice(0) / 100 if hasattr(
                ctypes.windll, "shcore") else 1
            return width + height, int(scale) if float(scale).is_integer() else float(scale)
    except Exception:
        pass
    return sum_value, scale


def _timezone_name() -> str:
    try:
        # IANA adı yalnız zoneinfo/TZ ile güvenilir; yoksa UTC ofseti etiketine düşülür.
        import os
        from datetime import datetime
        if os.environ.get("TZ"):
            return os.environ["TZ"]
        local = datetime.now().astimezone()
        return local.tzname() or "unknown"
    except Exception:
        return "unknown"


def build_signals(app_session_id: str) -> Signals:
    """Canlı ortamdan `f` sinyallerini toplar (Codex `getSignals`/`P5` karşılığı)."""
    import locale as _locale

    try:
        locale_name = _locale.getlocale()[0] or "unknown"
    except Exception:
        locale_name = "unknown"
    size_sum, scale = _screen()
    return Signals(
        preferred_languages=_platform_languages(locale_name),
        locale=locale_name[:64],
        timezone=_timezone_name(),
        screen_size_sum=size_sum,
        screen_scale=scale,
        app_session_id=app_session_id,
    )


# ---------------------------------------------------------------------- strateji

class AttestationStrategy:
    """İsteğe eklenecek başlık değerini üretir.

    Rust çekirdeğinde başlık yalnız **ChatGPT (OAuth plan) kimliğiyle** eklenir;
    API anahtarı kimliğinde hiç eklenmez (`ModelProvider::supports_attestation`).
    Burada bu kapı `chatgpt_auth` argümanıyla temsil edilir. Windows/Linux gibi
    native DeviceCheck'in bulunmadığı platformlarda üretim `error_code` dalına
    düşer; bu, gerçek istemcinin davranışının aynısıdır.
    """

    def __init__(self, *, app_session_id: str, bundle_id: str = BUNDLE_ID,
                 platform: str | None = None, arch: str | None = None):
        import platform as _platform
        self._session = app_session_id
        self._bundle = bundle_id
        self._platform = platform or _platform.system().lower()
        self._arch = arch or _platform.machine().lower()
        self._signals = build_signals(app_session_id)

    def _error_code(self) -> int | None:
        """Native DeviceCheck yolu: yalnız macOS arm64 gerçek token üretebilir."""
        is_mac = self._platform in ("darwin", "macos", "mac")
        if not (is_mac or self._platform in ("win32", "windows")):
            return ERROR_UNSUPPORTED_PLATFORM
        if not is_mac:
            return ERROR_UNSUPPORTED_PLATFORM  # win32: native modül yok
        if self._arch not in ("arm64", "aarch64"):
            return ERROR_UNSUPPORTED_ARCH
        return None  # macOS arm64: gerçek token yolu (native modül gerekir)

    def header(self, *, chatgpt_auth: bool) -> str | None:
        if not chatgpt_auth:
            return None
        error_code = self._error_code()
        if error_code is None:
            error_code = ERROR_NATIVE_UNSUPPORTED
        payload = encode_payload(error_code=error_code, bundle_id=self._bundle,
                                 signals=self._signals)
        return envelope(S_OK, payload)
