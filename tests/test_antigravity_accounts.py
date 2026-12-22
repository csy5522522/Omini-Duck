"""Regression checks for native account selection. No real client or credential access."""
from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import antigravity_accounts as accounts
from antigravity_server import ServerSession

FIRST = "11111111-1111-4111-8111-111111111111"
SECOND = "22222222-2222-4222-8222-222222222222"


@unittest.skipUnless(os.name == "nt", "Windows CLI profile")
class ClientAccountsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.index = self.root / "accounts.json"
        self.data = {"accounts": [{"id": FIRST, "email": "first@example.invalid"},
                                  {"id": SECOND, "email": "second@example.invalid"}],
                     "current_classic_account_id": SECOND, "current_account_id": SECOND}
        self.index.write_text(json.dumps(self.data), encoding="utf-8")
        self.store = self.root / "accounts"
        self.store.mkdir()
        (self.store / "preserve").touch()
        self.config = self.root / "gui_config.json"
        self.settings = {"language": "zh", "theme": "system", "auto_refresh": False, "refresh_interval": 10,
                         "auto_sync": False, "sync_interval": 10,
                         "proxy": {"port": 12345, "api_key": "fixture", "auto_start": False, "enabled": True}}
        self.config.write_text(json.dumps(self.settings), encoding="utf-8")
        self.server = Mock(directory=self.root, executable=self.root / "server.exe", dist=self.root / "dist")
        self.session = ServerSession("http://127.0.0.1:12345/", "fixture-password")
        self.backend = accounts.ClientAccounts(self.server, self.session)
        self.desktop = self.enterContext(patch.object(accounts, "desktop_client")).return_value
        self.desktop.running = True
        self.desktop.user_data_dir = None
        self.desktop.executable = self.root / "app.exe"
        self.command = self.enterContext(patch.object(subprocess, "run", side_effect=self.cli))
        self.confirm = Mock(return_value=True)
        self.probe = "agy: none\nacp: none\nide: first@example.invalid\nclassic: second@example.invalid\n"
        self.profiles = []

    def cli(self, command, **kwargs):
        profile = Path(kwargs["env"]["ABV_DATA_DIR"])
        if profile != self.root:
            self.profiles.append(profile)
            metadata = json.loads((profile / "accounts.json").read_bytes())
            self.assertFalse(any(k.endswith("account_id") for k in metadata))
            self.assertEqual((profile / "accounts").resolve(), self.store)
            config = (profile / "gui_config.json").read_text(encoding="utf-8")
            self.assertNotIn("fixture", config)
            with socket.socket() as probe, self.assertRaises(OSError):
                probe.bind(("127.0.0.1", json.loads(config)["proxy"]["port"]))
        self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        if command[1] == "switch":
            self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
            # A successful switch command can set a misleading manager marker.
            (profile / "accounts.json").write_text(json.dumps(self.data), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, self.probe.encode("utf-8"))

    def test_desktop_switch_uses_real_target_and_fresh_status_before_sync(self):
        self.desktop.user_data_dir = self.root
        active = self.backend.switch(SECOND, "classic", self.confirm)
        self.confirm.assert_called_once_with("Antigravity 经典版", "second@example.invalid", True)
        self.assertEqual(self.desktop.method_calls, [call.close(), call.reopen()])
        self.assertEqual(self.command.call_args_list[0].args[0][1:], ["switch", SECOND, "--target", "classic"])
        self.assertEqual(self.command.call_args_list[1].args[0][1:], ["current"])
        self.assertEqual(active["classic_account_id"], SECOND)
        self.assertEqual(active["ide_account_id"], FIRST)
        self.server.sync_account.assert_called_once_with(self.session, SECOND, "classic")
        self.assertEqual(len(set(self.profiles)), 2)
        self.assertTrue(all(not folder.exists() for folder in self.profiles))
        self.assertTrue((self.store / "preserve").exists())
        self.assertEqual(json.loads(self.config.read_bytes()), self.settings)

    def test_last_selected_or_other_client_is_not_proof_of_login(self):
        for value in ("first@example.invalid", "none", "other@example.invalid"):
            self.probe = f"ide: second@example.invalid\nclassic: {value}\n"
            with self.assertRaisesRegex(RuntimeError, "未能确认"):
                self.backend.switch(SECOND, "classic", self.confirm)
        self.server.sync_account.assert_not_called()

    def test_explicit_ide_never_defaults_to_classic(self):
        self.desktop.running = False
        result = self.backend.switch(FIRST, "ide", self.confirm)
        self.assertEqual(result["ide_account_id"], FIRST)
        self.confirm.assert_called_once_with("Antigravity IDE", "first@example.invalid", False)
        self.assertEqual(self.command.call_args_list[0].args[0][-2:], ["--target", "ide"])

    def test_cancel_and_unavailable_client_do_not_change_accounts(self):
        self.confirm.return_value = False
        with self.assertRaisesRegex(RuntimeError, "取消"):
            self.backend.switch(FIRST, "ide", self.confirm)
        self.desktop.close.assert_not_called()
        self.confirm.return_value = True
        self.desktop.close.side_effect = RuntimeError("未退出")
        with self.assertRaisesRegex(RuntimeError, "未退出"):
            self.backend.switch(FIRST, "ide", self.confirm)
        self.command.assert_not_called()
        self.desktop.reopen.assert_not_called()
        self.server.sync_account.assert_not_called()

    def test_stale_account_missing_service_and_unknown_targets_are_rejected(self):
        for key, target in (("1", "classic"), ("../x", "ide"), (SECOND, "other")):
            with self.assertRaises(RuntimeError):
                self.backend.switch(key, target, self.confirm)
        self.confirm.assert_not_called()
        self.server.running.return_value = False
        with self.assertRaises(RuntimeError):
            self.backend.switch(SECOND, "classic", self.confirm)
        self.command.assert_not_called()
        self.desktop.close.assert_not_called()

    def test_cli_failure_restores_running_desktop_without_logging_command_output(self):
        self.command.side_effect = subprocess.CalledProcessError(1, ["private"], stderr=b"private")
        with self.assertRaisesRegex(RuntimeError, "切换失败") as error:
            self.backend.switch(SECOND, "classic", self.confirm)
        self.assertNotIn("private", str(error.exception))
        self.desktop.reopen.assert_called_once()
        self.server.sync_account.assert_not_called()
        self.assertFalse(list(self.root.glob(".omini-client-*")))

    def test_acyclic_cli_and_plugin_paths_leave_desktop_alone(self):
        self.probe = "agy: second@example.invalid\nacp: first@example.invalid\n"
        self.data["current_agy_account_id"] = SECOND
        self.backend.switch(SECOND, "agy", self.confirm)
        self.assertEqual(self.command.call_args_list[0].args[0][-2:], ["--target", "agy"])
        self.backend.switch(FIRST, "acp", self.confirm)
        self.server.sync_account.assert_called_once_with(self.session, FIRST, "acp")
        self.desktop.close.assert_not_called()

    def test_empty_index_never_calls_client(self):
        self.index.unlink()
        self.assertEqual(self.backend.status(), {})
        self.command.assert_not_called()
