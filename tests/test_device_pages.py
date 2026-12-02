"""Qt tests for the on-demand folder sync and native remote assistance pages."""
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import Mock, patch

from PySide6.QtCore import QTime, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QLabel, QMessageBox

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

    def open_folder_receiver(self, page):
        page.add_folder_button.click()
        self.wait_until(lambda: page.share_box.isVisible() and page._worker is None)
        tabs = page.share_box.tabBar()
        QTest.mouseClick(tabs, Qt.MouseButton.LeftButton, pos=tabs.tabRect(1).center())

    @staticmethod
    def sync_snapshot(**fields):
        folder = {"id": "work", "label": "工作共享", "state": "up-to-date", "paused": False, "path": "C:/work"}
        return {"running": True, "device_id": "SYNCTHING-LOCAL", "devices": [{"id": "PEER", "connected": True}],
                "folders": [folder], "pending": [], "pending_devices": [], **fields}

    def test_syncthing_actions_and_invitations_use_explicit_selection(self):
        service = Mock()
        invites = Mock()
        calls = []

        def redeemed(*args, **kwargs):
            calls.append(get_ident())
            return "PEER"

        invites.redeem.side_effect = redeemed
        snapshot = self.sync_snapshot()
        service.start.return_value = self.sync_snapshot(devices=[])
        service.status.return_value = snapshot
        with patch("device_pages.DeviceInvites", return_value=invites):
            page = self.show_page(SyncthingPage, "FolderPairingService", service)
        service.start.assert_not_called()
        service.status.assert_not_called()
        self.assertFalse(page.share_button.isEnabled())
        self.assertTrue(page.pending_box.isHidden())
        self.assertTrue(page.share_box.isHidden() and page.folders_box.isVisible())
        self.assertTrue(page.add_folder_button.isVisible())
        self.assertFalse(hasattr(page, "folder_id"))

        page.add_folder_button.click()
        self.wait_until(lambda: page.share_box.isVisible() and page._worker is None)
        self.assertEqual([page.share_box.tabText(i) for i in range(page.share_box.count())], ["分享文件夹", "接收文件夹"])
        self.assertIs(page.share_box.currentWidget(), page.share_panel)
        service.start.assert_called_once()
        invites.issue.assert_not_called()
        self.assertFalse(page.local_id.isVisible())
        self.assertFalse(page.local_code.isVisible())
        self.assertTrue(page.peer_id.isVisible())
        self.assertTrue(page.peer_code.isVisible())
        self.assertTrue(page.folder_action_row.isHidden())

        page.peer_id.setText("006789")
        self.assertFalse(page.share_button.isEnabled())
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            page.choose_button.click()
        page.peer_code.setText("000123")
        self.assertEqual(page.share_button.text(), "配对并共享")
        invites.redeem.assert_not_called()
        service.share_new_folder.assert_not_called()
        page.share_button.click()
        self.wait_ready(page)
        invites.redeem.assert_called_once_with("folder", "006789", "000123", requester_device_id="SYNCTHING-LOCAL")
        service.share_new_folder.assert_called_once_with("PEER", self.root, label=self.root.name)
        self.assertEqual(len(calls), 1)
        self.assertNotIn(get_ident(), calls)
        self.assertTrue(page.share_box.isHidden())
        self.assertIn("1/1", page.service_status.text())

        service.status.return_value = self.sync_snapshot(
            pending_devices=[{"device_id": "NEW", "name": "同事"}],
            pending=[{"device_id": "PEER", "folder_id": "receive", "label": "接收示例"},
                     {"device_id": "NEW", "folder_id": "unknown", "label": "外部邀请"}],
        )
        page.refresh_status()
        self.wait_ready(page)
        self.assertTrue(page.pending_box.isVisible())
        self.assertEqual(page.pending.count(), 1)
        page.pending.setCurrentRow(0)
        with (patch.object(QFileDialog, "getExistingDirectory", return_value=""),
              patch.object(QMessageBox, "question") as confirm):
            page.accept_button.click()
            confirm.assert_not_called()
        original = self.root / "接收示例"
        original.mkdir()
        marker = original / "already-here.txt"
        marker.write_text("private")
        target = self.root / "接收示例 (2)"
        with patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as confirm:
                page.accept_button.click()
                self.assertIn(str(target), confirm.call_args.args[2])
                self.assertIn("双向同步", confirm.call_args.args[2])
            self.assertFalse(target.exists())
            service.accept_folder.assert_not_called()
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                page.accept_button.click()
        self.wait_ready(page)
        service.add_device.assert_not_called()
        service.accept_folder.assert_called_once_with("PEER", "receive", target, label="接收示例", create=True)
        self.assertIn(str(target), page.status.text())
        self.assertEqual(marker.read_text(), "private")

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

    def test_receiving_into_existing_directory_requires_explicit_menu_choice_and_confirmation(self):
        service = Mock()
        service.status.return_value = self.sync_snapshot(
            devices=[{"id": "PEER", "name": "同事的电脑"}],
            pending=[{"device_id": "PEER", "folder_id": "offered", "label": "项目"}],
        )
        page = self.show_page(SyncthingPage, "FolderPairingService", service)
        page._apply_snapshot(service.status.return_value)
        page.pending.setCurrentRow(0)
        self.assertEqual(page.accept_button.text(), "接收到新文件夹")
        action, = page.accept_button.menu().actions()
        self.assertEqual(action.text(), "使用已有目录…")
        marker = self.root / "已有文件.txt"
        marker.write_text("keep", encoding="utf-8")
        answers = iter((QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes))
        prompts = []

        def respond(dialog):
            self.assertEqual(dialog.standardButton(dialog.defaultButton()), QMessageBox.StandardButton.Cancel)
            self.assertEqual(dialog.textFormat(), Qt.TextFormat.PlainText)
            prompts.append(dialog.text())
            return next(answers)

        with patch.object(QMessageBox, "exec", respond), patch.object(
            QFileDialog, "getExistingDirectory", side_effect=["", str(self.root), str(self.root)]
        ):
            action.trigger()
            self.assertEqual(prompts, [])
            action.trigger()
            self.assertEqual(len(prompts), 1)
            for detail in ("同事的电脑", "PEER", str(self.root.resolve()), "已有的文件可能会发送", "删除也会同步"):
                self.assertIn(detail, prompts[0])
            service.accept_folder.assert_not_called()
            self.assertEqual(list(self.root.iterdir()), [marker])
            action.trigger()
        self.wait_ready(page)
        service.accept_folder.assert_called_once_with("PEER", "offered", self.root.resolve(), label="项目", create=False)
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_receiver_uses_one_code_and_explicitly_approves_the_device(self):
        service = Mock()
        invites = Mock()
        invite = {"id": "200001", "code": "001111", "expires_in": 300, "revoke_token": "fixture"}
        invites.issue.return_value = invite
        invites.claim.side_effect = [None, "OTHER-NATIVE"]
        service.start.return_value = self.sync_snapshot(devices=[], device_id="RECEIVER-NATIVE")
        service.status.return_value = self.sync_snapshot(
            devices=[{"id": "OTHER-NATIVE"}],
            pending=[{"device_id": "OTHER-NATIVE", "folder_id": "shared", "label": "接收示例"}],
        )
        with patch("device_pages.DeviceInvites", return_value=invites):
            page = self.show_page(SyncthingPage, "FolderPairingService", service)
        self.open_folder_receiver(page)
        self.wait_until(lambda: page.local_code.text() == "001111" and page._worker is None)
        invites.issue.assert_called_once_with("folder", "RECEIVER-NATIVE")
        self.assertIs(page.share_box.currentWidget(), page.receive_panel)
        self.assertIsInstance(page.local_id, QLabel)
        self.assertIsInstance(page.local_code, QLabel)
        self.assertFalse(page.peer_code.isVisible())
        self.assertFalse(page.choose_button.isVisible())
        page.copy_button.click()
        self.assertEqual(self.qt.clipboard().text(), "本机短 ID 200001\n验证码 001111")
        self.qt.clipboard().clear()
        page._poll_invite_claim()
        self.wait_ready(page)
        self.assertTrue(page.incoming_pair.isHidden())
        page._poll_invite_claim()
        self.wait_ready(page)
        self.assertTrue(page.incoming_pair.isVisible())
        self.assertEqual(len(invites.claim.call_args_list), 2)
        self.assertEqual(invites.claim.call_args.args, (invite,))
        service.add_device.assert_not_called()
        service.accept_folder.assert_not_called()
        self.assertFalse(page.peer_id.text())
        self.assertFalse(page.peer_code.text())

        page.allow_pair_button.click()
        self.wait_ready(page)
        invites.redeem.assert_not_called()
        invites.revoke.assert_called_once_with("folder", invite)
        service.add_device.assert_called_once_with("OTHER-NATIVE")
        service.share_new_folder.assert_not_called()
        service.accept_folder.assert_not_called()
        self.assertFalse(page.share_box.isVisible())
        self.assertTrue(page.new_device_button.isVisible())
        self.assertTrue(page.pending_box.isVisible())
        self.assertEqual(page.pending.count(), 1)

    def test_replacing_or_cancelling_invites_revokes_them_without_pairing(self):
        service = Mock()
        service.start.return_value = self.sync_snapshot(devices=[])
        invites = Mock()
        first = {"id": "200001", "code": "001111", "expires_in": 300, "revoke_token": "fixture-a"}
        second = {"id": "200002", "code": "002222", "expires_in": 300, "revoke_token": "fixture-b"}
        invites.issue.side_effect = [first, second, second]
        invites.claim.return_value = "OTHER-NATIVE"
        with patch("device_pages.DeviceInvites", return_value=invites):
            page = self.show_page(SyncthingPage, "FolderPairingService", service)
        self.open_folder_receiver(page)
        self.wait_until(lambda: page.local_code.text() == "001111" and page._worker is None)
        page.invite_button.click()
        self.wait_until(lambda: page.local_code.text() == "002222" and page._worker is None)
        invites.revoke.assert_called_once_with("folder", first)
        page._poll_invite_claim()
        self.wait_ready(page)
        page.decline_pair_button.click()
        self.wait_ready(page)
        invites.revoke.assert_called_with("folder", second)
        service.add_device.assert_not_called()
        self.assertTrue(page.share_box.isHidden())

        self.open_folder_receiver(page)
        self.wait_until(lambda: page.local_code.text() == "002222" and page._worker is None)
        page._invite_expiry.timeout.emit()
        self.assertFalse(page.local_id.text())
        self.assertFalse(page.local_code.text())
        self.assertFalse(page.copy_button.isEnabled())
        self.assertFalse(page._claim_poll.isActive())
        self.assertIn("已过期", page.status.text())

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

        service.status.return_value = self.sync_snapshot(devices=[
            {"id": "PEER-NATIVE", "name": "PEER-NATIVE", "address": "example.test:22000"},
            {"id": "OTHER-NATIVE", "name": "笔记本", "address": "example.test:22000"},
        ])
        page.refresh_status()
        self.wait_ready(page)
        with patch.object(QInputDialog, "getItem", return_value=("笔记本", True)) as target, \
                patch.object(QFileDialog, "getExistingDirectory", return_value=str(self.root)):
            page.add_folder_button.click()
        self.wait_ready(page)
        target.assert_called_once()
        self.assertEqual(target.call_args.args[3], ["设备 1", "笔记本"])
        service.share_new_folder.assert_called_with("OTHER-NATIVE", self.root, label=self.root.name)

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

    def test_ominidesk_pairs_with_short_credentials_and_hosts_session_fullscreen(self):
        from PySide6.QtCore import Qt

        backend = Mock()
        backend.get_local_id.return_value = "123456789"
        invites = Mock()
        invites.issue.return_value = {"id": "001234", "code": "000567", "expires_in": 300}
        invites.redeem.return_value = "987654321"
        with patch("device_pages.DeviceInvites", return_value=invites):
            page = self.show_page(OminiDeskPage, "RemoteDesktop", backend)
        self.wait_until(lambda: page.local_code.text() == "000567" and page._worker is None)
        backend.prepare_receiver.assert_called_once_with(allow_reconfigure=False)
        invites.issue.assert_called_once_with("remote", "123456789")
        self.assertEqual(page.local_id.text(), "001234")
        self.assertFalse(hasattr(page, "settings_panel"))
        self.assertFalse(hasattr(page, "public_key"))

        with patch.object(page.host, "start", side_effect=lambda *_: page.host.session_changed.emit(True)) as start:
            page.peer_id.setText("001234")
            page.peer_code.setText("000567")
            page.connect_button.click()
            invites.redeem.assert_not_called()
            start.assert_not_called()
            page.peer_id.setText(" 002 345 ")
            page.peer_code.setText("000111")
            page.connect_button.click()
            self.wait_until(page.session.isVisible)
            invites.redeem.assert_called_once_with("remote", "002345", "000111")
            start.assert_called_once_with(backend, "987654321")
            self.assertEqual(page.peer_code.text(), "")
            self.assertEqual(page.local_code.text(), "—")
            self.assertEqual(page.session_title.text(), "远程会话")

            page.fullscreen_button.click()
            self.assertTrue(page.isFullScreen())
            self.assertEqual(page.fullscreen_button.text(), "退出全屏")
            page.fullscreen_button.setFocus()
            QTest.keyClick(page.fullscreen_button, Qt.Key.Key_Escape)
            self.wait_until(lambda: not page.isFullScreen())
            page.fullscreen_button.click()
            page.fullscreen_button.click()
            self.assertFalse(page.isFullScreen())

            with patch.object(page.host, "is_active", return_value=True):
                page.disconnect_button.click()
                self.assertIsNotNone(page.host._close_requested_at)
            page.host.close_stalled.emit()
            self.assertTrue(page.session.isVisible() and page.handoff_button.isVisible())
            with patch.object(page.host, "handoff") as handoff, patch.object(
                QMessageBox, "question", side_effect=[QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes]
            ):
                page.handoff_button.click()
                handoff.assert_not_called()
                page.handoff_button.click()
                handoff.assert_called_once()
            page.host._close_requested_at = None
            page.host.session_changed.emit(False)
            page.host.session_result.emit("远程会话已断开。")
            self.assertTrue(page.home.isVisible())
            self.wait_until(lambda: invites.issue.call_count == 2 and page._worker is None)
            self.assertTrue(page.session_result.isVisible())
            self.assertEqual(page.session_result.text(), "远程会话已断开。")
        backend.open_client.assert_not_called()

    def test_ominidesk_confirms_changes_to_existing_receiver_settings(self):
        from remote_desktop import ReceiverConfigurationRequired, ReceiverInUse

        backend = Mock()
        existing = ReceiverConfigurationRequired("PRIVATE-LEGACY-CONFIG")
        backend.prepare_receiver.side_effect = [existing, ReceiverInUse(), existing, None]
        backend.get_local_id.return_value = "123456789"
        invites = Mock()
        invites.issue.return_value = {"id": "121212", "code": "343434", "expires_in": 300}
        with patch("device_pages.DeviceInvites", return_value=invites):
            page = self.show_page(OminiDeskPage, "RemoteDesktop", backend)
        self.wait_until(lambda: page.migrate_button.isVisible() and page._worker is None)
        self.assertNotIn("PRIVATE-LEGACY-CONFIG", page.status.text())
        invites.issue.assert_not_called()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            page.migrate_button.click()
        self.assertEqual(backend.prepare_receiver.call_count, 1)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            page.migrate_button.click()
        self.wait_until(lambda: page.retry_button.isVisible() and page._worker is None)
        self.assertIn("退出 RustDesk", page.status.text())
        invites.issue.assert_not_called()
        page.retry_button.click()
        self.wait_until(lambda: page.migrate_button.isVisible() and page._worker is None)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            page.migrate_button.click()
        self.wait_until(lambda: page.local_code.text() == "343434")
        backend.prepare_receiver.assert_called_with(allow_reconfigure=True)
        self.assertTrue(page.migrate_button.isHidden())

    def test_ominidesk_discards_hidden_invites_and_redacts_failures(self):
        backend = Mock()
        backend.get_local_id.return_value = "123456789"
        invites = Mock()
        issued, release = Event(), Event()
        self.addCleanup(release.set)

        def delayed_issue(*_args):
            issued.set()
            release.wait(2)
            return {"id": "111111", "code": "222222", "expires_in": 300}

        with patch("device_pages.RemoteDesktop", return_value=backend), \
                patch("device_pages.DeviceInvites", return_value=invites):
            page = OminiDeskPage(self.root)
        self.addCleanup(self.close_page, page)
        invites.issue.assert_not_called()
        backend.ensure_client.assert_not_called()

        def issue(*args):
            if invites.issue.call_count == 1:
                return delayed_issue(*args)
            if invites.issue.call_count == 2:
                raise RuntimeError("PRIVATE-DATA")
            return {"id": "333333", "code": "444444", "expires_in": 300, "revoke_token": "PRIVATE-REVOKE"}

        invites.issue.side_effect = issue
        page.show()
        self.wait_until(issued.is_set)
        page.peer_code.setText("654321")
        page.hide()
        release.set()
        self.wait_ready(page)
        self.assertEqual(page.local_code.text(), "—")
        self.assertEqual(page.peer_code.text(), "")
        self.assertEqual(invites.issue.call_count, 1)
        invites.revoke.assert_called_once_with("remote", {"id": "111111", "code": "222222", "expires_in": 300})
        page.show()
        self.wait_until(lambda: page.retry_button.isVisible() and page._worker is None)
        self.assertNotIn("PRIVATE-DATA", page.status.text())
        self.assertEqual(page.local_code.text(), "—")
        page.retry_button.click()
        self.wait_until(lambda: page.local_code.text() == "444444" and page._worker is None)
        self.assertNotIn("PRIVATE-REVOKE", page.status.text())
        invites.redeem.side_effect = ValueError("PRIVATE-PAIRING-SERVER")
        page.peer_id.setText("654321")
        page.peer_code.setText("123123")
        page.connect_button.click()
        self.wait_ready(page)
        self.assertEqual(page.peer_code.text(), "")
        self.assertNotIn("PRIVATE-PAIRING-SERVER", page.status.text())
        self.assertTrue(page.session.isHidden())
        page.refresh_button.click()
        self.wait_until(lambda: invites.issue.call_count == 4 and page._worker is None)
        page._invite_timer.timeout.emit()
        self.assertEqual(page.local_code.text(), "—")
