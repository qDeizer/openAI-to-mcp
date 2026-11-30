import json
import tempfile
import time
import unittest
from pathlib import Path

from openmcp.auth import AccountStore, AuthService, TokenSet
from openmcp.codex.events import Completed, TextDelta, ToolCall, ToolCallReady
from openmcp.config import Settings
from openmcp.container import Container
from openmcp.errors import AuthError, InvalidInput
from openmcp.images.client import ImageRequest, Reference
from openmcp.mcp.protocol import McpServer, Tool, schema
from openmcp.mcp.server import build as build_mcp
from openmcp.proxy.server import build_router as proxy_router
from openmcp.web.http_app import Request, Stream
from openmcp.web.jobs import Busy, JobQueue
from tests.helpers import rgb_png, token


class TempSettings:
    def __enter__(self) -> Settings:
        self._dir = tempfile.TemporaryDirectory()
        root = Path(self._dir.name)
        (root / "codex").mkdir()
        (root / "codex" / "auth.json").write_text(json.dumps({
            "auth_mode": "chatgpt", "OPENAI_API_KEY": None,
            "tokens": {"access_token": token(), "refresh_token": "rt-old", "id_token": token(),
                       "account_id": "acc-1234"}}), encoding="utf-8")
        return Settings(data_dir=root / "data", codex_home=root / "codex")

    def __exit__(self, *exc):
        self._dir.cleanup()


class FakeOAuth:
    def __init__(self):
        self.refreshes = 0

    def refresh(self, refresh_token):
        self.refreshes += 1
        return TokenSet(access_token=token(7200), refresh_token="rt-new", id_token=token()), 0

    def fetch_session_cookies(self, creds):
        return 200, {"__oailb": token(3600)}


def auth_for(settings: Settings, oauth=None) -> AuthService:
    store = AccountStore(settings.account_store, settings.codex_auth, settings.codex_cookies)
    return AuthService(store, oauth or FakeOAuth())


class AuthTests(unittest.TestCase):
    def test_store_accounts_lifecycle(self):
        with TempSettings() as s:
            auth = auth_for(s)
            store = auth.store
            self.assertEqual(store.active_id(), "codex")
            new = store.add(TokenSet(access_token=token(email="x@y.z")), label="İkinci")
            self.assertEqual(store.active_id(), new)
            self.assertEqual(store.record(new).label, "İkinci")
            store.remove(new)
            self.assertEqual(store.active_id(), "codex")
            with self.assertRaises(AuthError):
                store.remove("codex")
            with self.assertRaises(AuthError):
                store.set_active("yok")

    def test_expired_token_refreshes_and_preserves_codex_file(self):
        with TempSettings() as s:
            data = json.loads(s.codex_auth.read_text(encoding="utf-8"))
            data["tokens"]["access_token"] = token(expires_in=10)
            s.codex_auth.write_text(json.dumps(data), encoding="utf-8")
            oauth = FakeOAuth()
            creds = auth_for(s, oauth).credentials()
            self.assertEqual(oauth.refreshes, 1)
            self.assertEqual(creds.account_id, "acc-1234")
            self.assertIn("__oailb", creds.cookies)
            saved = json.loads(s.codex_auth.read_text(encoding="utf-8"))
            self.assertEqual(saved["auth_mode"], "chatgpt")          # diğer alanlar korunur
            self.assertEqual(saved["tokens"]["refresh_token"], "rt-new")
            self.assertIn("last_refresh", saved)

    def test_fresh_token_does_not_refresh(self):
        with TempSettings() as s:
            oauth = FakeOAuth()
            auth = auth_for(s, oauth)
            auth.credentials()
            auth.credentials()
            self.assertEqual(oauth.refreshes, 0)

    def test_public_accounts_hide_secrets(self):
        with TempSettings() as s:
            accounts = auth_for(s).public_accounts()
            dumped = json.dumps(accounts)
            self.assertNotIn("rt-old", dumped)
            self.assertNotIn(token()[:20], dumped)
            self.assertEqual(accounts[0]["account"], "…1234")
            self.assertEqual(accounts[0]["plan"], "plus")


class FakeImageClient:
    def __init__(self, png: bytes):
        self.png = png
        self.requests: list[ImageRequest] = []

    def create(self, request, account=None, use_cookies=True):
        self.requests.append(request)
        return [self.png]


def container_with(settings: Settings, png: bytes) -> tuple[Container, FakeImageClient]:
    c = Container(settings)
    fake = FakeImageClient(png)
    c.images._client = fake
    c.__dict__["auth"] = auth_for(settings)
    return c, fake


class ImageServiceTests(unittest.TestCase):
    def test_variants_are_separate_requests(self):
        with TempSettings() as s:
            c, fake = container_with(s, rgb_png(40, 40, lambda x, y: (x * 5, 0, 0)))
            result = c.images.produce(c.images.build_spec({"prompt": "kırmızı kare", "n": 3}))
            self.assertEqual(len(fake.requests), 3)
            self.assertEqual(len(result["files"]), 3)
            item = c.gallery.items()[0]
            self.assertEqual(item["prompt"], "kırmızı kare")
            self.assertTrue(item["thumb"])

    def test_gif_uses_sheet_layout(self):
        with TempSettings() as s:
            c, fake = container_with(s, rgb_png(64, 64, lambda x, y: (x * 3, y * 3, 0)))
            spec = c.images.build_spec({"prompt": "top", "format": "gif", "frames": 4})
            name = c.images.produce(spec)["files"][0]["name"]
            self.assertEqual(fake.requests[0].size, "1024x1024")
            self.assertIn("sprite sheet", fake.requests[0].prompt)
            self.assertTrue(name.endswith(".gif"))
            self.assertEqual(c.gallery.meta(name)["frames"], 4)

    def test_references_and_validation(self):
        with TempSettings() as s:
            png = rgb_png(8, 8, lambda x, y: (0, 0, 0))
            c, fake = container_with(s, png)
            first = c.images.produce(c.images.build_spec({"prompt": "a"}))["files"][0]["name"]
            spec = c.images.build_spec({"prompt": "b", "references": [first]})
            self.assertEqual(spec.references[0], Reference(png, "image/png", first))
            self.assertEqual(ImageRequest("b", spec.references).path, "edits")
            for bad in ({"prompt": ""}, {"prompt": "x", "size": "12x"}, {"prompt": "x", "quality": "ultra"},
                        {"prompt": "x", "references": ["../secret.png"]},
                        {"prompt": "x", "format": "gif", "frames": 5}):
                with self.assertRaises(InvalidInput):
                    c.images.build_spec(bad)
            self.assertIsNone(c.gallery.path("../x.png"))
            self.assertTrue(c.gallery.delete(first))
            self.assertIsNone(c.gallery.path(first))


class JobQueueTests(unittest.TestCase):
    def test_limit_and_result(self):
        queue = JobQueue(max_running=1)
        job = queue.submit(lambda: (time.sleep(0.2), {"files": [1]})[1])
        with self.assertRaises(Busy):
            queue.submit(lambda: {})
        while queue.get(job)["state"] == "running":
            time.sleep(0.02)
        self.assertEqual(queue.get(job)["files"], [1])


class McpTests(unittest.TestCase):
    def test_protocol(self):
        def boom(args):
            raise InvalidInput("kötü girdi")
        server = McpServer("t", "1", [Tool("echo", "", schema({}), lambda a: {"got": a}),
                                      Tool("boom", "", schema({}), boom)])
        init = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "t")
        self.assertIsNone(server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        call = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                              "params": {"name": "echo", "arguments": {"a": 1}}})
        self.assertEqual(json.loads(call["result"]["content"][0]["text"]), {"got": {"a": 1}})
        err = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                             "params": {"name": "boom"}})
        self.assertTrue(err["result"]["isError"])
        unknown = server.handle({"jsonrpc": "2.0", "id": 4, "method": "nope"})
        self.assertEqual(unknown["error"]["code"], -32601)

    def test_all_tools_registered(self):
        with TempSettings() as s:
            server = build_mcp(Container(s))
            names = {t["name"] for t in server.handle({"jsonrpc": "2.0", "id": 1,
                                                       "method": "tools/list"})["result"]["tools"]}
            self.assertEqual(names, {"chat", "web_search", "research", "agent", "usage", "models",
                                     "model_settings", "realtime", "realtime_open",
                                     "voice_hangup", "count_tokens",
                                     "realtime_send", "realtime_close",
                                     "generate_image", "edit_image", "animate_image",
                                     "list_gallery", "get_image", "delete_image", "speak",
                                     "listen", "voice_session", "voice_delegate", "voices",
                                     "account_status", "use_account", "refresh_account", "login",
                                     "login_status", "import_account", "remove_account"})


class FakeResponses:
    def __init__(self, events):
        self.events = events
        self.requests = []

    def stream(self, request, **kwargs):
        self.requests.append(request)
        yield from self.events


def _request(path: str, body: dict) -> Request:
    return Request("POST", path, {}, {}, json.dumps(body).encode())


class ProxyRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TempSettings()
        settings = self.tmp.__enter__()
        self.container = Container(settings)
        self.fake = FakeResponses([TextDelta("merhaba"), ToolCallReady(ToolCall("c1", "f", "{}")),
                                   Completed("r1", {"input_tokens": 3, "output_tokens": 1})])
        self.container.__dict__["responses"] = self.fake
        self.router = proxy_router(self.container)

    def tearDown(self):
        self.tmp.__exit__()

    def test_chat_completions(self):
        resp = self.router.dispatch(_request("/v1/chat/completions", {
            "model": "gpt-6.2-sol", "messages": [{"role": "user", "content": "selam"}]}))
        body = json.loads(resp.body)
        self.assertEqual(body["choices"][0]["message"]["content"], "merhaba")
        self.assertEqual(body["choices"][0]["finish_reason"], "tool_calls")

    def test_messages_stream(self):
        resp = self.router.dispatch(_request("/v1/messages", {
            "model": "gpt-6.2-sol", "stream": True, "max_tokens": 10,
            "messages": [{"role": "user", "content": "selam"}]}))
        self.assertIsInstance(resp, Stream)
        text = b"".join(resp.chunks).decode()
        self.assertIn("event: message_stop", text)
        self.assertIn('"stop_reason": "tool_use"', text)

    def test_errors_and_unknown_routes(self):
        self.assertEqual(self.router.dispatch(Request("GET", "/nope", {}, {}, b"")).status, 404)
        bad = self.router.dispatch(Request("POST", "/v1/messages", {}, {}, b"{bozuk"))
        self.assertEqual(bad.status, 400)
        self.assertEqual(json.loads(bad.body)["error"]["type"], "invalid_request_error")


if __name__ == "__main__":
    unittest.main()
