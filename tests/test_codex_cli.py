"""Yerel Codex keşfi, exec olayları ve app-server JSON-RPC."""
from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from openmcp.codex import cli
from openmcp.config import Settings
from openmcp.errors import InvalidInput, OpenMCPError, UpstreamError


def _process(*lines, stderr="", returncode=0):
    stdout = io.StringIO("".join(
        (line if isinstance(line, str) else json.dumps(line)) + "\n" for line in lines
    ))
    stdin = Mock(spec=io.StringIO)
    return Mock(stdout=stdout, stdin=stdin, stderr=io.StringIO(stderr),
                returncode=returncode, poll=Mock(return_value=None))


class FindCodexTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = Settings(root / "data", root / ".codex")
        self.local_app_data = root / "app-data"
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.local_app_data)}))
        self.which = self.enterContext(patch.object(cli.shutil, "which", return_value=None))

    def _install(self, root, version, name):
        candidate = root / "bin" / version / name
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.touch()
        return candidate

    def test_explicit_binary_takes_precedence_over_path(self):
        settings = Settings(self.settings.data_dir, self.settings.codex_home, "custom-codex")
        self.assertEqual(cli.find_codex(settings), "custom-codex")
        self.which.assert_not_called()

    def test_path_takes_precedence_over_codex_home(self):
        self._install(self.settings.codex_home, "1", "codex.exe")
        self.which.return_value = "codex-from-path"
        self.assertEqual(cli.find_codex(self.settings), "codex-from-path")
        self.which.assert_called_once_with("codex")

    def test_codex_home_uses_last_sorted_executable_before_local_app_data(self):
        self._install(self.settings.codex_home, "1", "codex.exe")
        expected = self._install(self.settings.codex_home, "2", "codex.exe")
        self._install(self.local_app_data / "OpenAI" / "Codex", "3", "codex.exe")
        self.assertEqual(cli.find_codex(self.settings), str(expected))

    def test_codex_home_accepts_extensionless_binary(self):
        expected = self._install(self.settings.codex_home, "1", "codex")
        self.assertEqual(cli.find_codex(self.settings), str(expected))

    def test_local_app_data_is_used_when_codex_home_bin_is_empty(self):
        (self.settings.codex_home / "bin").mkdir(parents=True)
        expected = self._install(self.local_app_data / "OpenAI" / "Codex", "1", "codex.exe")
        self.assertEqual(cli.find_codex(self.settings), str(expected))

    def test_missing_binary_reports_configuration_option(self):
        with self.assertRaisesRegex(OpenMCPError, "CODEX_BIN"):
            cli.find_codex(self.settings)


class CodexAgentTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(Path("data"), Path(".codex"))
        self.agent = cli.CodexAgent(self.settings)
        self.find = self.enterContext(patch.object(cli, "find_codex", return_value="fake-codex"))
        self.popen = self.enterContext(patch.object(cli.subprocess, "Popen", return_value=_process()))
        self.timer = self.enterContext(patch.object(cli.threading, "Timer"))

    def test_exec_argv_includes_requested_options(self):
        cwd = Path("work dir")
        self.agent.run("describe the images", cwd=cwd, model="test-model", effort="high",
                       sandbox="workspace-write", images=["first.png", "second image.png"],
                       output_schema="answer schema.json")

        self.find.assert_called_once_with(self.settings)
        self.popen.assert_called_once_with(
            ["fake-codex", "exec", "--json", "--skip-git-repo-check", "-s", "workspace-write",
             "-C", str(cwd), "-m", "test-model", "-c", "model_reasoning_effort='high'",
             "--output-schema", "answer schema.json", "-i", "first.png", "-i", "second image.png",
             "describe the images"],
            stdin=cli.subprocess.DEVNULL, stdout=cli.subprocess.PIPE, stderr=cli.subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
        )

    def test_resume_uses_session_subcommand_and_default_sandbox(self):
        self.agent.run("continue", session="thread-1")
        self.assertEqual(self.popen.call_args.args[0], [
            "fake-codex", "exec", "resume", "thread-1", "--json", "--skip-git-repo-check",
            "-s", "read-only", "continue",
        ])

    def test_invalid_sandbox_stops_before_launch(self):
        with self.assertRaisesRegex(InvalidInput, "bad-sandbox"):
            self.agent.run("continue", sandbox="bad-sandbox")
        self.popen.assert_not_called()

    def test_stream_collects_agent_text_thread_and_usage(self):
        started = {"type": "thread.started", "thread_id": "thread-1"}
        command = {"type": "item.completed", "item": {"type": "command_execution", "text": "ignored"}}
        first = {"type": "item.completed", "item": {"type": "agent_message", "text": "merhaba"}}
        second = {"type": "item.completed", "item": {"type": "agentMessage", "text": "dünya"}}
        completed = {"type": "turn.completed", "usage": {"input_tokens": 3, "output_tokens": 2}}
        self.popen.return_value = _process(started, command, first, second, completed)
        result = self.agent.run("say hello")
        self.assertEqual(result["text"], "merhaba\ndünya")
        self.assertEqual(result["thread_id"], "thread-1")
        self.assertEqual(result["usage"], completed["usage"])

    def test_callback_and_event_log_receive_only_parsed_lines(self):
        first, second = {"type": "turn.started"}, {"type": "turn.completed"}
        self.popen.return_value = _process(first, "not JSON", second)
        received = []
        result = self.agent.run("hello", on_event=received.append)
        self.assertEqual(received, [first, second])
        self.assertEqual(result["events"], received)

    def test_error_event_raises_even_with_zero_exit_status(self):
        for event in ({"type": "error", "message": "capacity exhausted"},
                      {"type": "turn.failed", "error": "capacity exhausted"}):
            with self.subTest(kind=event["type"]):
                self.popen.return_value = _process(event)
                with self.assertRaisesRegex(UpstreamError, "capacity exhausted"):
                    self.agent.run("hello")

    def test_nonzero_exit_without_text_reports_stderr(self):
        self.popen.return_value = _process(stderr="  child failed\n", returncode=1)
        with self.assertRaises(UpstreamError) as caught:
            self.agent.run("hello")
        self.assertEqual(str(caught.exception), "child failed")

    def test_nonzero_exit_without_stderr_has_fallback_message(self):
        self.popen.return_value = _process(returncode=1)
        with self.assertRaisesRegex(UpstreamError, "codex başarısız"):
            self.agent.run("hello")

    def test_nonzero_exit_preserves_agent_text(self):
        message = {"type": "item.completed", "item": {"type": "agent_message", "text": "partial"}}
        self.popen.return_value = _process(message, returncode=1)
        self.assertEqual(self.agent.run("hello")["text"], "partial")

    def test_timeout_raises_and_cancels_timer(self):
        with patch.object(cli, "time", Mock(time=Mock(side_effect=[10, 15]))):
            with self.assertRaisesRegex(UpstreamError, "5 sn"):
                self.agent.run("hello", timeout=5)
        self.timer.assert_called_once_with(5, self.popen.return_value.kill)
        self.timer.return_value.start.assert_called_once_with()
        self.timer.return_value.cancel.assert_called_once_with()


class AppServerTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings(Path("data"), Path(".codex"))
        self.server = cli.AppServer(self.settings)
        self.enterContext(patch.object(cli, "find_codex", return_value="fake-codex"))
        self.popen = self.enterContext(patch.object(cli.subprocess, "Popen"))
        self.enterContext(patch.object(
            cli.threading, "Thread",
            side_effect=lambda *, target, args, daemon: Mock(start=lambda: target(*args)),
        ))

    def _start(self, *lines):
        process = _process({"id": 1, "result": {}}, *lines)
        self.popen.return_value = process
        self.server.ensure()
        return process

    def test_ensure_starts_app_server_and_initializes_client(self):
        process = self._start()
        self.assertEqual(self.popen.call_args.args[0], ["fake-codex", "app-server"])
        request = json.loads(process.stdin.write.call_args.args[0])
        self.assertEqual(request, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "clientInfo": {"name": "openmcp", "title": "openMCP", "version": "2.0.0"},
                "capabilities": {"experimentalApi": True},
            },
        })
        process.stdin.flush.assert_called_once_with()

    def test_ensure_removes_api_keys_from_child_environment(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "openai", "CODEX_API_KEY": "codex",
                                     "OPENMCP_TEST_ENV": "retained"}):
            self._start()
        env = self.popen.call_args.kwargs["env"]
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("CODEX_API_KEY", env)
        self.assertEqual(env["OPENMCP_TEST_ENV"], "retained")

    def test_ensure_reuses_running_process(self):
        process = self._start()
        self.server.ensure()
        self.popen.assert_called_once()
        process.stdin.write.assert_called_once()

    def test_requests_match_replies_by_id(self):
        process = self._start({"id": 3, "result": {"thread": "second"}},
                              "not JSON", {"id": 2, "result": {"thread": "first"}})
        self.assertEqual(self.server.request("thread/start", {"name": "Türkçe"}, timeout=0),
                         {"thread": "first"})
        self.assertEqual(self.server.request("thread/start", {}, timeout=0), {"thread": "second"})
        wire = process.stdin.write.call_args_list[1].args[0]
        self.assertEqual(json.loads(wire), {"jsonrpc": "2.0", "id": 2, "method": "thread/start",
                                            "params": {"name": "Türkçe"}})
        self.assertTrue(wire.endswith("\n"))

    def test_request_raises_rpc_error(self):
        self._start({"id": 2, "error": {"code": -1, "message": "rejected"}})
        with self.assertRaisesRegex(UpstreamError, "thread/start: rejected"):
            self.server.request("thread/start", {}, timeout=0)

    def test_request_times_out_without_matching_reply(self):
        self._start({"id": 99, "result": {"unrelated": True}})
        with self.assertRaisesRegex(UpstreamError, "thread/start yanıt vermedi"):
            self.server.request("thread/start", {}, timeout=0)

    def test_wait_notification_checks_cursor_and_predicate(self):
        before = {"method": "turn/done", "params": {"id": "old"}}
        after = {"method": "turn/done", "params": {"id": "new"}}
        self._start(before, {"method": "turn/started"}, after)
        match = self.server.wait_notification(1, lambda msg: msg["method"] == "turn/done", 0)
        self.assertEqual(match, after)

    def test_notification_cursor_counts_pruned_entries(self):
        self.server.MAX_NOTIFICATIONS = 2
        evicted = {"method": "old"}
        first_retained = {"method": "middle"}
        self._start(evicted, first_retained, {"method": "new"})
        self.assertEqual(self.server.cursor(), 3)
        self.assertEqual(self.server.wait_notification(0, lambda msg: True, 0), first_retained)
        self.assertIsNone(self.server.wait_notification(0, lambda msg: msg == evicted, 0))

    def test_close_terminates_running_process(self):
        process = self._start()
        self.server.close()
        process.terminate.assert_called_once_with()

    def test_close_skips_exited_process(self):
        process = self._start()
        process.poll.return_value = 0
        self.server.close()
        process.terminate.assert_not_called()
