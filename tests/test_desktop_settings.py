"""Single-window desktop checks and standalone regression tests for old user data."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QMenuBar, QPushButton

import app
from account_client import DesktopSession, account_key
from prompt_library import PromptLibraryStore


class DesktopShellTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="omini-desktop-shell-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings_file = self.root / "settings.json"
        for key, value in {"APP_DIR": self.root, "SETTINGS_FILE": self.settings_file}.items():
            item = patch.object(app, key, value)
            item.start()
            self.addCleanup(item.stop)

    def create_window(self):
        window = app.MainWindow()
        self.addCleanup(self.close_window, window)
        return window

    def close_window(self, window):
        window.quitting = True
        window.close()
        QTest.qWait(100)
        window.deleteLater()
        self.qt.processEvents()

    def test_window_geometry_restores_from_device_local_file(self):
        window = self.create_window()
        screen = window.screen().availableGeometry()
        if screen.width() < 1210 or screen.height() < 850:
            self.skipTest("Window geometry scenario requires a screen large enough for the saved window.")
        window.resize(1150, 780)
        window.move(60, 70)
        window.save_window_layout()
        saved = app.load_json(self.root / "window-layout.json", {})
        self.assertTrue(saved.get("geometry"))
        window.resize(1000, 700)
        window.restore_window_layout()
        self.assertEqual((window.width(), window.height()), (1150, 780))
        self.assertNotIn("geometry", app.load_json(self.settings_file, {}))

    def test_delta_requests_restart_immediately(self):
        window = self.create_window()
        update = app.Delta(self.root / "update.zip", "0" * 64, "2.1.5", "2.1.4")
        with patch.object(window, "close") as close:
            window.install_update(update)
            close.assert_called_once()
            self.assertTrue(window.quitting)
            self.assertIs(window.pending_update, update)
        window.pending_update = None

    def test_deferred_layout_save_uses_the_windows_own_data_directory(self):
        window = self.create_window()
        other_root = self.root / "other-instance"
        with patch.object(app, "APP_DIR", other_root):
            window.window_layout_timer.timeout.emit()
        self.assertTrue((self.root / "window-layout.json").is_file())
        self.assertFalse((other_root / "window-layout.json").exists())

    def test_launch_opens_welcome_and_keeps_version_button(self):
        queue = self.root / "tasks.json"
        queue.write_bytes(b'[{"id":"previous-task","status":"queued"}]')
        app.save_json(self.settings_file, {"last_feature": "notes", "features": {"ai_assistants": False}})
        window = self.create_window()
        window.show()
        self.qt.processEvents()
        self.assertEqual(window.nav.currentRow(), 0)
        self.assertIs(window.content_stack.currentWidget(), window.welcome_page)
        self.assertTrue(window.welcome_page.isVisible())
        self.assertFalse(window.ai_assistants_page.isVisible())
        self.assertTrue(window.version_button.isVisible())
        self.assertIn(app.APP_VERSION, window.version_button.text())
        self.assertTrue(window.sidebar.isAncestorOf(window.version_button))
        self.assertIsNotNone(window.update_controller)
        self.assertFalse(window.findChildren(QMenuBar))
        for retired in ("manager", "notes_page", "stack", "account_button", "cloud_sync", "remote_page", "folder_page"):
            self.assertFalse(hasattr(window, retired), retired)
        self.assertEqual(queue.read_bytes(), b'[{"id":"previous-task","status":"queued"}]')
        self.assertEqual(app.load_json(self.settings_file, {})["last_feature"], "notes")

    def test_compact_welcome_shows_full_accessible_artwork(self):
        window = self.create_window()
        window.resize(window.minimumSize())
        window.show()
        self.qt.processEvents()

        welcome = window.welcome_page
        self.assertFalse(welcome.artwork.isNull())
        image_rect = welcome.artwork_rect()
        self.assertTrue(image_rect.isValid())
        self.assertTrue(QRectF(welcome.artwork_area.geometry()).contains(image_rect))
        self.assertAlmostEqual(
            image_rect.width() / image_rect.height(),
            welcome.artwork.width() / welcome.artwork.height(),
            places=3,
        )
        self.assertFalse(any(button.isVisible() for button in welcome.findChildren(QPushButton)))
        self.assertEqual(welcome.artwork_area.accessibleName(), "Omini Duck")
        self.assertIn("橡皮鸭", welcome.artwork_area.accessibleDescription())
        for label in welcome.findChildren(QLabel):
            if label.isVisible():
                self.assertNotIn("Omini Duck", label.text())
                self.assertNotIn("橡皮鸭调试", label.text())

    def test_sidebar_routes_existing_ai_pages_and_keeps_codex_sections(self):
        window = self.create_window()
        window.show()
        self.qt.processEvents()
        page = window.ai_assistants_page
        self.assertTrue(window.nav.isVisible())
        self.assertFalse(page.tabs.tabBar().isVisible())
        self.assertEqual(
            [window.nav.item(index).text() for index in range(window.nav.count())],
            ["首页", "Codex 桌面版", "Gemini 反重力", "Claude 桌面端", "DeepSeek Harness", "运行日志",
             "提示词工程", "设置", "短视频下载", "端口映射"],
        )
        for row in range(1, page.tabs.count() + 1):
            item_rect = window.nav.visualItemRect(window.nav.item(row))
            QTest.mouseClick(window.nav.viewport(), Qt.MouseButton.LeftButton, pos=item_rect.center())
            self.assertIs(window.content_stack.currentWidget(), page)
            self.assertEqual(page.tabs.currentIndex(), row - 1)
            self.assertTrue(page.tabs.widget(row - 1).isVisible())
        page.tabs.setCurrentIndex(0)
        self.assertEqual(window.nav.currentRow(), 1)
        welcome = window.nav.visualItemRect(window.nav.item(0))
        QTest.mouseClick(window.nav.viewport(), Qt.MouseButton.LeftButton, pos=welcome.center())
        self.assertIs(window.content_stack.currentWidget(), window.welcome_page)
        self.assertEqual(
            [page.codex_tabs.tabText(index) for index in range(page.codex_tabs.count())],
            ["程序启动", "API 配置", "Token 统计", "账号池"],
        )
        prompts = window.nav.visualItemRect(window.nav_items["prompt_library"])
        QTest.mouseClick(window.nav.viewport(), Qt.MouseButton.LeftButton, pos=prompts.center())
        library = window.prompt_library_page
        self.assertIs(window.content_stack.currentWidget(), library)
        self.assertTrue(library.library_view.isVisible())
        library.add_button.click()
        self.assertTrue(library.editor_view.isVisible())
        library.body.setPlainText("提示词正文")
        settings = window.nav.visualItemRect(window.nav_items["settings"])
        QTest.mouseClick(window.nav.viewport(), Qt.MouseButton.LeftButton, pos=settings.center())
        self.assertIs(window.content_stack.currentWidget(), window.settings_page)
        prompts = list(PromptLibraryStore(self.root).prompts.values())
        self.assertEqual([prompt["body"] for prompt in prompts], ["提示词正文"])

    def test_navigation_headings_shortcuts_and_appearance_settings(self):
        window = self.create_window()
        window.resize(window.minimumSize())
        window.show()
        window.activateWindow()
        QTest.qWait(100)
        self.assertGreaterEqual(window.brand_title.width(), window.brand_title.sizeHint().width())
        for key in ("codex", "history"):
            rect = window.nav.visualItemRect(window.nav_items[key])
            QTest.mouseClick(window.nav.viewport(), Qt.MouseButton.LeftButton, pos=rect.topLeft() + QPoint(20, 15))
            self.assertEqual(window.nav.currentRow(), 0)

        QTest.keyClick(window, Qt.Key.Key_8, Qt.KeyboardModifier.AltModifier)
        page = window.settings_page
        self.assertIs(window.content_stack.currentWidget(), page)
        page.theme_buttons.button(1).click()
        page.sidebar_buttons.button(1).click()
        self.assertTrue(window.dark_theme and window.sidebar_collapsed)
        saved = app.load_json(window.layout_file, {})
        self.assertEqual(saved["theme"], "深色")
        window.theme_button.click()
        window.sidebar_toggle.click()
        self.assertEqual(page.theme_buttons.checkedId(), 0)
        self.assertEqual(page.sidebar_buttons.checkedId(), 0)
        QTest.keyClick(window, Qt.Key.Key_3, Qt.KeyboardModifier.AltModifier)
        self.assertIs(window.nav.currentItem(), window.nav_items["antigravity"])

    def test_sidebar_collapse_retains_tooltips_and_restores_after_reopen(self):
        window = self.create_window()
        window.show()
        self.qt.processEvents()
        expanded_width = window.sidebar.width()
        self.assertFalse(window.sidebar_toggle.icon().isNull())
        self.assertEqual(window.sidebar_toggle.text(), "")
        self.assertTrue(window.sidebar_toggle.accessibleName())
        QTest.mouseClick(window.sidebar_toggle, Qt.MouseButton.LeftButton)
        self.qt.processEvents()
        self.assertLess(window.sidebar.width(), expanded_width)
        self.assertEqual(window.nav.item(0).toolTip(), "首页")
        for index in range(1, window.ai_assistants_page.tabs.count() + 1):
            self.assertEqual(window.nav.item(index).toolTip(), window.ai_assistants_page.tabs.tabText(index - 1))
        self.assertEqual(window.nav_items["settings"].toolTip(), "设置")
        QTest.mouseClick(
            window.nav.viewport(), Qt.MouseButton.LeftButton, pos=window.nav.visualItemRect(window.nav.item(2)).center(),
        )
        self.assertIs(window.content_stack.currentWidget(), window.ai_assistants_page)
        self.assertEqual(window.ai_assistants_page.tabs.currentIndex(), 1)
        window.save_window_layout()
        restored = self.create_window()
        self.assertEqual(restored.sidebar.width(), window.sidebar.width())
        restored.set_sidebar_collapsed(False)
        self.assertEqual(restored.sidebar.width(), expanded_width)

    def test_restore_from_tray_preserves_maximized_state(self):
        window = self.create_window()
        window.showMaximized()
        self.qt.processEvents()
        window.hide()
        window.restore_window()
        self.assertTrue(window.isVisible())
        self.assertTrue(window.isMaximized())
        window.setWindowState(window.windowState() | Qt.WindowState.WindowMinimized)
        window.restore_window()
        self.assertFalse(window.isMinimized())
        self.assertTrue(window.isMaximized())

    def test_tray_dispatches_saved_presets_and_opens_run_logs(self):
        window = self.create_window()
        page = window.ai_assistants_page
        self.assertFalse(window.tray_recent_action.isEnabled())
        self.assertFalse(window.tray_favorites_menu.actions()[0].isEnabled())
        favorite = ("codex/api/fixture-route", "Codex · 工作 & 测试")
        recent = ("assistant/claude_desktop", "Claude 桌面端")
        with patch.object(page, "tray_launch_options", return_value=(favorite,)), \
                patch.object(page, "tray_last_launch_option", return_value=recent), \
                patch.object(page, "launch_from_tray", side_effect=[True, True, False]) as launch, \
                patch.object(window, "restore_window") as restore:
            window.tray.contextMenu().aboutToShow.emit()
            item = window.tray_favorites_menu.actions()[0]
            self.assertIn("&&", item.text())
            self.assertTrue(window.tray_recent_action.isEnabled())
            item.trigger()
            launch.assert_called_with(favorite[0])
            window.tray_recent_action.trigger()
            launch.assert_called_with(recent[0])
            restore.assert_not_called()
            window.tray_recent_action.trigger()
            self.assertIs(window.nav.currentItem(), window.nav_items["claude_desktop"])
            restore.assert_called_once_with()
            window.tray_log_action.trigger()
            self.assertIs(window.nav.currentItem(), window.nav_items["history"])
            self.assertEqual(restore.call_count, 2)

    def test_fresh_theme_defaults_to_light_and_legacy_dark_is_kept(self):
        for dark in (False, True):
            with self.subTest(dark=dark):
                if dark:
                    app.save_json(self.settings_file, {"theme": "深色"})
                window = self.create_window()
                self.assertEqual(window.dark_theme, dark)
                window.show()
                self.qt.processEvents()
                canvas = window.palette().color(QPalette.ColorRole.Window)
                welcome_margin = window.welcome_page.grab(QRect(3, 3, 1, 1)).toImage()
                self.assertEqual(welcome_margin.pixelColor(0, 0), canvas)
                sidebar = window.sidebar.grab().toImage()
                scale = sidebar.devicePixelRatio()
                self.assertEqual(sidebar.pixelColor(sidebar.width() - 1, round(3 * scale)), canvas)
                footer_x = round(18 * scale)
                footer_start = round(window.nav.geometry().bottom() * scale)
                for y in range(footer_start, sidebar.height()):
                    self.assertEqual(sidebar.pixelColor(footer_x, y), canvas)

    def test_theme_button_changes_palette_and_restores_after_reopen(self):
        app.save_json(self.settings_file, {"theme": "深色", "last_feature": "notes"})
        window = self.create_window()
        window.show()
        self.qt.processEvents()
        self.assertTrue(window.dark_theme)
        self.assertTrue(window.theme_button.isVisible())
        self.assertFalse(window.theme_button.icon().isNull())
        self.assertEqual(window.theme_button.text(), "")
        self.assertTrue(window.theme_button.accessibleName())
        dark_window_color = window.palette().color(QPalette.ColorRole.Window)

        QTest.mouseClick(window.theme_button, Qt.MouseButton.LeftButton)
        self.qt.processEvents()
        self.assertFalse(window.dark_theme)
        light_window_color = window.palette().color(QPalette.ColorRole.Window)
        self.assertGreater(light_window_color.lightness(), dark_window_color.lightness())
        self.assertEqual(app.load_json(self.root / "window-layout.json", {})["theme"], "浅色")
        self.assertEqual(app.load_json(self.settings_file, {})["theme"], "深色")

        restored = self.create_window()
        self.assertFalse(restored.dark_theme)
        restored.show()
        self.qt.processEvents()
        QTest.mouseClick(restored.theme_button, Qt.MouseButton.LeftButton)
        self.assertTrue(restored.dark_theme)
        self.assertEqual(app.load_json(self.root / "window-layout.json", {})["theme"], "深色")

    def test_active_legacy_assistant_workspace_opens_in_place(self):
        url = "https://fixture.example"
        user = {"id": "workstation-account", "email": "fixture@example.test"}
        DesktopSession(self.root / "account-session.bin").save(url, "fixture-token", user)
        app.save_json(self.settings_file, {"account_server": url, "account_workspace_active": True})
        workspace = self.root / "account-workspaces" / account_key(url, user["id"]) / "ai-assistants"
        workspace.mkdir(parents=True)
        from ai_assistants import AssistantStore
        store = AssistantStore(workspace)
        store.data["profiles"]["codex"]["proxy"] = "http://127.0.0.1:8101"
        store.save(store.data)
        window = self.create_window()
        self.assertEqual(window.ai_assistants_page.root, workspace)
        self.assertEqual(window.ai_assistants_page.profiles["codex"].proxy.text(), "http://127.0.0.1:8101")

    def test_uncorrelated_old_session_defaults_to_guest_workspace(self):
        old_url = "https://old.fixture.example"
        user = {"id": "workstation-account", "email": "fixture@example.test"}
        DesktopSession(self.root / "account-session.bin").save(old_url, "fixture-token", user)
        app.save_json(self.settings_file, {"account_server": "https://other.fixture.example", "account_workspace_active": True})
        workspace = self.root / "account-workspaces" / account_key(old_url, user["id"]) / "ai-assistants"
        workspace.mkdir(parents=True)
        self.assertEqual(self.create_window().ai_assistants_page.root, self.root / "ai-assistants")
        self.assertTrue(workspace.is_dir())

    def test_legacy_session_reads_token_and_identity_independently(self):
        session = DesktopSession(self.root / "account-session.bin")
        url = "https://fixture.example"
        user = {"id": "account", "email": "fixture@example.test", "display_name": "Fixture"}
        self.assertEqual((session.load(url), session.user(url)), ("", None))

        session.save(url, 12, user)
        self.assertEqual((session.load(url + "/"), session.user(url + "/")), ("", user))
        session.save(url, "fixture-token", {"id": "account"})
        self.assertEqual((session.load(url), session.user(url)), ("fixture-token", None))
        self.assertEqual((session.load("https://other.example"), session.user("https://other.example")), ("", None))

        session.path.write_text("damaged", encoding="utf-8")
        self.assertEqual((session.load(url), session.user(url)), ("", None))

    def test_retired_ui_is_not_loaded_on_startup(self):
        source = """
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
import app
qt = QApplication([])
app.APP_DIR = Path(sys.argv[1])
app.SETTINGS_FILE = app.APP_DIR / "settings.json"
window = app.MainWindow()
for name in ('web_server', 'account_panel', 'campus_network', 'campus_page', 'timetable_page', 'text_notes_page',
             'component_installer', 'brightdata_page', 'folder_sync', 'tailscale_sync', 'omini_api_page',
             'device_pages', 'device_services', 'device_invites', 'folder_pairing', 'remote_desktop',
             'remote_desktop_window', 'remote_devices'):
    assert name not in sys.modules, name
window.quitting = True
window.close()
"""
        result = subprocess.run([sys.executable, "-c", source, str(self.root)], capture_output=True, text=True,
                                timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
