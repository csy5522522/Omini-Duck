"""In-app manager integration without any desktop account or external request."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

import antigravity_manager as manager
from ai_assistants_page import AiAssistantsPage
from assistant_data import AssistantState


class FixtureView(QWidget):
    ready = Signal()
    failed = Signal(str)
    external_requested = Signal(str)
    account_requested = Signal(object)

    def __init__(self):
        super().__init__()
        self.active = False
        self.dark = None
        self.results = []

    def send_account_result(self, payload):
        self.results.append(payload)

    def open(self, url, loader, user_data, password):
        self.args = url, loader, user_data, password
        self.active = True
        self.ready.emit()

    def shutdown(self):
        self.active = False

    def set_theme(self, dark):
        self.dark = dark


class ManagerPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.bundle = manager.ManagerBundle(self.root/"server", self.root/"loader", self.root/"dist")
        self.verify = self.enterContext(patch.object(manager, "verify_bundle", return_value=self.bundle))
        self.server = self.enterContext(patch.object(manager, "ManagerServer")).return_value
        self.server.start.return_value = manager.ServerSession("http://127.0.0.1:8045/", "fixture")
        self.server.running.return_value = True
        self.enterContext(patch.object(manager.AntigravityManagerPanel, "_create_view", FixtureView))
        self.panel = manager.AntigravityManagerPanel(self.root)
        self.panel.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.addCleanup(self.cleanup_panel)

    def cleanup_panel(self):
        self.panel.stop()
        self.wait_for(lambda: self.panel.worker is None)
        self.panel.close()
        self.panel.deleteLater()
        self.app.processEvents()

    def wait_for(self, ready):
        deadline = time.monotonic() + 4
        while not ready() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(ready())

    def test_restore_tabs_while_hidden_starts_no_service(self):
        for section, index in (("launch", 1), ("tokens", 2), ("manager", 0)):
            state = AssistantState(self.root)
            state.save({**state.data, "ui": {"section": "antigravity", "antigravity_section": section}})
            page = AiAssistantsPage(self.root)
            try:
                page.antigravity_manager.enable()
                self.assertIs(page.tabs.currentWidget(), page.antigravity_tabs)
                self.assertEqual(page.antigravity_tabs.currentIndex(), index)
                self.assertIs(page.antigravity_tabs.widget(0), page.antigravity_manager)
                page.save_session()
                self.assertEqual(AssistantState(self.root).data["ui"]["antigravity_section"], section)
            finally:
                page.stop()
                page.deleteLater()
                self.app.processEvents()
        self.verify.assert_not_called()
        self.server.start.assert_not_called()

    def test_first_show_embeds_directly_and_switching_tabs_reuses_view(self):
        self.panel.enable()
        self.server.start.assert_not_called()
        self.panel.show()
        self.wait_for(lambda: self.panel.embedded)
        view = self.panel.view
        self.assertTrue(view.active and view.isVisible())
        self.assertTrue(self.panel.isAncestorOf(view))
        self.assertFalse(view.isWindow())
        self.assertEqual(view.args, ("http://127.0.0.1:8045/", self.bundle.loader,
                                     self.root / "manager-webview", "fixture"))
        self.assertFalse(any("下载" in b.text() or "窗口" in b.text()
                             for b in self.panel.findChildren(QPushButton)))
        self.panel.hide()
        self.panel.sync_theme(True)
        self.panel.show()
        self.app.processEvents()
        self.assertIs(self.panel.view, view)
        self.assertTrue(view.dark)
        self.server.start.assert_called_once()
        self.panel.stop()
        self.wait_for(lambda: self.panel.worker is None)
        self.assertFalse(view.active)
        self.server.stop.assert_called_once()

    def test_service_pause_does_not_restart_by_switching_tabs(self):
        self.panel.open_manager()
        self.wait_for(lambda: self.panel.embedded)
        self.panel.stop_button.click()
        self.wait_for(lambda: self.panel.worker is None)
        self.panel.show()
        self.app.processEvents()
        self.server.start.assert_called_once()
        self.assertEqual(self.panel.retry.text(), "启动服务")
        self.panel.retry.click()
        self.wait_for(lambda: self.panel.embedded)
        self.assertEqual(self.server.start.call_count, 2)

    def test_client_status_and_confirmed_switch_roundtrip(self):
        active = {"classic_account_id": "fixture"}
        with patch.object(manager, "ClientAccounts") as backend:
            accounts = backend.return_value
            accounts.status.return_value = active

            def switch(key, target, confirm):
                if not confirm("Antigravity 经典版", "fixture@example.invalid", True):
                    raise RuntimeError("已取消切换。")
                return active

            accounts.switch.side_effect = switch
            self.panel.open_manager()
            self.wait_for(lambda: self.panel.embedded)
            view = self.panel.view
            view.account_requested.emit({"kind": "status", "requestId": "one"})
            self.wait_for(lambda: len(view.results) == 1)
            self.assertEqual(view.results[0]["activeClients"], active)
            request = {"kind": "switch", "requestId": "two", "accountId": "fixture", "targetIde": "classic"}
            view.account_requested.emit(request)
            self.wait_for(lambda: self.panel._confirmation is not None)
            dialog = self.panel._confirmation
            self.assertIn("保存", dialog.informativeText())
            self.assertEqual(dialog.defaultButton().text(), "取消")
            view.account_requested.emit(dict(request, requestId="three"))
            self.assertFalse(view.results[-1]["ok"])
            dialog.reject()
            self.wait_for(lambda: len(view.results) == 3)
            self.assertIn("取消", view.results[-1]["error"])
            view.account_requested.emit(dict(request, requestId="four"))
            self.wait_for(lambda: self.panel._confirmation is not None)
            dialog = self.panel._confirmation
            next(b for b in dialog.buttons() if b.text() == "切换并重启").click()
            self.wait_for(lambda: len(view.results) == 4)
            self.assertEqual(view.results[-1], {"kind": "omini-account-result", "requestId": "four",
                                                "ok": True, "activeClients": active})
            self.assertEqual(accounts.switch.call_count, 2)
            self.assertEqual(self.panel.state.text(), "本地运行中")

    def test_pause_cancels_pending_confirmation(self):
        with patch.object(manager, "ClientAccounts") as backend:
            answers = []

            def switch(key, target, confirm):
                answers.append(confirm("Antigravity IDE", "test@example.invalid", False))
                return {}

            backend.return_value.switch.side_effect = switch
            self.panel.open_manager()
            self.wait_for(lambda: self.panel.embedded)
            self.panel.view.account_requested.emit({"kind": "switch", "requestId": "one",
                                                    "accountId": "fixture", "targetIde": "ide"})
            self.wait_for(lambda: self.panel._confirmation is not None)
            self.panel.pause()
            self.wait_for(lambda: self.panel.worker is None)
            self.assertEqual(answers, [False])
            self.assertIsNone(self.panel._confirmation)

    def test_verification_failure_is_inline_and_retryable(self):
        self.verify.side_effect = RuntimeError("组件校验失败")
        self.panel.open_manager()
        self.wait_for(lambda: self.panel.worker is None)
        self.server.start.assert_not_called()
        self.assertIn("校验失败", self.panel.status.text())
        self.verify.side_effect = None
        self.panel.retry.click()
        self.wait_for(lambda: self.panel.embedded)

    def test_webview_failure_stops_owned_service(self):
        self.panel.open_manager()
        self.wait_for(lambda: self.panel.embedded)
        self.panel.view.failed.emit("加载失败")
        self.wait_for(lambda: self.panel.worker is None)
        self.assertEqual(self.panel.status.text(), "加载失败")
        self.assertIsNone(self.panel.view)
        self.server.stop.assert_called_once()

    def test_lost_service_disposes_of_the_browser(self):
        self.panel.open_manager()
        self.wait_for(lambda: self.panel.embedded)
        self.server.running.return_value = False
        self.wait_for(lambda: self.panel.worker is None)
        self.assertIn("停止", self.panel.status.text())
        self.assertIsNone(self.panel.view)

    def test_shutdown_during_initialization_drops_late_result(self):
        def prepare(cancelled):
            while not cancelled():
                time.sleep(.01)
            return manager.ServerSession("http://127.0.0.1:8045/", "fixture")

        self.server.start.side_effect = prepare
        self.panel.open_manager()
        self.wait_for(lambda: self.server.start.called)
        self.panel.stop()
        self.wait_for(lambda: self.panel.worker is None)
        self.server.stop.assert_called_once()
        self.assertIsNone(self.panel.view)
