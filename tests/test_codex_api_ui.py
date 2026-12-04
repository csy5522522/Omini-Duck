"""Qt coverage for Codex login choices and API model discovery."""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from ai_assistants_page import AiAssistantsPage


class CodexApiUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.page = AiAssistantsPage(Path(workspace.name))
        self.api_id = self.page.create_named_codex_profile("api", "测试网关")
        self.page.codex_api_url.setText("https://fixture.example/v1")
        self.page.codex_api_key.setText("fixture-credential")
        self.result = {
            "ok": True, "reachable": True, "status": 200, "elapsed_ms": 10,
            "message": "检测到 2 个模型。", "models": ["fixture-first", "fixture-second"],
        }

    def tearDown(self):
        self.page.stop()
        if self.page.worker is not None:
            self.page.worker.wait(4000)
        self.page.deleteLater()
        self.qt.processEvents()

    def wait_for_worker(self):
        deadline = time.monotonic() + 4
        while self.page.worker is not None and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertIsNone(self.page.worker)

    def test_combined_chips_and_program_launch_selector_stay_in_sync(self):
        page = self.page
        official_id = page.create_named_codex_profile("official", "测试官方账号")
        self.assertEqual(page.codex_launch_preset.currentData(), official_id)
        self.assertFalse(page.codex_official_editor.isHidden())
        self.assertTrue(page.codex_api_editor.isHidden())

        page.codex_profile_flow.itemAt(1).widget().click()
        self.assertEqual(page.codex_environment.currentData(), "api")
        self.assertEqual(page.codex_launch_preset.currentData(), self.api_id)
        self.assertTrue(page.codex_official_editor.isHidden())
        self.assertFalse(page.codex_api_editor.isHidden())

        page.codex_environment.setCurrentIndex(page.codex_environment.findData("pool"))
        self.assertIsNone(page.codex_launch_preset.currentData())
        self.assertFalse(page.codex_launch_preset.isEnabled())

        page.codex_environment.setCurrentIndex(page.codex_environment.findData("official"))
        self.assertEqual(page.codex_environment.currentData(), "official")
        self.assertEqual(page.codex_launch_preset.currentData(), official_id)
        self.assertFalse(page.codex_official_editor.isHidden())
        self.assertTrue(page.codex_api_editor.isHidden())

    def test_discovery_uses_codex_proxy_and_explicit_fill_preserves_manual_entry(self):
        page = self.page
        page.codex_api_model.setText("manual-model")
        page.profiles["codex"].proxy.setText("http://127.0.0.1:7899")

        with patch("ai_assistants_page.discover_codex_models", return_value=self.result) as discover:
            page.codex_api_detect_button.click()
            self.wait_for_worker()

        settings, profile = discover.call_args.args
        self.assertEqual(settings["base_url"], "https://fixture.example/v1")
        self.assertEqual(profile["proxy"], "http://127.0.0.1:7899")
        self.assertEqual([page.codex_api_models.itemData(index) for index in range(page.codex_api_models.count())],
                         self.result["models"])
        self.assertEqual(page.codex_api_model.text(), "manual-model")
        page.codex_api_models.setCurrentIndex(1)
        page.codex_api_fill_button.click()
        self.assertEqual(page.codex_api_model.text(), "fixture-second")

    def test_hi_button_uses_current_model_and_discards_a_stale_result(self):
        page = self.page
        page.codex_api_model.setText("draft-model")
        page.profiles["codex"].proxy.setText("http://127.0.0.1:7899")
        started = threading.Event()
        release = threading.Event()

        def probe(*_):
            started.set()
            if not release.wait(3):
                raise TimeoutError("Fixture was not released")
            return {"ok": True, "message": "已发送 Hi，模型调用成功。"}

        with (patch("ai_assistants_page.probe_codex_api", side_effect=probe) as send,
              patch("ai_assistants_page.discover_codex_models") as discover):
            page.codex_api_test_button.click()
            try:
                self.assertTrue(started.wait(2))
                self.assertIn("正在发送 Hi", page.codex_api_status.text())
                page.codex_api_model.setText("changed-model")
            finally:
                release.set()
            self.wait_for_worker()

        settings, profile = send.call_args.args
        self.assertEqual(settings["model"], "draft-model")
        self.assertEqual(profile["proxy"], "http://127.0.0.1:7899")
        self.assertIn("模型已更改", page.codex_api_status.text())
        discover.assert_not_called()

    def test_results_are_discarded_when_url_key_or_proxy_changes(self):
        page = self.page
        changes = (
            (page.codex_api_url, "https://changed.example/v1"),
            (page.codex_api_key, "changed-fixture-credential"),
            (page.profiles["codex"].proxy, "http://127.0.0.1:7899"),
        )
        for field, value in changes:
            with self.subTest(field=field.placeholderText()):
                started = threading.Event()
                release = threading.Event()

                def discover(*_):
                    started.set()
                    if not release.wait(3):
                        raise TimeoutError("Fixture was not released")
                    return self.result

                with patch("ai_assistants_page.discover_codex_models", side_effect=discover):
                    page.codex_api_detect_button.click()
                    try:
                        self.assertTrue(started.wait(2))
                        field.setText(value)
                    finally:
                        release.set()
                    self.wait_for_worker()

                self.assertEqual(page.codex_api_models.count(), 0)
                self.assertFalse(page.codex_api_fill_button.isEnabled())
                self.assertIn("设置已更改", page.codex_api_status.text())
