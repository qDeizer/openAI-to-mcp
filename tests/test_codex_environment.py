"""Yerel Codex yapılandırması ve oturum kimliklerinin kalıcılığı."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

from openmcp.codex import environment
from openmcp.config import Settings


class CodexEnvironmentTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = Settings(root / "data", root)
        self.env = environment.CodexEnvironment(self.settings)

    def test_config_loads_toml(self):
        self.settings.codex_config.write_text(
            'model = "test-model"\n[features]\nexample = true\n', encoding="utf-8",
        )
        self.assertEqual(self.env.config(), {"model": "test-model", "features": {"example": True}})

    def test_missing_config_returns_empty_dict(self):
        self.assertEqual(self.env.config(), {})

    def test_invalid_config_returns_empty_dict(self):
        self.settings.codex_config.write_text("model = [", encoding="utf-8")
        self.assertEqual(self.env.config(), {})

    def test_installation_id_is_trimmed_and_cached(self):
        path = self.settings.installation_id_file
        path.write_text("  existing-installation\n", encoding="utf-8")
        self.assertEqual(self.env.installation_id(), "existing-installation")
        path.write_text("changed-installation", encoding="utf-8")
        self.assertEqual(self.env.installation_id(), "existing-installation")

    def test_missing_installation_id_gets_stable_uuid(self):
        value = self.env.installation_id()
        self.assertEqual(UUID(value).version, 4)
        self.assertEqual(self.env.installation_id(), value)

    def test_blank_installation_id_gets_uuid(self):
        self.settings.installation_id_file.write_text(" \n", encoding="utf-8")
        self.assertEqual(UUID(self.env.installation_id()).version, 4)

    def test_app_session_id_is_stable(self):
        value = self.env.app_session_id()
        self.assertEqual(UUID(value).version, 4)
        self.assertEqual(self.env.app_session_id(), value)


class SessionIdsTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "sessions.json"
        self.sessions = environment.SessionIds(self.path)

    def test_persists_distinct_ids_per_account(self):
        first = self.sessions.get("account-a")
        second = self.sessions.get("account-b")
        self.assertNotEqual(first, second)
        self.assertEqual(UUID(first).version, 4)
        self.assertEqual(UUID(second).version, 4)
        self.assertEqual(environment.SessionIds(self.path).get("account-a"), first)
        self.assertEqual(environment.SessionIds(self.path).get("account-b"), second)

    def test_missing_account_uses_default_entry(self):
        value = self.sessions.get(None)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), {"default": value})
        self.assertEqual(self.sessions.get(""), value)

    def test_existing_id_is_cached_without_rewriting_file(self):
        self.path.write_text('{"account-a": "stored-id"}', encoding="utf-8")
        with patch.object(environment, "write_json") as write:
            self.assertEqual(self.sessions.get("account-a"), "stored-id")
        write.assert_not_called()
        self.path.unlink()
        self.assertEqual(self.sessions.get("account-a"), "stored-id")

    def test_write_failure_still_caches_generated_id(self):
        with patch.object(environment, "write_json", side_effect=OSError("read-only")) as write:
            value = self.sessions.get("account-a")
            self.assertEqual(UUID(value).version, 4)
            self.assertEqual(self.sessions.get("account-a"), value)
        write.assert_called_once_with(self.path, {"account-a": value})
