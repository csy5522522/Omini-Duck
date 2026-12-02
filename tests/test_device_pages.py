"""Qt tests for the on-demand folder sync and native remote assistance pages."""
import base64
import json
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from device_pages import RustDeskPage, SyncthingPage


class DevicePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="omini-device-ui-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def show_page(self, page_type, factory, backend):
        with patch(f"device_pages.{factory}", return_value=backend):
            page = page_type(self.root)
        self.addCleanup(self.close_page, page)
        page.resize(900, 720)
        page.show()
        self.qt.processEvents()
        return page

    def close_page(self, page):
        page.stop()
        self.wait_until(lambda: all(not worker.isRunning() for worker in page.active_workers()))
        page.close()
        page.deleteLater()
        self.qt.processEvents()

    def wait_until(self, predicate, *, timeout=3):
        end = time.monotonic() + timeout
        while not predicate() and time.monotonic() < end:
            QTest.qWait(10)
        self.assertTrue(predicate())

    def wait_ready(self, page):
        self.wait_until(lambda: page._worker is None)

    @staticmethod
    def sync_snapshot(**fields):
        folder = {"id": "work", "label": "工作共享", "state": "up-to-date", "paused": False, "path": "C:/work"}
        return {"running": True, "device_id": "SYNCTHING-LOCAL", "devices": [{"id": "PEER", "connected": True}],
                "folders": [folder], "pending": [], "pending_devices": [], **fields}

    def test_syncthing_actions_and_invitations_use_explicit_selection(self):
        service = Mock()
        snapshot = self.sync_snapshot()
        service.start.return_value = snapshot
        service.status.return_value = snapshot
        page = self.show_page(SyncthingPage, "FolderPairingService", service)
        service.start.assert_not_called()
        service.status.assert_not_called()
        self.assertFalse(page.share_button.isEnabled())
        self.assertTrue(page.pending_box.isHidden())
        self.assertTrue(page.share_box.isHidden() and page.folders_box.isHidden())

        page.start_button.click()
        self.wait_ready(page)
        service.start.assert_called_once()
        self.assertEqual(page.local_id.text(), "SYNCTHING-LOCAL")
        self.assertIn("1/1", page.service_status.text())
        self.assertTrue(page.folders_box.isVisible() and page.share_box.isHidden())
        self.assertTrue(page.folder_action_row.isHidden())
        page.copy_button.click()
        self.assertEqual(self.qt.clipboard().text(), "SYNCTHING-LOCAL")
        self.qt.clipboard().clear()

        page.share_toggle.click()
        self.assertTrue(page.share_box.isVisible())
        page.peer_id.setText(" PEER ")
        page.add_peer_button.click()
        self.wait_ready(page)
        service.add_device.assert_called_once_with("PEER")
        page.folder_id.setText("work")
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            page.choose_button.click()
        page.share_button.click()
        self.wait_ready(page)
        service.pair.assert_called_once_with("PEER", self.root, "work")

        service.status.return_value = self.sync_snapshot(
            pending_devices=[{"device_id": "NEW", "name": "同事"}],
            pending=[{"device_id": "PEER", "folder_id": "receive", "label": "接收示例"}],
        )
        page.refresh_button.click()
        self.wait_ready(page)
        self.assertTrue(page.pending_box.isVisible())
        page.pending.setCurrentRow(0)
        page.accept_button.click()
        self.wait_ready(page)
        service.add_device.assert_called_with("NEW", name="同事")
        page.pending.setCurrentRow(1)
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            page.accept_button.click()
        self.wait_ready(page)
        service.accept_folder.assert_called_once_with("PEER", "receive", self.root, label="接收示例")

        page.folders.setCurrentRow(0)
        self.assertTrue(page.folder_action_row.isVisible())
        page.scan_button.click()
        self.wait_ready(page)
        service.scan.assert_called_once_with("work")
        service.status.return_value = self.sync_snapshot(folders=[{"id": "work", "state": "paused", "paused": True}])
        page.pause_button.click()
        self.wait_ready(page)
        service.set_folder_paused.assert_called_once_with("work", True)
        self.assertEqual(page.pause_button.text(), "继续")
        self.assertFalse(page.scan_button.isEnabled())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            page.remove_button.click()
        service.remove_folder.assert_not_called()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            page.remove_button.click()
        self.wait_ready(page)
        service.remove_folder.assert_called_once_with("work")

    def test_exit_cancels_pending_sync_start_and_then_stops_the_owned_service(self):
        service = Mock()
        entered, release = Event(), Event()
        cancelled_before_exit = []

        def start(*, progress, cancelled):
            entered.set()
            release.wait(3)
            cancelled_before_exit.append(cancelled())
            return self.sync_snapshot()

        service.start.side_effect = start
        page = self.show_page(SyncthingPage, "FolderPairingService", service)
        page.start_button.click()
        try:
            self.wait_until(entered.is_set)
            self.assertEqual(page.stop_button.text(), "取消启动")
            page.stop()
            self.assertTrue(any(worker.isRunning() for worker in page.active_workers()))
            service.stop.assert_not_called()
        finally:
            release.set()
        self.wait_until(lambda: all(not worker.isRunning() for worker in page.active_workers()))
        self.assertEqual(cancelled_before_exit, [True])
        page.stop()
        service.stop.assert_called_once()

    def test_folder_rows_only_mark_confirmed_completion_as_synchronized(self):
        service = Mock()
        states = ["peer-offline", "waiting-send", "waiting-receive", "up-to-date", "idle"]
        service.start.return_value = self.sync_snapshot(folders=[{"id": state, "state": state} for state in states])
        page = self.show_page(SyncthingPage, "FolderPairingService", service)
        page.start_button.click()
        self.wait_ready(page)
        self.assertEqual([page.folders.item(i).text().split(" · ", 1)[1] for i in range(len(states))],
                         ["等待对方上线", "同步中 · 待发送", "同步中 · 待接收", "已同步", "等待确认"])

    def test_resumes_only_if_requested_and_manual_stop_forgets_the_request(self):
        service = Mock()
        service.auto_start_requested.side_effect = [False, True]
        service.start.return_value = self.sync_snapshot()
        service.status.return_value = self.sync_snapshot(running=False, folders=[], devices=[])
        page = self.show_page(SyncthingPage, "FolderPairingService", service)
        page.resume_if_requested()
        service.start.assert_not_called()
        page.hide()
        page.resume_if_requested()
        self.wait_ready(page)
        service.start.assert_called_once()
        self.assertTrue(page.wants_background)
        page.show()
        page.stop_button.click()
        self.wait_ready(page)
        service.stop.assert_called_once_with(remember=True)
        self.assertFalse(page.wants_background)
        self.assertTrue(page.start_button.isVisible())

    def test_rustdesk_passes_config_and_connection_to_native_client(self):
        backend = Mock()
        configured = SimpleNamespace(id_server="id.fixture.test:21116", relay_server="relay.fixture.test:21117",
                                     public_key=base64.b64encode(bytes(range(32))).decode("ascii"))
        backend.load_settings.return_value = None
        backend.find_client.return_value = None
        backend.ensure_client.return_value = self.root / "fixture-rustdesk.exe"
        backend.save_settings.return_value = configured
        backend.native_settings_text.return_value = "fixture-native-config"
        backend.get_local_id.side_effect = ["", "123456789"]
        page = self.show_page(RustDeskPage, "RemoteDesktop", backend)
        self.wait_ready(page)
        backend.ensure_client.assert_not_called()
        backend.open_client.assert_not_called()
        backend.get_local_id.assert_not_called()
        self.assertIn("尚未配置", page.route_status.text())
        self.assertTrue(page.settings_panel.isHidden())
        self.assertFalse(page.copy_settings_button.isEnabled())
        self.assertIn("缺少可用客户端", page.client_status.text())
        self.assertTrue(page.install_button.isVisible())
        self.assertFalse(page.connect_button.isEnabled())

        page.settings_button.click()
        config_file = self.root / "import-fixture.json"
        config_file.write_text(json.dumps(vars(configured)), encoding="utf-8")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(config_file), "JSON")):
            page.import_button.click()
        self.wait_ready(page)
        backend.save_settings.assert_not_called()
        self.assertEqual(page.id_server.text(), configured.id_server)
        self.assertEqual(page.relay_server.text(), configured.relay_server)
        self.assertEqual(page.public_key.text(), configured.public_key)
        self.assertIn("尚未配置", page.route_status.text())
        page.save_button.click()
        self.wait_ready(page)
        backend.save_settings.assert_called_once_with(configured.id_server, configured.relay_server, configured.public_key)
        self.assertIn(configured.relay_server, page.route_status.text())
        page.copy_settings_button.click()
        self.wait_ready(page)
        self.assertEqual(self.qt.clipboard().text(), "fixture-native-config")

        page.install_button.click()
        self.wait_ready(page)
        backend.ensure_client.assert_called_once()
        self.assertTrue(page.install_button.isHidden())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            page.receive_button.click()
        backend.prepare_receiver.assert_not_called()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            page.receive_button.click()
        self.wait_ready(page)
        backend.prepare_receiver.assert_called_once()

        page.read_id_button.click()
        self.wait_ready(page)
        self.assertFalse(page.copy_button.isEnabled())
        self.assertIn("原生窗口", page.status.text())
        page.read_id_button.click()
        self.wait_ready(page)
        page.copy_button.click()
        self.assertEqual(self.qt.clipboard().text(), "123456789")
        self.qt.clipboard().clear()
        page.peer_id.setText(" 234567890 ")
        page.connect_button.click()
        self.wait_ready(page)
        backend.connect.assert_called_once_with("234567890")
        self.assertIn("原生窗口", page.status.text())
        backend.ensure_client.assert_called_once()

        page.open_button.click()
        self.wait_ready(page)
        backend.open_client.assert_called_once()
