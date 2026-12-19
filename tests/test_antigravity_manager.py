"""End-to-end Qt panel state transitions, without downloading or touching accounts."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

import antigravity_manager as manager
from ai_assistants_page import AiAssistantsPage
from assistant_data import AssistantState


class ManagerPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.exe = manager.runtime_path(self.root)
        self.prepare = self.enterContext(patch.object(manager, "ensure_runtime", return_value=self.exe))
        self.launch = self.enterContext(patch.object(manager.subprocess, "Popen"))
        self.process = self.launch.return_value
        self.process.pid = 5432
        self.process.poll.return_value = None
        self.existing = self.enterContext(patch.object(manager, "find_runtime_window", return_value=None))
        self.find = self.enterContext(patch.object(manager, "find_main_window", return_value=0))
        self.close_window = self.enterContext(patch.object(manager, "request_close"))
        self.panel = manager.AntigravityManagerPanel(self.root)
        self.attach = self.enterContext(patch.object(self.panel.host, "attach"))
        self.owned = self.enterContext(patch.object(self.panel.host, "is_attached", return_value=True))
        self.addCleanup(self.cleanup_panel)

    def cleanup_panel(self):
        self.panel.stop()
        self.wait_prepared()
        self.panel.deleteLater()
        self.app.processEvents()

    def wait_prepared(self):
        deadline = time.monotonic() + 3
        while self.panel.worker is not None and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertIsNone(self.panel.worker)

    def test_tabs_restore_without_starting_or_downloading(self):
        for section, index in (("launch", 1), ("tokens", 2), ("manager", 0)):
            state = AssistantState(self.root)
            state.save({**state.data, "ui": {"section": "antigravity", "antigravity_section": section}})
            page = AiAssistantsPage(self.root)
            try:
                self.assertIs(page.tabs.currentWidget(), page.antigravity_tabs)
                self.assertEqual(page.antigravity_tabs.currentIndex(), index)
                self.assertIs(page.antigravity_tabs.widget(0), page.antigravity_manager)
                page.save_session()
                self.assertEqual(AssistantState(self.root).data["ui"]["antigravity_section"], section)
            finally:
                page.stop()
                page.deleteLater()
                self.app.processEvents()
        self.prepare.assert_not_called()
        self.launch.assert_not_called()

    def test_shortcuts_only_switch_tabs_without_launching(self):
        page = AiAssistantsPage(self.root)
        try:
            page.tabs.setCurrentWidget(page.antigravity_tabs)
            page.antigravity_manager.launch_button.click()
            self.assertEqual(page.antigravity_tabs.currentIndex(), 1)
            page.antigravity_tabs.setCurrentIndex(0)
            page.antigravity_manager.stats_button.click()
            self.assertIs(page.antigravity_tabs.currentWidget(), page.antigravity_token_stats)
            self.prepare.assert_not_called()
            self.launch.assert_not_called()
        finally:
            page.stop()
            page.deleteLater()
            self.app.processEvents()

    def test_download_progress_and_cancel_reset(self):
        hold = Event()
        self.prepare.side_effect = lambda *_: hold.wait(2)
        self.panel.open_button.click()
        try:
            self.assertFalse(self.panel.progress_bar.isHidden())
            self.assertEqual(self.panel.progress_bar.maximum(), 0)
            self.panel._progress("正在下载 Antigravity Tools · 67%")
            self.assertEqual(self.panel.progress_bar.value(), 67)
            self.panel.cancel_button.click()
            self.panel._progress("正在下载 Antigravity Tools · 95%")
            self.assertEqual(self.panel.progress_bar.value(), 67)
        finally:
            hold.set()
            self.wait_prepared()
        self.assertTrue(self.panel.progress_bar.isHidden())
        self.launch.assert_not_called()

    def test_click_waits_for_first_show_and_detach_does_not_close(self):
        self.panel.open_button.click()
        self.panel.open_manager()
        self.wait_prepared()
        self.prepare.assert_called_once()
        self.launch.assert_called_once()
        self.assertEqual(self.launch.call_args.args[0], [str(self.exe)])
        self.panel._check_window()
        self.find.assert_called_with(self.process.pid, visible_only=True)
        self.assertFalse(self.panel.embedded)
        self.find.return_value = 123
        self.panel._check_window()
        self.attach.assert_called_once_with(123, self.process.pid)
        self.assertIs(self.panel.stack.currentWidget(), self.panel.host)
        self.panel.detach_button.click()
        self.assertFalse(self.panel.embedded)
        self.assertTrue(self.panel.open_button.isEnabled())
        self.panel.stop()
        self.close_window.assert_not_called()

    def test_verified_tray_window_is_reused_and_returns_to_tray(self):
        self.existing.return_value = (125, 45)
        self.panel.open_button.click()
        self.wait_prepared()
        self.existing.assert_called_once_with(self.exe)
        self.launch.assert_not_called()
        self.attach.assert_called_once_with(125, 45)
        self.panel.stop()
        self.panel.stop()
        self.close_window.assert_called_once_with(125, 45)

    def test_lost_window_and_failed_attachment_allow_retry(self):
        self.existing.return_value = (126, 46)
        self.attach.side_effect = OSError("fixture")
        self.panel.open_button.click()
        self.wait_prepared()
        self.assertIn("嵌入失败", self.panel.status.text())
        self.assertTrue(self.panel.open_button.isEnabled())
        self.attach.side_effect = None
        self.panel.open_button.click()
        self.wait_prepared()
        self.owned.return_value = False
        self.panel._check_window()
        self.assertFalse(self.panel.embedded)
        self.assertTrue(self.panel.open_button.isEnabled())
        self.close_window.assert_not_called()

    def test_failed_download_timeout_and_external_instance(self):
        self.prepare.side_effect = RuntimeError("校验失败")
        self.panel.open_button.click()
        self.wait_prepared()
        self.launch.assert_not_called()
        self.assertEqual(self.panel.status.text(), "校验失败")
        self.prepare.side_effect = None
        self.panel.open_button.click()
        self.wait_prepared()
        self.panel._deadline = 0
        self.panel._check_window()
        self.assertIn("超时", self.panel.status.text())
        self.process.poll.return_value = self.process.returncode = 0
        self.panel.open_button.click()
        self.wait_prepared()
        self.panel._check_window()
        self.assertIn("其他版本", self.panel.status.text())
        self.attach.assert_not_called()
        self.assertTrue(self.panel.open_button.isEnabled())

    def test_cancel_and_shutdown_discard_late_success(self):
        for stop in (False, True):
            ready = Event()

            def delayed_result(*args, ready=ready):
                ready.wait(2)
                return self.exe

            self.prepare.side_effect = delayed_result
            self.panel.open_button.click()
            if stop:
                self.panel.stop()
            else:
                self.panel.cancel_button.click()
            ready.set()
            self.wait_prepared()
            self.launch.assert_not_called()
            self.existing.assert_not_called()
            if not stop:
                self.assertIn("取消", self.panel.status.text())
                self.assertTrue(self.panel.open_button.isEnabled())
