"""Isolated checks for the Windows headless Antigravity service."""
from __future__ import annotations

import json
import os
import shutil
import socket
import tempfile
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import antigravity_server as server


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class ManagerServerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = {}
        for name in ("ABV_DATA_DIR", "APPDATA", "LOCALAPPDATA", "HOME", "USERPROFILE", "TEMP", "TMP"):
            path = self.root / name
            path.mkdir()
            env[name] = str(path)
        self.data = Path(env["ABV_DATA_DIR"])
        self.config = self.data / "gui_config.json"
        self.pointer = self.root / "pointer.txt"
        env.update(ABV_DATA_DIR_POINTER_FILE=str(self.pointer), API_KEY="unrelated", WEB_PASSWORD="global",
                   ABV_API_KEY="other", ABV_WEB_PASSWORD="foreign", AUTH_MODE="off", ABV_HOST="0.0.0.0",
                   ABV_PORT="80", PORT="81", ABV_DISABLE_WEB="1", ABV_HUB_VERSION="other")
        self.enterContext(patch.dict(os.environ, env))
        self.dist = self.root / "dist"
        self.dist.mkdir()
        (self.dist / "index.html").write_text("<html>Isolated local UI</html>", encoding="utf-8")
        self.executable = Path(__file__).resolve().parents[1] / "tools/antigravity/antigravity-server.exe"
        self.server = server.ManagerServer(self.executable, self.dist)
        self.addCleanup(self.server.stop)

    def test_environment_and_repr_keep_credentials_separate(self):
        self.assertEqual(server._settings(self.data), (8045, "", ""))
        env = server._environment(self.data, self.dist, "fixture-api-key", "")
        self.assertNotIn("ABV_API_KEY", env)
        for name in ("API_KEY", "WEB_PASSWORD", "AUTH_MODE", "ABV_HOST", "ABV_PORT", "PORT", "ABV_DISABLE_WEB",
                     "ABV_HUB_VERSION"):
            self.assertNotIn(name, env)
        self.assertEqual(env["ABV_DATA_DIR"], str(self.data))
        self.assertGreater(len(env["ABV_WEB_PASSWORD"]), 30)
        self.assertNotIn("ABV_WEB_PASSWORD", server._environment(self.data, self.dist, "api", "existing"))
        session = server.ServerSession("http://127.0.0.1:8045/", env["ABV_WEB_PASSWORD"])
        self.assertNotIn(session.password, repr(session))

    def test_custom_data_directory_precedes_pointer(self):
        moved = self.root / "已迁移"
        self.pointer.write_text(f'"{moved}"\n', encoding="utf-8")
        self.assertEqual(server._data_directory(), self.data)
        os.environ.pop("ABV_DATA_DIR")
        self.assertEqual(server._data_directory(), moved)
        self.assertFalse(moved.exists())

    def test_invalid_configuration_is_not_replaced(self):
        for bad in (b"{", b"[]", b'{"proxy":{"port":0}}', b'{"proxy":{"port":8444,"api_key":"x"}}'):
            self.config.write_bytes(bad)
            with self.assertRaisesRegex(RuntimeError, "gui_config"):
                server._settings(self.data)
            self.assertEqual(self.config.read_bytes(), bad)

    def test_cancel_before_start_does_not_launch(self):
        with patch.object(server.subprocess, "Popen") as launch:
            with self.assertRaisesRegex(RuntimeError, "取消"):
                self.server.start(lambda: True)
            launch.assert_not_called()
        self.assertFalse(self.server.running())

    @unittest.skipUnless(os.name == "nt", "Windows listener ownership")
    def test_rejects_wrong_pid_and_occupied_port_without_http(self):
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen()
            port = occupied.getsockname()[1]
            self.assertTrue(server._owns_listener(os.getpid(), port))
            self.assertFalse(server._owns_listener(0, port))
            example = server.ManagerServer(Path(__file__), self.dist)
            with patch.object(server, "_DEFAULT_PORT", port), patch.object(server, "_windows_process_images", return_value=[]), \
                    patch.object(server, "_serves_page") as page, patch.object(server.subprocess, "Popen") as launch:
                with self.assertRaisesRegex(RuntimeError, str(port)):
                    example.start(lambda: False)
                page.assert_not_called()
                launch.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows desktop")
    def test_external_manager_blocks_start_even_without_a_listener(self):
        example = server.ManagerServer(Path(__file__), self.dist)
        with patch.object(server, "_windows_process_images", return_value=["antigravity-tools.exe"]), \
                patch.object(server.subprocess, "Popen") as launch:
            with self.assertRaisesRegex(RuntimeError, "Antigravity Tools"):
                example.start(lambda: False)
            launch.assert_not_called()
        self.assertFalse(self.config.exists())

    @unittest.skipUnless(os.name == "nt", "Windows desktop")
    def test_cancel_while_waiting_for_our_listener_reaps_only_our_process(self):
        example = server.ManagerServer(Path(__file__), self.dist)
        self.enterContext(patch.object(server, "_windows_process_images", return_value=[]))
        self.enterContext(patch.object(server, "_DEFAULT_PORT", free_port()))
        self.enterContext(patch.object(server, "_create_job", return_value=123))
        self.enterContext(patch.object(server.ct, "WinDLL"))
        self.enterContext(patch.object(server, "_interrupt"))
        process = self.enterContext(patch.object(server.subprocess, "Popen")).return_value
        process._handle = 4321
        process.poll.return_value = None
        owner = self.enterContext(patch.object(server, "_owns_listener", return_value=False))
        request = self.enterContext(patch.object(server, "_serves_page"))
        with self.assertRaisesRegex(RuntimeError, "取消"):
            example.start(lambda: owner.called)
        request.assert_not_called()
        process.kill.assert_called_once()
        process.wait.assert_called_once()
        self.assertFalse(example.running())
        self.assertFalse((self.data / ".omini-server.lock").exists())

    @unittest.skipUnless(os.name == "nt", "Windows desktop")
    def test_real_loopback_server_initializes_and_reuses_its_private_config(self):
        if not self.executable.is_file():
            self.skipTest("Requires the packaged server")
        # A live desktop also checks for conflicting image names. Keep the
        # test service private in both directions, even on a developer PC.
        private_image = self.root / f"test-manager-{os.getpid()}.exe"
        shutil.copyfile(self.executable, private_image)
        self.server.executable = private_image
        self.enterContext(patch.object(server, "_EXTERNAL", {private_image.name}))
        self.assertEqual(server._data_directory(), self.data.resolve())
        port = free_port()
        with patch.object(server, "_DEFAULT_PORT", port):
            initial = self.server.start(lambda: False)
        self.assertEqual(initial.url, f"http://127.0.0.1:{port}/")
        self.assertTrue(self.server.running())
        with self.assertRaisesRegex(RuntimeError, "同步失败"):
            self.server.sync_account(initial, "12345678-1234-1234-1234-123456789abc", "classic")
        process = self.server._process
        connection = HTTPConnection("127.0.0.1", port, timeout=3)
        try:
            connection.request("GET", "/api/config", headers={"Authorization": "Bearer " + initial.password})
            self.assertEqual(connection.getresponse().status, 200)
        finally:
            connection.close()
        self.server.stop()
        self.assertIsNotNone(process.poll())
        self.assertFalse(server._owns_listener(process.pid, port))
        self.assertFalse(self.server.running())
        settings = json.loads(self.config.read_bytes())
        self.assertEqual(initial.password, settings["proxy"]["admin_password"])
        self.assertNotEqual(initial.password, settings["proxy"]["api_key"])
        settings["language"] = "zh"
        settings["proxy"].update(port=free_port(), api_key="existing-key", admin_password=None)
        self.config.write_text(json.dumps(settings), encoding="utf-8")
        new = self.server.start(lambda: False)
        self.assertEqual(new.url, f"http://127.0.0.1:{settings['proxy']['port']}/")
        self.assertGreater(len(new.password), 30)
        self.server.stop()
        persisted = json.loads(self.config.read_bytes())
        self.assertEqual(persisted["proxy"]["api_key"], "existing-key")
        self.assertEqual(persisted["language"], "zh")
        self.assertEqual(persisted["proxy"]["admin_password"], new.password)
        self.assertEqual(self.server.start(lambda: False).password, new.password)
        self.server.stop()
        self.assertFalse(self.server.running())


if __name__ == "__main__":
    unittest.main()
