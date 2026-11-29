"""`/v1/realtime` WebSocket relay: OpenAI GA Realtime protokolü olduğu gibi taşınır.

İstemci (OpenAI SDK, Hermes, Pipecat, LiveKit…) standart olayları yollar:
`session.update` (tools, voice, turn_detection), `input_audio_buffer.append`,
`conversation.item.create` (function_call_output), `response.create`…
Sunucu olayları da değişmeden döner. Yalnızca kimlik ChatGPT hesabından gelir.
`?call_id=` ile WebRTC çağrısının sideband kanalına bağlanılır.
"""
from __future__ import annotations

import json
import logging
import threading
import urllib.parse

from openmcp.realtime.upstream import RealtimeUpstream
from openmcp.web.websocket import ConnectionClosed, WebSocket

log = logging.getLogger("openmcp.realtime")
DEFAULT_MODEL = "gpt-realtime"
_PASS = ("model", "call_id", "intent")


def upstream_query(query: dict[str, list[str]]) -> str:
    """İstemci sorgusundan yalnız uçun anladığı alanlar; model yoksa varsayılan."""
    picked = {k: query[k][0] for k in _PASS if query.get(k)}
    if "call_id" not in picked and "intent" not in picked:
        picked.setdefault("model", DEFAULT_MODEL)
    return urllib.parse.urlencode(picked)


class RealtimeRelay:
    def __init__(self, upstream: RealtimeUpstream):
        self._up = upstream

    def run(self, client: WebSocket, query: dict[str, list[str]], account: str | None = None) -> None:
        try:
            remote = self._up.connect(upstream_query(query), account)
        except Exception as exc:
            client.send(json.dumps({"type": "error", "error": {
                "type": "server_error", "message": str(exc)[:400]}}, ensure_ascii=False))
            return
        stop = threading.Event()

        def client_to_remote() -> None:
            try:
                while not stop.is_set():
                    remote.send(client.recv())
            except Exception:  # istemci kapandı ya da uç reddetti
                pass
            finally:
                stop.set()
                try:
                    remote.close()
                except Exception:
                    pass

        pump = threading.Thread(target=client_to_remote, daemon=True, name="realtime-c2r")
        pump.start()
        try:
            for message in remote:
                client.send(message)
        except ConnectionClosed:
            pass
        except Exception as exc:
            log.info("realtime upstream kapandı: %s", exc)
        finally:
            stop.set()
            client.close()
            pump.join(timeout=2)

