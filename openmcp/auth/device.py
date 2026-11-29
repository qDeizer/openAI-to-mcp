"""Cihaz ve kurulum kimliği: makine üretilebilir (reproducible) yapı.

Gerçek Codex masaüstü istemcisi her isteğe cihazı/kurulumu tanımlayan değerler
ekliyor. Bu değerler MITM kayıtlarında gözlemlendi:

| Alan | Kayıt kaynağı | Not |
| --- | --- | --- |
| `installation_id` | `~/.codex/installation_id`, `x-codex-turn-metadata` | kurulum kimliği |
| `oai-did` | başlık + `oai-did` çerezi | cihaz kimliği (UUIDv4 biçiminde) |
| oturum çerezleri | `__oailb`, `oai-sc`, `__Secure-next-auth.session-token`, `oai-did`, `__cf_bm` | `Set-Cookie` ile dağıtılır |
| `chatgpt-account-id` | JWT `chatgpt_account_id` claim'i | hesap kimliği |

Burada bu değerler **makine üretilebilir** yapılır: kalıcı bir tohum (`seed`)
verildiğinde `installation_id` ve `oai-did` deterministik olarak türetilir, böylece
aynı tohum aynı kimliği verir. Tohum yoksa rastgele üretilip diske yazılır ve
sonraki açılışlarda korunur (kimlik sabit kalır — sunucu tarafında tanınırlık için).
"""
from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from openmcp.util.files import read_json, write_json


def _uuid_from_seed(seed: str, kind: str) -> str:
    """Tohumdan deterministik UUIDv4-biçimli kimlik (RFC 4122 v4 bitleriyle)."""
    digest = hashlib.sha256(f"{seed}:{kind}".encode("utf-8")).digest()
    # 16 baytı UUIDv4'e göre düzenle: sürüm=4, varyant=10xx
    raw = bytearray(digest[:16])
    raw[6] = (raw[6] & 0x0F) | 0x40
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


@dataclass
class DeviceIdentity:
    """Bir kurulumun sabit cihaz kimlikleri ve oturum çerezleri."""

    installation_id: str
    oai_did: str
    seed: str
    cookies: dict[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------------ türetme
    @classmethod
    def from_seed(cls, seed: str, *, installation_id: str | None = None,
                  oai_did: str | None = None) -> "DeviceIdentity":
        """Tohumdan deterministik kimlik. Açık değerler tohumu ezer (kayıttan alınmış)."""
        return cls(
            installation_id=installation_id or _uuid_from_seed(seed, "installation"),
            oai_did=oai_did or _uuid_from_seed(seed, "oai-did"),
            seed=seed,
        )

    @classmethod
    def random(cls, *, seed: str | None = None) -> "DeviceIdentity":
        return cls.from_seed(seed or uuid.uuid4().hex)

    # ------------------------------------------------------------------ çerezler
    def with_cookies(self, cookies: dict[str, str]) -> "DeviceIdentity":
        merged = {**self.cookies, **{k: v for k, v in cookies.items() if v}}
        # oai-did çerezi başlıktaki cihaz kimliğiyle tutarlı olmalı.
        merged.setdefault("oai-did", self.oai_did)
        return DeviceIdentity(self.installation_id, self.oai_did, self.seed, merged)

    def cookie_header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    # ------------------------------------------------------------------ başlıklar
    def headers(self) -> list[tuple[str, str]]:
        """Cihaz kimliğini taşıyan başlıklar (kayıttaki adlar ve sıra)."""
        headers = [("oai-did", self.oai_did)]
        if self.cookies:
            headers.append(("cookie", self.cookie_header()))
        return headers


# ---------------------------------------------------------------------- kalıcı depo

class DeviceStore:
    """`identity.json`: tohum + kimlikler + çerezler; diske atomik yazılır.

    Aynı tohum → aynı `installation_id`/`oai-did`. Tohum verilmezse ilk açılışta
    rastgele üretilir ve korunur, böylece kimlik oturumlar arası sabit kalır.
    """

    def __init__(self, path: Path, *, installation_id_file: Path | None = None,
                 seed: str | None = None):
        self._path = path
        self._installation_file = installation_id_file
        self._seed = seed

    def load(self) -> DeviceIdentity:
        data = read_json(self._path, {}) or {}
        seed = self._seed or data.get("seed")
        installation = data.get("installation_id")
        # Codex'in kendi installation_id dosyası varsa onu kullan (gerçek istemciyle aynı).
        if self._installation_file is not None and not installation:
            try:
                installation = self._installation_file.read_text(encoding="utf-8").strip() or None
            except OSError:
                installation = None
        if not seed and not installation:
            seed = uuid.uuid4().hex
        if seed:
            identity = DeviceIdentity.from_seed(seed, installation_id=installation,
                                                oai_did=data.get("oai_did"))
        else:
            identity = DeviceIdentity.from_seed(uuid.uuid4().hex, installation_id=installation)
        identity = identity.with_cookies(data.get("cookies") or {})
        self.save(identity)
        return identity

    def save(self, identity: DeviceIdentity) -> None:
        write_json(self._path, {
            "seed": identity.seed,
            "installation_id": identity.installation_id,
            "oai_did": identity.oai_did,
            "cookies": identity.cookies,
        }, private=True)

    # ------------------------------------------------------------------ ortamdan
    @classmethod
    def from_env(cls, data_dir: Path, *, installation_id_file: Path | None = None) -> "DeviceStore":
        """`OPENMCP_DEVICE_SEED` tohumu ve `OPENMCP_DEVICE_ID` dosyası desteklenir."""
        path = Path(os.environ.get("OPENMCP_DEVICE_ID") or (data_dir / "identity.json"))
        return cls(path, installation_id_file=installation_id_file,
                   seed=os.environ.get("OPENMCP_DEVICE_SEED") or None)
