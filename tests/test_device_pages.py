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

from PySide6.QtCore import QTime
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

from desktop_settings import DesktopSettingsPage
from device_pages import OminiDeskPage, SyncthingPage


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
        service.start.return_value = self.sync_snapshot(devices=[])
        service.status.return_value = snapshot
        page = self.show_page(SyncthingPage, "FolderPairingService", service)
        service.start.assert_not_called()
        service.status.assert_not_called()
        self.assertFalse(page.share_button.isEnabled())
        self.assertTrue(page.pending_box.isHidden())
        self.assertTrue(page.share_box.isHidden() and page.folders_box.isVisible())
        self.assertTrue(page.add_folder_button.isVisible())
        self.assertFalse(hasattr(page, "folder_id"))

        page.add_folder_button.click()
        self.wait_until(page.share_box.isVisible)
        service.start.assert_called_once()
        self.assertEqual(page.local_id.text(), "SYNCTHING-LOCAL")
        self.assertTrue(page.folder_action_row.isHidden())
        page.copy_button.click()
        self.assertEqual(self.qt.clipboard().text(), "SYNCTHING-LOCAL")
        self.qt.clipboard().clear()

        page.peer_id.setText(" PEER ")
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            page.choose_button.click()
        page.share_button.click()
        self.wait_ready(page)
        service.share_new_folder.assert_called_once_with("PEER", self.root, label=self.root.name)
        self.assertTrue(page.share_box.isHidden())
        self.assertIn("1/1", page.service_status.text())

        service.status.return_value = self.sync_snapshot(
            pending_devices=[{"device_id": "NEW", "name": "同事"}],
            pending=[{"device_id": "PEER", "folder_id": "receive", "label": "接收示例"}],
        )
        page.refresh_status()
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
        page.add_folder_button.click()
        try:
            self.wait_until(entered.is_set)
            self.assertEqual(page.add_folder_button.text(), "取消启动")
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
        page.start_sync()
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
        page.stop_sync()
        self.wait_ready(page)
        service.stop.assert_called_once_with(remember=True)
        self.assertFalse(page.wants_background)
        self.assertTrue(page.add_folder_button.isVisible())

    def test_existing_devices_only_ask_for_the_target_when_needed(self):
        service = Mock()
        service.start.return_value = service.status.return_value = self.sync_snapshot()
        page = self.show_page(SyncthingPage, "FolderPairingService", service)
        page.start_sync()
        self.wait_ready(page)
        with patch.object(QInputDialog, "getItem") as target, \
                patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            page.add_folder_button.click()
        self.wait_ready(page)
        target.assert_not_called()
        service.share_new_folder.assert_called_once_with("PEER", self.root, label=self.root.name)

        service.status.return_value = self.sync_snapshot(devices=[{"id": "PEER"}, {"id": "OTHER", "name": "笔记本"}])
        page.refresh_status()
        self.wait_ready(page)
        with patch.object(QInputDialog, "getItem", return_value=("笔记本 · OTHER", True)) as target, \
                patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            page.add_folder_button.click()
        self.wait_ready(page)
        target.assert_called_once()
        service.share_new_folder.assert_called_with("OTHER", self.root, label=self.root.name)

    def test_settings_save_each_schedule_and_sync_now_through_folder_service(self):
        service = Mock()
        preferences = {"mode": "interval", "scan_interval_seconds": 45, "interval_minutes": 18, "daily_time": "07:30"}
        service.sync_preferences.return_value = preferences
        service.configure_sync.side_effect = lambda **options: options
        service.start.return_value = service.status.return_value = self.sync_snapshot()
        page = self.show_page(SyncthingPage, "FolderPairingService", service)
        settings = DesktopSettingsPage(self.root, source_launcher=self.root / "app.py", tray_available=True)
        self.addCleanup(settings.deleteLater)
        settings.sync_preferences_submitted.connect(page.save_sync_preferences)
        settings.sync_now_requested.connect(page.sync_now)
        settings.sync_stop_requested.connect(page.stop_sync)
        page.sync_preferences_changed.connect(settings.apply_sync_preferences)
        page.sync_activity_changed.connect(settings.set_sync_activity)
        page.sync_feedback.connect(settings.show_sync_feedback)
        page.load_sync_preferences()
        self.assertEqual(settings.sync_mode.currentData(), "interval")
        self.assertEqual(settings.sync_interval.value(), 18)
        self.assertTrue(settings.sync_now_button.isEnabled())
        self.assertFalse(settings.sync_interval.isHidden())
        self.assertTrue(settings.sync_daily_time.isHidden())

        service.has_shared_folders.return_value = False
        settings.sync_now_button.click()
        self.wait_ready(page)
        service.start.assert_not_called()
        service.sync_now.assert_not_called()
        self.assertIn("先在「文件夹」页添加", settings.sync_status.text())

        settings.sync_mode.setCurrentIndex(settings.sync_mode.findData("daily"))
        self.assertFalse(settings.sync_daily_time.isHidden())
        self.assertTrue(settings.sync_interval.isHidden())
        settings.sync_daily_time.setTime(QTime(19, 45))
        settings.sync_save_button.click()
        self.wait_ready(page)
        service.configure_sync.assert_called_once_with(**{**preferences, "mode": "daily", "daily_time": "19:45"})
        self.assertIn("已保存", settings.sync_status.text())
        service.start.assert_not_called()

        service.has_shared_folders.return_value = True
        self.assertTrue(settings.sync_now_button.isEnabled())
        settings.sync_now_button.click()
        self.wait_ready(page)
        service.start.assert_called_once()
        self.assertFalse(service.start.call_args.kwargs["remember"])
        service.sync_now.assert_called_once_with()
        self.assertTrue(page.wants_background)
        self.assertIn("立即同步", settings.sync_status.text())

    def test_schedule_error_remains_visible_in_settings_when_folder_page_is_hidden(self):
        service = Mock()
        service.start.return_value = self.sync_snapshot()
        page = self.show_page(SyncthingPage, "FolderPairingService", service)
        settings = DesktopSettingsPage(self.root, source_launcher=self.root / "app.py", tray_available=True)
        self.addCleanup(settings.deleteLater)
        page.sync_feedback.connect(settings.show_sync_feedback)
        page.sync_schedule_error_changed.connect(settings.show_sync_schedule_error)
        page.start_sync()
        self.wait_ready(page)

        page.hide()
        service.runtime_health.return_value = True, "同步引擎尚未响应。"
        page._poll_status()
        service.status.assert_not_called()
        self.assertIn("同步引擎尚未响应", settings.sync_schedule_warning.text())
        self.assertFalse(page.schedule_warning.isHidden())
        self.assertIn("已启动", settings.sync_status.text())

        service.runtime_health.return_value = False, "同步引擎尚未响应。"
        service.status.return_value = self.sync_snapshot(running=False, folders=[], schedule_error="同步引擎尚未响应。")
        page._poll_status()
        self.wait_ready(page)
        self.assertFalse(page.wants_background)
        self.assertIn("同步引擎尚未响应", settings.sync_schedule_warning.text())

        page.start_sync()
        self.wait_ready(page)
        self.assertTrue(page.schedule_warning.isHidden())
        self.assertTrue(settings.sync_schedule_warning.isHidden())

    def test_ominidesk_shows_id_and_hosts_session_after_import(self):
        backend = Mock()
        configured = SimpleNamespace(id_server="id.fixture.test:21116", relay_server="relay.fixture.test:21117",
                                     public_key=base64.b64encode(bytes(range(32))).decode("ascii"))
        backend.load_settings.return_value = None
        backend.save_settings.return_value = configured
        backend.get_local_id.side_effect = ["", "123456789"]
        page = self.show_page(OminiDeskPage, "RemoteDesktop", backend)
        backend.ensure_client.assert_not_called()
        self.assertTrue(page.settings_panel.isHidden())
        page.settings_button.click()
        config_file = self.root / "import-fixture.json"
        config_file.write_text(json.dumps(vars(configured)), encoding="utf-8")
        with patch.object(QFileDialog, "getOpenFileName", return_value=(str(config_file), "JSON")):
            page.import_button.click()
        self.assertEqual(page.id_server.text(), configured.id_server)
        backend.save_settings.assert_not_called()
        page.save_button.click()
        self.wait_until(lambda: page.copy_button.isEnabled())
        backend.save_settings.assert_called_once_with(configured.id_server, configured.relay_server, configured.public_key)
        backend.prepare_receiver.assert_called_once_with(allow_reconfigure=False)
        self.assertEqual(page.local_id.text(), "123 456 789")
        self.assertTrue(page.settings_panel.isHidden())
        page.copy_button.click()
        self.assertEqual(self.qt.clipboard().text(), "123456789")
        self.qt.clipboard().clear()

        with patch.object(page.host, "start") as start:
            page.peer_id.setText("123456789")
            page.connect_button.click()
            start.assert_not_called()
            page.peer_id.setText("234 567 890")
            page.connect_button.click()
            start.assert_called_once_with(backend, "234567890")
            self.assertTrue(page.session.isVisible())
            page.host.session_changed.emit(False)
            self.assertTrue(page.home.isVisible())
            self.assertTrue(page.session.isHidden())
        backend.open_client.assert_not_called()

    def test_ominidesk_confirms_changes_to_existing_receiver_settings(self):
        from remote_desktop import ReceiverConfigurationRequired

        backend = Mock()
        backend.load_settings.return_value = SimpleNamespace(id_server="a", relay_server="b", public_key="c")
        backend.prepare_receiver.side_effect = [ReceiverConfigurationRequired("请确认连接设置。"), None]
        backend.get_local_id.return_value = "123456789"
        page = self.show_page(OminiDeskPage, "RemoteDesktop", backend)
        self.wait_ready(page)
        self.assertTrue(page.migrate_button.isVisible())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            page.migrate_button.click()
        self.assertEqual(backend.prepare_receiver.call_count, 1)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            page.migrate_button.click()
        self.wait_ready(page)
        backend.prepare_receiver.assert_called_with(allow_reconfigure=True)
        self.assertTrue(page.copy_button.isEnabled())
        self.assertTrue(page.migrate_button.isHidden())
