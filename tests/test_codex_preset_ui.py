"""Codex preset switching and launch behavior with isolated Qt fixtures."""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPushButton

from ai_assistants_page import AiAssistantsPage, CodexPresetDialog
from codex_environments import CodexEnvironmentStore, DEFAULT_OFFICIAL_ID


class CodexPresetUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.page = AiAssistantsPage(self.root)

    def tearDown(self):
        self.page.stop()
        if self.page.worker is not None:
            self.page.worker.wait(4000)
        self.page.close()
        self.page.deleteLater()
        self.qt.processEvents()

    def wait_for_worker(self):
        deadline = time.monotonic() + 4
        while self.page.worker is not None and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertIsNone(self.page.worker)

    def save_api(self, name, model):
        self.page.codex_api_name.setText(name)
        self.page.codex_api_url.setText("https://fixture.example/v1")
        self.page.codex_api_key.setText("fixture-credential")
        self.page.codex_api_model.setText(model)
        self.page.codex_api_login_button.click()

    def test_fresh_page_has_one_add_dialog_and_no_generated_configurations(self):
        page = self.page
        self.assertEqual(page.codex_store.data["api_profiles"], {})
        self.assertEqual(page.codex_store.data["official_profiles"], {})
        self.assertEqual(page.codex_profile_flow.count(), 0)
        self.assertFalse(page.codex_empty_label.isHidden())
        self.assertTrue(page.codex_api_editor.isHidden())
        self.assertTrue(page.codex_official_editor.isHidden())
        buttons = [button.text() for button in page.codex_api_scroll.findChildren(QPushButton)]
        self.assertEqual(buttons.count("添加配置"), 1)

        def submit(dialog):
            self.assertEqual([dialog.kind.itemData(i) for i in range(dialog.kind.count())], ["api", "official"])
            dialog.kind.setCurrentIndex(dialog.kind.findData("official"))
            self.assertFalse(dialog.reuse_login.isHidden())
            dialog.name.setText("家用账号")
            dialog.reuse_login.setChecked(True)
            return QDialog.DialogCode.Accepted

        with patch.object(CodexPresetDialog, "exec", new=submit):
            page.codex_add_button.click()
        self.assertEqual(page.codex_profile_flow.count(), 1)
        self.assertEqual(page.codex_store.data["selected_official"], DEFAULT_OFFICIAL_ID)
        self.assertEqual(page.codex_official_name.text(), "家用账号")
        self.assertFalse(page.codex_official_editor.isHidden())
        self.assertTrue(page.codex_api_editor.isHidden())
        self.assertTrue(page.codex_empty_label.isHidden())

    def test_named_api_draft_switches_and_tray_uses_the_saved_requested_preset(self):
        page = self.page
        exe = self.root / "Codex.exe"
        exe.touch()
        page.profiles["codex"].program.setText(str(exe))
        page.save_profile("codex")
        primary = page.create_named_codex_profile("api", "工作站")
        self.save_api("工作站", "saved-model")
        page.profiles["codex"].favorite_button.click()
        route, label = page.tray_launch_options()[0]
        self.assertEqual(route, f"codex/api/{primary}")
        self.assertIn("工作站", label)
        self.assertNotIn("fixture-credential", label)

        page.codex_api_model.setText("unsaved-model")
        spare = page.create_named_codex_profile("api", "备用")
        self.assertNotEqual(spare, primary)
        self.assertEqual(page.codex_api_model.text(), "")
        self.save_api("备用", "spare-model")

        selector = page.codex_launch_preset
        selector.setCurrentIndex(selector.findData(primary))
        self.assertEqual(page.codex_api_model.text(), "unsaved-model")
        selector.setCurrentIndex(selector.findData(spare))
        self.assertEqual(page.codex_api_model.text(), "spare-model")

        page.profiles["codex"].program.setText(str(self.root / "unsaved.exe"))
        with patch("ai_assistants_page.launch_codex", return_value=321) as launch:
            self.assertTrue(page.launch_from_tray(route))
        self.assertEqual(launch.call_args.args[0]["program"], str(exe))
        self.assertEqual(launch.call_args.kwargs["profile_id"], primary)
        self.assertEqual(launch.call_args.kwargs["api"]["model"], "saved-model")
        self.assertEqual(CodexEnvironmentStore(self.root).data["last_launch"], route)

    def test_named_official_profile_button_selects_without_launching(self):
        page = self.page
        page.profiles["codex"].program.setText(str(self.root / "fixture.exe"))
        with patch("ai_assistants_page.launch_codex", return_value=321) as launch:
            page.create_named_codex_profile("official", "现有账号", native=True)
            named = page.create_named_codex_profile("official", "个人账号")
            self.assertNotEqual(named, DEFAULT_OFFICIAL_ID)
            page.codex_profile_flow.itemAt(0).widget().click()
            self.assertEqual(page.codex_launch_preset.currentData(), DEFAULT_OFFICIAL_ID)
            page.codex_profile_flow.itemAt(1).widget().click()
            self.assertEqual(page.codex_launch_preset.currentData(), named)
            launch.assert_not_called()

            page.codex_official_login_button.click()
            self.assertEqual(launch.call_args.kwargs["profile_id"], named)
        route = page.tray_last_launch_option()[0]
        self.assertEqual(route, f"codex/official/{named}")
        with patch("ai_assistants_page.QMessageBox.question", return_value=QMessageBox.StandardButton.Yes):
            page.codex_official_remove_button.click()
        self.assertIsNone(page.tray_last_launch_option())
        self.assertEqual(page.codex_store.data["selected_official"], DEFAULT_OFFICIAL_ID)

    def test_auto_detection_commits_only_path_and_never_overwrites_an_edit(self):
        page = self.page
        page.resume_pool()
        detected = self.root / "Codex.exe"
        detected.touch()
        with (patch.object(page.save_timer, "start"),
              patch("ai_assistants_page.detect_program", return_value=str(detected))):
            page.profiles["codex"].proxy.setText("http://127.0.0.1:7891")
            page.maybe_detect_desktop_program("codex")
            self.wait_for_worker()
        self.assertEqual(page.profiles["codex"].program.text(), str(detected))
        self.assertEqual(page.store.data["profiles"]["codex"]["program"], str(detected))
        self.assertNotEqual(page.store.data["profiles"]["codex"]["proxy"], "http://127.0.0.1:7891")

        started = threading.Event()
        release = threading.Event()

        def detect(*_, **_kwargs):
            started.set()
            if not release.wait(3):
                raise TimeoutError("Fixture was not released")
            return str(self.root / "AutoClaude.exe")

        with patch("ai_assistants_page.detect_program", side_effect=detect):
            page.maybe_detect_desktop_program("claude_desktop")
            try:
                self.assertTrue(started.wait(2))
                page.profiles["claude_desktop"].program.setText(str(self.root / "UserClaude.exe"))
            finally:
                release.set()
            self.wait_for_worker()
        self.assertEqual(page.profiles["claude_desktop"].program.text(), str(self.root / "UserClaude.exe"))

    def test_auto_detection_fills_antigravity_without_touching_other_launchers(self):
        page = self.page
        page.resume_pool()
        detected = self.root / "Antigravity.exe"
        detected.touch()
        with patch("ai_assistants_page.detect_program", return_value=str(detected)) as detect:
            page.maybe_detect_desktop_program("antigravity")
            self.wait_for_worker()
        detect.assert_called_once_with("antigravity", desktop=True)
        self.assertEqual(page.profiles["antigravity"].program.text(), str(detected))
        self.assertEqual(page.store.data["profiles"]["antigravity"]["program"], str(detected))
        self.assertEqual(page.store.data["profiles"]["claude_desktop"]["program"], "")

    def test_long_profile_name_wraps_without_widening_the_api_page(self):
        page = self.page
        name = "模" * 64
        page.codex_store.add_official_profile(name)
        page.refresh_named_codex_profiles()
        page._auto_detection_attempted.add("codex")
        page.tabs.tabBar().hide()
        page.codex_tabs.setCurrentWidget(page.codex_api_scroll)
        page.resize(480, 640)
        page.show()
        QTest.qWait(40)
        button = page.codex_profile_flow.itemAt(0).widget()
        self.assertEqual(button.accessibleName(), f"官方登录 · {name}")
        self.assertLess(len(button.text()), len(name))
        self.assertEqual(page.codex_api_scroll.horizontalScrollBar().maximum(), 0)
