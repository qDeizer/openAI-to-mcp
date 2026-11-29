"""`http.server` bağlantısı üzerinde bağımlılıksız RFC 6455 WebSocket (sunucu tarafı).

Yalnızca relay için gerekeni yapar: el sıkışma, parçalı çerçeve birleştirme,
ping/pong ve kapanış. Gönderim kilitlidir; iki iş parçacığı aynı soketi paylaşabilir.
"""
from __future__ import annotations

import base64
import hashlib
import struct
import threading

_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_TEXT, _BINARY, _CLOSE, _PING, _PONG, _CONT = 0x1, 0x2, 0x8, 0x9, 0xA, 0x0


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + _GUID).encode()).digest()).decode()


class ConnectionClosed(Exception):
    pass


class WebSocket:
    def __init__(self, rfile, wfile, *, max_message: int = 64 * 1024 * 1024):
        self._r, self._w = rfile, wfile
        self._max = max_message
        self._lock = threading.Lock()
        self.closed = False

    # ------------------------------------------------------------------ okuma
    def recv(self) -> str | bytes:
        """Bir sonraki tam mesaj. Kapanışta `ConnectionClosed`."""
        message, kind = bytearray(), None
        while True:
            fin, opcode, payload = self._frame()
            if opcode == _PING:
                self._send_frame(_PONG, payload)
            elif opcode == _PONG:
                continue
            elif opcode == _CLOSE:
                self.close()
                raise ConnectionClosed()
            else:
                if opcode != _CONT:
                    kind = opcode
                message += payload
                if len(message) > self._max:
                    self.close(1009)
                    raise ConnectionClosed()
                if fin:
                    return message.decode("utf-8") if kind == _TEXT else bytes(message)

    def _frame(self) -> tuple[bool, int, bytes]:
        head = self._read(2)
        fin, opcode = bool(head[0] & 0x80), head[0] & 0x0F
        masked, length = bool(head[1] & 0x80), head[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read(8))[0]
        if length > self._max:
            self.close(1009)
            raise ConnectionClosed()
        mask = self._read(4) if masked else b""
        data = self._read(length)
        if masked:
            data = bytes(b ^ mask[i % 4] for i, b in enumerate(data)) if length < 4096 \
                else _unmask(data, mask)
        return fin, opcode, data

    def _read(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            try:
                chunk = self._r.read(n - len(buf))
            except (OSError, ValueError):
                chunk = b""
            if not chunk:
                self.closed = True
                raise ConnectionClosed()
            buf += chunk
        return buf

    # ------------------------------------------------------------------ yazma
    def send(self, data: str | bytes) -> None:
        if isinstance(data, str):
            self._send_frame(_TEXT, data.encode("utf-8"))
        else:
            self._send_frame(_BINARY, data)

    def close(self, code: int = 1000) -> None:
        if self.closed:
            return
        try:
            self._send_frame(_CLOSE, struct.pack("!H", code))
        except ConnectionClosed:
            pass
        self.closed = True

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        n = len(payload)
        if n < 126:
            head = struct.pack("!BB", 0x80 | opcode, n)
        elif n < 1 << 16:
            head = struct.pack("!BBH", 0x80 | opcode, 126, n)
        else:
            head = struct.pack("!BBQ", 0x80 | opcode, 127, n)
        with self._lock:
            if self.closed:
                raise ConnectionClosed()
            try:
                self._w.write(head + payload)
                self._w.flush()
            except (OSError, ValueError):
                self.closed = True
                raise ConnectionClosed() from None


def _unmask(data: bytes, mask: bytes) -> bytes:
    """Büyük çerçevelerde XOR'u tamsayı üzerinden yapar (bayt döngüsünden ~50× hızlı)."""
    n = len(data)
    key = int.from_bytes((mask * (n // 4 + 1))[:n], "big")
    return (int.from_bytes(data, "big") ^ key).to_bytes(n, "big")
