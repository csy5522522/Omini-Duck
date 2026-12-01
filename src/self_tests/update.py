"""Exercise the install center using offline and local HTTP fixtures."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import time

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from updater import GitHubUpdater, verify_installer
import updater
import updater_page


def run_update_test(app_module):
    qt = QApplication.instance() or QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        for name in ("msyh.ttc", "msyhbd.ttc"):
            path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name
            if path.exists():
                QFontDatabase.addApplicationFont(str(path))
    version = app_module.APP_VERSION
    major, minor, patch = version.split(".")
    next_version = f"{major}.{minor}.{int(patch) + 1}"
    payload = b"MZ" + b"update-download-fixture" * 12000
    digest = hashlib.sha256(payload).hexdigest()
    requests = []
    asset_requested = threading.Event()
    resume_asset = threading.Event()
    release_version = version

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            requests.append(self.path)
            if self.path.endswith("/latest"):
                name = f"Omini-Toolbox-{release_version}-Setup.exe"
                body = json.dumps({
                    "tag_name": "v" + release_version,
                    "assets": [{"id": 1, "name": name, "state": "uploaded",
                                "size": len(payload), "digest": "sha256:" + digest}],
                }).encode()
                kind = "application/json"
            elif self.path.endswith("/assets/1"):
                asset_requested.set()
                resume_asset.wait(10)
                body = payload
                kind = "application/octet-stream"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    original_client = updater_page.GitHubUpdater
    original_find = updater_page.find_local_installer
    original_metadata = updater._windows_installer_metadata
    updater_page.GitHubUpdater = lambda version, token: GitHubUpdater(
        version, token, f"http://127.0.0.1:{server.server_port}")
    original_dir, original_settings = app_module.APP_DIR, app_module.SETTINGS_FILE
    report = {}

    def wait_for(condition, seconds=25):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            qt.processEvents()
            if condition():
                return
            time.sleep(0.01)
        raise RuntimeError("Update workflow timed out")

    try:
        with tempfile.TemporaryDirectory(prefix="omini-updater-release-") as directory:
            root = Path(directory)
            fixture = root / "本地安装包" / f"Omini工具箱-{version}-Setup.exe"
            updater_page.find_local_installer = lambda _version: fixture if fixture.is_file() else None
            updater._windows_installer_metadata = lambda _path: ("Omini工具箱", version)
            app_module.APP_DIR = root
            app_module.SETTINGS_FILE = root / "settings.json"
            window = None
            try:
                window = app_module.MainWindow()
                window.resize(1280, 860)
                window.show()
                button = window.version_button
                controller = window.update_controller
                report["version_button"] = button.isEnabled() and f"v{version}" in button.text()

                button.click()
                report["install_center_opens_without_network"] = (
                    controller.center is not None and controller.center.windowTitle() == "安装与更新"
                    and controller.worker is None and not requests
                )
                controller.center.github_button.click()
                wait_for(lambda: controller.message is not None)
                report["no_update"] = controller.message.windowTitle() == "暂无更新" and len(requests) == 1
                report["current_version_badge"] = button.property("updateStatus") == "current"
                controller.message.button(QMessageBox.StandardButton.Ok).click()

                release_version = next_version
                button.click()
                controller.center.github_button.click()
                wait_for(asset_requested.is_set)
                wait_for(lambda: button.property("updateStatus") == "available")
                report["available_version_badge"] = f"v{next_version}" in button.toolTip()
                first_worker = controller.worker
                controller.start()
                report["duplicate_click_ignored"] = controller.worker is first_worker
                cancel = controller.progress.findChild(QPushButton)
                cancel.click()
                resume_asset.set()
                wait_for(lambda: controller.worker is None)
                report["cancel_cleans_download"] = (
                    controller.message is None and window.pending_update is None
                    and not list(root.rglob("*.part")) and not list(root.rglob("*.exe"))
                )

                button.click()
                controller.center.github_button.click()
                wait_for(lambda: controller.message is not None)
                report["automatic_download_and_hash_check"] = (
                    controller.message.windowTitle() == "更新已准备好" and f"v{next_version}" in controller.message.text()
                    and window.isVisible() and window.pending_update is None
                )
                controller.message.button(QMessageBox.StandardButton.No).click()
                report["deferred_install_keeps_window_open"] = window.isVisible() and window.pending_update is None

                fixture.parent.mkdir()
                fixture.write_bytes(payload)
                checksum_path = fixture.with_suffix(".exe.sha256")
                checksum_path.write_text(f"{'0' * 64}  {fixture.name}\n", encoding="utf-8-sig")
                calls_before_local = len(requests)
                button.click()
                controller.center.local_button.click()
                wait_for(lambda: controller.message is not None)
                report["invalid_local_package_rejected"] = (
                    controller.message.windowTitle() == "本地安装包校验失败" and window.pending_update is None
                )
                controller.message.button(QMessageBox.StandardButton.Ok).click()

                checksum_path.write_text(f"{digest}  {fixture.name}\n", encoding="utf-8-sig")
                button.click()
                controller.center.local_button.click()
                wait_for(lambda: controller.message is not None)
                report["offline_local_verification"] = (
                    controller.message.windowTitle() == "本地安装包已准备好" and len(requests) == calls_before_local
                    and window.pending_update is None
                )
                received = []
                capture = received.append
                controller.install_requested.disconnect(window.install_update)
                controller.install_requested.connect(capture)
                controller.message.button(QMessageBox.StandardButton.Yes).click()
                controller.install_requested.disconnect(capture)
                controller.install_requested.connect(window.install_update)
                report["confirmed_local_handoff"] = len(received) == 1 and received[0].path == fixture
                verify_installer(received[0])

                upgrade = fixture.with_name(f"Omini工具箱-{next_version}-Setup.exe")
                upgrade.write_bytes(payload)
                upgrade.with_suffix(".exe.sha256").write_text(
                    f"{digest}  {upgrade.name}\n", encoding="utf-8-sig"
                )
                updater._windows_installer_metadata = lambda _path: ("Omini工具箱", next_version)
                controller.verify_local(upgrade)
                wait_for(lambda: controller.message is not None)
                report["offline_local_upgrade_confirmation"] = (
                    controller.message.windowTitle() == "本地安装包已准备好"
                    and f"升级到 v{next_version}" in controller.message.text()
                    and len(requests) == calls_before_local and window.pending_update is None
                )
                controller.message.button(QMessageBox.StandardButton.No).click()

                image_path = os.environ.get("OMINI_SELF_TEST_IMAGE")
                if image_path:
                    from desktop_theme import apply_desktop_theme

                    path = Path(image_path)
                    apply_desktop_theme(window, True)
                    qt.processEvents()
                    report["dark_screenshot"] = window.grab().save(str(path))
                    apply_desktop_theme(window, False)
                    qt.processEvents()
                    report["light_screenshot"] = window.grab().save(str(path.with_name(path.stem + "-light.png")))
                    window.resize(900, 640)
                    qt.processEvents()
                    report["minimum_screenshot"] = window.grab().save(str(path.with_name(path.stem + "-minimum.png")))

                button.click()
                controller.center.github_button.click()
                wait_for(lambda: controller.message is not None)
                controller.message.button(QMessageBox.StandardButton.Yes).click()
                wait_for(lambda: window.pending_update is not None and not window.isVisible())
                verify_installer(window.pending_update)
                report["verified_install_handoff"] = window.pending_update.sha256 == digest
                report["retry_uses_verified_cache"] = sum(path.endswith("/assets/1") for path in requests) == 2
            finally:
                if window:
                    window.pending_update = None
                    window.quitting = True
                    window.update_controller.stop()
                    resume_asset.set()
                    worker = window.update_controller.worker
                    if worker:
                        worker.wait(30000)
                    window.close()
                    qt.processEvents()
    except Exception as error:
        report["error"] = str(error)
    finally:
        updater_page.GitHubUpdater = original_client
        updater_page.find_local_installer = original_find
        updater._windows_installer_metadata = original_metadata
        app_module.APP_DIR, app_module.SETTINGS_FILE = original_dir, original_settings
        server.shutdown()
        server.server_close()
    log = os.environ.get("OMINI_SELF_TEST_LOG")
    if log:
        Path(log).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if report and all(value is True for value in report.values()) else 1
