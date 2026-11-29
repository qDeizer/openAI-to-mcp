"""El sıkışma başlıklarını Codex istemcisinin sırasıyla gönderen WebSocket bağlantısı.

`websockets` kütüphanesi kendi başlıklarını (Upgrade/Connection/Key/Version/
Extensions) sabit bir sırayla ve uygulama başlıklarından önce yazar. Codex
istemcisi ise kayıtlarda şu sırayı kullanıyor:

    Host, Connection, Upgrade, Sec-WebSocket-Version, Sec-WebSocket-Key,
    <uygulama başlıkları, küçük harf>, sec-websocket-extensions
"""
from __future__ import annotations

from websockets.datastructures import Headers
from websockets.protocol import CONNECTING
from websockets.sync.client import ClientConnection

_LEADING = ("Host", "Connection", "Upgrade", "Sec-WebSocket-Version", "Sec-WebSocket-Key")
_TRAILING = "sec-websocket-extensions"


class OrderedHandshakeConnection(ClientConnection):
    def handshake(self, additional_headers=None, user_agent_header=None, timeout=None) -> None:
        self.request = self.protocol.connect()
        library = self.request.headers
        ordered = Headers()
        for name in _LEADING:
            if name in library:
                ordered[name] = library[name]
        for name, value in additional_headers or []:
            ordered[name] = value
        if "Sec-WebSocket-Extensions" in library:
            ordered[_TRAILING] = library["Sec-WebSocket-Extensions"]
        self.request.headers = ordered
        with self.send_context(expected_state=CONNECTING):
            self.protocol.send_request(self.request)
        if not self.response_rcvd.wait(timeout):
            raise TimeoutError("timed out while waiting for handshake response")
        if self.protocol.handshake_exc is not None:
            raise self.protocol.handshake_exc
