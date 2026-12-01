"""Real local HTTP transfer, integrity failures, private auth and update UI actions."""
import dataclasses
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QWidget

from updater import (GitHubUpdater, Installer, TokenStore, UpdateCancelled, UpdateError, find_local_installer,
                     launch_installer, local_installer, select_release, verify_installer, version_tuple)
from updater_page import DesktopUpdateController

PAYLOAD = b"MZ" + b"verified-installer-fixture" * 12000
HASH = hashlib.sha256(PAYLOAD).hexdigest()
NAME = "Omini-Toolbox-1.1.2-Setup.exe"


def release_data():
    return {"tag_name": "v1.1.2", "body": "检查更新与下载安装", "draft": False, "prerelease": False,
            "assets": [{"id": 1, "name": NAME, "state": "uploaded", "size": len(PAYLOAD), "digest": "sha256:" + HASH},
                       {"id": 2, "name": NAME + ".sha256", "state": "uploaded", "size": 100}]}


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Authorization", "")))
        status = self.server.status
        if status:
            self.send_response(status)
            self.end_headers()
            return
        if self.path.endswith("/latest"):
            body = json.dumps(self.server.release).encode()
            content_type = "application/json"
        elif self.path.endswith("/assets/2"):
            body = (self.server.hash + "  " + NAME + "\n").encode()
            content_type = "application/octet-stream"
        elif self.path.endswith("/assets/1") and self.server.redirect:
            self.send_response(302)
            self.send_header("Location", self.server.redirect)
            self.end_headers()
            return
        else:
            body = self.server.payload
            content_type = "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionResetError, BrokenPipeError):
            pass


class UpdaterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="omini-update-test-")
        self.root = Path(self.temp.name)
        self.server = self.make_server()
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.client = GitHubUpdater("1.1.1", "private-token-fixture", self.url)

    def make_server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        server.daemon_threads = True
        server.seen = []
        server.status = None
        server.release = release_data()
        server.payload = PAYLOAD
        server.hash = HASH
        server.redirect = None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def tearDown(self):
        self.client.close()
        self.server.shutdown()
        self.server.server_close()
        self.temp.cleanup()
        self.qt.processEvents()

    def wait_panel(self, page):
        deadline = time.monotonic() + 8
        while page.worker and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertIsNone(page.worker)

    def test_semantic_versions_stable_only_and_no_downgrade(self):
        self.assertGreater(version_tuple("v1.1.10"), version_tuple("1.1.9"))
        with self.assertRaises(UpdateError):
            version_tuple("v1.2.3-rc1")
        for current in ("1.1.2", "2.0.0"):
            client = GitHubUpdater(current, api_root=self.url)
            try:
                self.assertIsNone(client.check())
            finally:
                client.close()
        data = release_data()
        data["prerelease"] = True
        with self.assertRaises(UpdateError):
            select_release(data)

    def test_authenticated_check_download_hash_and_cache(self):
        release = self.client.check()
        progress = []
        artifact = self.client.download(release, self.root, progress=lambda a, b: progress.append((a, b)))
        self.assertEqual(artifact.path.read_bytes(), PAYLOAD)
        self.assertEqual(progress[-1], (len(PAYLOAD), len(PAYLOAD)))
        self.assertTrue(all(auth == "Bearer private-token-fixture" for _, auth in self.server.seen))
        asset_calls = sum(path.endswith("/assets/1") for path, _ in self.server.seen)
        self.client.download(release, self.root)
        self.assertEqual(sum(path.endswith("/assets/1") for path, _ in self.server.seen), asset_calls)
        self.assertFalse(list(self.root.rglob("*.part")))

    def test_checksum_fallback_and_failures_never_create_executable(self):
        release = self.client.check()
        fallback = dataclasses.replace(release, digest="")
        self.assertEqual(self.client.download(fallback, self.root / "fallback").sha256, HASH)
        self.server.hash = "0" * 64
        with self.assertRaisesRegex(UpdateError, "不一致"):
            self.client.download(release, self.root / "bad-checksum")
        self.server.hash = HASH
        self.server.payload = b"MZ" + b"bad" * 100
        with self.assertRaisesRegex(UpdateError, "校验未通过"):
            self.client.download(release, self.root / "corrupt")
        self.assertFalse(list((self.root / "corrupt").rglob("*.exe")))
        self.assertFalse(list(self.root.rglob("*.part")))

    def test_cancel_during_transfer_cleans_partial_file(self):
        release = self.client.check()
        cancel = threading.Event()
        with self.assertRaises(UpdateCancelled):
            self.client.download(release, self.root, cancel, lambda *_: cancel.set())
        self.assertFalse(list(self.root.rglob("*.exe")))
        self.assertFalse(list(self.root.rglob("*.part")))

    def test_storage_redirect_strips_token_and_untrusted_redirect_is_blocked(self):
        storage = self.make_server()
        storage_url = f"http://localhost:{storage.server_port}/download"
        try:
            self.server.redirect = storage_url
            validate = self.client._valid_url
            with patch.object(self.client, "_valid_url", side_effect=lambda url: url == storage_url or validate(url)):
                self.client.download(self.client.check(), self.root)
            self.assertEqual(storage.seen, [("/download", "")])
            self.server.redirect = "https://example.com/untrusted.exe"
            with self.assertRaisesRegex(UpdateError, "官方分发域名"):
                self.client.download(self.client.check(), self.root / "untrusted")
        finally:
            storage.shutdown()
            storage.server_close()

    def test_private_auth_errors_do_not_include_token(self):
        for status in (401, 403, 404, 429):
            self.server.status = status
            with self.subTest(status=status), self.assertRaises(UpdateError) as context:
                self.client.check()
            self.assertNotIn("private-token-fixture", str(context.exception))

    def test_encrypted_token_restart_and_clear(self):
        path = self.root / "credentials.json"
        store = TokenStore(path)
        store.save("private-token-fixture", True)
        self.assertNotIn("private-token-fixture", path.read_text())
        self.assertEqual(TokenStore(path).token, "private-token-fixture")
        store.save("", False)
        self.assertFalse(path.exists())

    def test_tampered_installer_is_not_launched(self):
        artifact = self.client.download(self.client.check(), self.root)
        with patch("updater.subprocess.Popen") as launch:
            launch_installer(artifact)
            self.assertEqual(launch.call_args.args[0][0], str(artifact.path))
            self.assertEqual(launch.call_args.kwargs["env"]["PYINSTALLER_RESET_ENVIRONMENT"], "1")
            artifact.path.write_bytes(b"MZtampered")
            with self.assertRaises(UpdateError):
                launch_installer(artifact)
            self.assertEqual(launch.call_count, 1)

    def test_discover_local_versioned_package_and_check_sidecar_filename(self):
        installed = self.root / "artifacts" / "installers" / "1.1.2" / "Omini工具箱-1.1.2-Setup.exe"
        installed.parent.mkdir(parents=True)
        installed.write_bytes(PAYLOAD)
        checksum = installed.with_suffix(".exe.sha256")
        checksum.write_text(f"{HASH}  {NAME}\n", encoding="utf-8-sig")
        with patch("updater.PROJECT_ROOT", self.root):
            self.assertEqual(find_local_installer("1.1.2"), installed)
        with self.assertRaisesRegex(UpdateError, "另一个文件"):
            local_installer(installed, "1.1.2")
        checksum.write_text(f"{HASH}  {installed.name}\n", encoding="utf-8-sig")
        with patch("updater._windows_installer_metadata", return_value=("Omini工具箱", "1.1.2")):
            self.assertEqual(local_installer(installed, "1.1.1"), Installer(installed, HASH, "1.1.2"))
            self.assertEqual(local_installer(installed, "1.1.2"), Installer(installed, HASH, "1.1.2"))
            with self.assertRaisesRegex(UpdateError, "低于当前版本 v1.1.3"):
                local_installer(installed, "1.1.3")
        with patch("updater._windows_installer_metadata", return_value=("Omini工具箱", "1.1.1")):
            with self.assertRaisesRegex(UpdateError, "产品与版本必须匹配 Omini 工具箱 v1.1.2"):
                local_installer(installed, "1.1.1")
        checksum.unlink()
        with self.assertRaisesRegex(UpdateError, "校验文件"):
            local_installer(installed, "1.1.2")

    def test_discover_latest_completed_release_with_matching_sidecar(self):
        runs = self.root / "artifacts" / "windows-release" / "v1.1.2"
        candidates = []
        for run_id in ("20260101-a", "20260102-b", "20260103-c", "20260104-d"):
            run = runs / run_id
            asset = run / "assets" / NAME
            asset.parent.mkdir(parents=True)
            asset.write_bytes(PAYLOAD)
            candidates.append(asset)
            if run_id != "20260104-d":
                (run / "release-manifest.json").write_text("{}", encoding="utf-8")
            if run_id != "20260103-c":
                asset.with_suffix(".exe.sha256").write_text(HASH, encoding="ascii")
        with patch("updater.PROJECT_ROOT", self.root), patch("updater._desktop_directory", return_value=self.root):
            self.assertEqual(find_local_installer("1.1.2"), candidates[1])
            self.assertIsNone(find_local_installer("1.1.3"))

    @unittest.skipUnless(sys.platform == "win32", "Windows version resource")
    def test_other_product_is_rejected_even_with_a_matching_checksum(self):
        installer = self.root / NAME
        data = Path(sys.executable).read_bytes()
        installer.write_bytes(data)
        installer.with_suffix(".exe.sha256").write_text(
            hashlib.sha256(data).hexdigest(), encoding="utf-8")
        with self.assertRaisesRegex(UpdateError, "产品与版本"):
            local_installer(installer, "1.1.2")

    def test_install_center_supports_manual_offline_selection_and_confirmation(self):
        installer = self.root / NAME
        installer.write_bytes(PAYLOAD)
        installer.with_suffix(".exe.sha256").write_text(f"{HASH}  {NAME}\n", encoding="utf-8")
        window = QWidget()
        window.show()
        controller = DesktopUpdateController("1.1.1", self.root / "ui", window)
        requested = []
        controller.install_requested.connect(requested.append)
        try:
            with patch("updater_page.find_local_installer", return_value=None), \
                    patch("updater_page.QFileDialog.getOpenFileName", return_value=(str(installer), "")) as choose, \
                    patch("updater._windows_installer_metadata", return_value=("Omini工具箱", "1.1.2")), \
                    patch("updater_page.GitHubUpdater") as online:
                controller.open_install_center()
                controller.center.local_button.click()
                choose.assert_called_once()
                self.wait_panel(controller)
                self.assertEqual(controller.message.windowTitle(), "本地安装包已准备好")
                self.assertIn("升级到 v1.1.2", controller.message.text())
                self.assertEqual(requested, [])
                controller.message.button(QMessageBox.StandardButton.Yes).click()
                self.assertEqual(requested, [Installer(installer, HASH, "1.1.2")])
                online.assert_not_called()
        finally:
            controller.stop()
            if controller.worker:
                controller.worker.wait(30000)
            window.close()
            window.deleteLater()

    def test_update_controller_downloads_and_confirms_install_handoff(self):
        def local_client(version, token):
            return GitHubUpdater(version, token, self.url)

        update_root = self.root / "ui"
        old_credentials = update_root / "credentials.json"
        TokenStore(old_credentials).save("private-token-fixture", True)
        original_credentials = old_credentials.read_bytes()
        window = QWidget()
        window.show()
        controller = DesktopUpdateController("1.1.1", update_root, window)
        requested = []
        controller.install_requested.connect(requested.append)
        try:
            with patch("updater_page.GitHubUpdater", side_effect=local_client):
                controller.start()
                self.assertIsNotNone(controller.progress)
                self.wait_panel(controller)
                self.assertIsNone(controller.progress)
                self.assertIsNotNone(controller.message)
                self.assertIn("1.1.2", controller.message.text())
                self.assertEqual(requested, [])
                controller.message.button(QMessageBox.StandardButton.Yes).click()
                self.assertEqual(len(requested), 1)
                verify_installer(requested[0])
                self.assertTrue(self.server.seen and all(not auth for _, auth in self.server.seen))
                self.assertEqual(old_credentials.read_bytes(), original_credentials)
        finally:
            controller.stop()
            if controller.worker:
                controller.worker.wait(30000)
            window.close()
            window.deleteLater()

    def test_background_status_checks_only_metadata_and_never_claims_offline_is_current(self):
        window = QWidget()
        controller = DesktopUpdateController("1.1.1", self.root / "ui", window)
        states = []
        controller.status_changed.connect(lambda status, version: states.append((status, version)))
        try:
            with patch("updater_page.GitHubUpdater",
                       side_effect=lambda version, token: GitHubUpdater(version, token, self.url)):
                for current, http_status in (("1.1.1", None), ("1.1.2", None), ("1.1.2", 503)):
                    controller.version = current
                    self.server.status = http_status
                    controller.check_status()
                    deadline = time.monotonic() + 8
                    while controller.status_worker and time.monotonic() < deadline:
                        QTest.qWait(10)
                    self.assertIsNone(controller.status_worker)
            self.assertEqual(states, [("available", "1.1.2"), ("current", ""), ("unknown", "")])
            self.assertEqual(len(self.server.seen), 3)
            self.assertTrue(all(path.endswith("/releases/latest") and not auth for path, auth in self.server.seen))
            self.assertIsNone(controller.message)
        finally:
            controller.stop()
            if controller.status_worker:
                controller.status_worker.wait(30000)
            window.deleteLater()


if __name__ == "__main__":
    unittest.main()
