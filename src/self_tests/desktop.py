"""Verify the standalone Windows desktop shell and its local data compatibility."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import traceback
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog, QMenuBar, QPushButton

from account_client import DesktopSession, account_key
from prompt_library import CARD_NAME_ROLE, PromptLibraryStore


def run_desktop_test(app_module):
    report = {"ok": False, "app_version": app_module.APP_VERSION}
    qt = QApplication.instance() or QApplication([])
    report_path = Path(os.environ.get("OMINI_SELF_TEST_LOG") or
                       Path.cwd() / "artifacts/verification" / f"desktop-self-test-{app_module.APP_VERSION}.json")
    report_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        with tempfile.TemporaryDirectory(prefix="omini-desktop-check-") as directory:
            root = Path(directory)
            settings_file = root / "settings.json"
            account_url = "https://fixture.example"
            account = {"id": "desktop-fixture", "email": "fixture@example.test"}
            workspace = root / "account-workspaces" / account_key(account_url, account["id"]) / "ai-assistants"
            workspace.mkdir(parents=True)
            DesktopSession(root / "account-session.bin").save(account_url, "fixture-token", account)
            app_module.save_json(settings_file, {
                "account_workspace_active": True, "account_server": account_url, "last_feature": "notes",
            })
            queue = root / "tasks.json"
            queue.write_bytes(b'[{"id":"old-queue","status":"queued"}]')
            with patch.object(app_module, "APP_DIR", root), patch.object(app_module, "SETTINGS_FILE", settings_file):
                window = app_module.MainWindow()
                try:
                    window.show()
                    qt.processEvents()
                    page = window.ai_assistants_page
                    assert window.nav.currentRow() == 0
                    assert window.content_stack.currentWidget() is window.welcome_page
                    assert window.welcome_page.isVisible() and not page.isVisible()
                    assert not any(button.isVisible() for button in window.welcome_page.findChildren(QPushButton))
                    report["welcome_page"] = True
                    assert not window.findChildren(QMenuBar)
                    for retired in ("account_button", "cloud_sync", "stack", "folder_page", "remote_page"):
                        assert not hasattr(window, retired), retired
                    report["single_ai_window"] = True
                    assert window.version_button.isVisible() and window.version_button.isEnabled()
                    assert window.sidebar.isAncestorOf(window.version_button)
                    assert app_module.APP_VERSION in window.version_button.text()
                    assert window.update_controller is not None
                    report["version_update_button"] = True
                    favorite = ("codex/api/fixture", "Codex · 收藏样本")
                    recent = ("assistant/claude_desktop", "Claude 桌面端")
                    with patch.object(page, "tray_launch_options", return_value=(favorite,)), \
                            patch.object(page, "tray_last_launch_option", return_value=recent), \
                            patch.object(page, "launch_from_tray", return_value=True) as launch:
                        window.tray.contextMenu().aboutToShow.emit()
                        window.tray_favorites_menu.actions()[0].trigger()
                        assert launch.call_args.args == (favorite[0],)
                        window.tray_recent_action.trigger()
                        assert launch.call_args.args == (recent[0],)
                        window.tray_log_action.trigger()
                        assert window.nav.currentItem() is window.nav_items["history"]
                        window.nav.setCurrentItem(window.nav_items["home"])
                    report["tray_launch_presets"] = True
                    assert not window.windowFlags() & Qt.WindowType.FramelessWindowHint
                    assert window.nav.isVisible() and window.nav.count() == 10
                    assert not page.tabs.tabBar().isVisible()
                    assert [window.nav.item(row).text() for row in range(window.nav.count())] == [
                        "首页", "Codex 桌面版", "Gemini 反重力", "Claude 桌面端", "DeepSeek Harness", "运行日志",
                        "提示词工程", "设置", "短视频下载", "端口映射",
                    ]
                    for key in ("video", "tunnel"):
                        window.nav.setCurrentItem(window.nav_items[key])
                        assert window.content_stack.currentWidget() is window.standalone_pages[key]
                    window.nav.setCurrentRow(0)
                    for row in range(1, page.tabs.count() + 1):
                        rectangle = window.nav.visualItemRect(window.nav.item(row))
                        QTest.mouseClick(window.nav.viewport(), Qt.MouseButton.LeftButton, pos=rectangle.center())
                        assert window.content_stack.currentWidget() is page
                        assert page.tabs.currentIndex() == row - 1
                    page.tabs.setCurrentIndex(0)
                    assert window.nav.currentRow() == 1
                    assert page.codex_tabs.tabText(0) == "程序启动"
                    assert page.codex_tabs.tabText(1) == "API 配置"
                    assert page.codex_tabs.tabText(2) == "Token 统计"
                    assert page.codex_tabs.tabText(3) == "账号池"
                    for name, tabs in page.extra_stats_tabs.items():
                        assert tabs.tabText(1) == "Token 统计"
                        assert tabs.widget(1) is page.token_stats[name]
                    assert set(page.token_stats) == {"codex", "antigravity", "claude_desktop", "deepseek"}
                    assert page.antigravity_token_stats.scope_combo.currentData() == "desktop"
                    assert [page.antigravity_tabs.tabText(index) for index in range(page.antigravity_tabs.count())] == [
                        "账号与代理", "程序启动", "Token 统计",
                    ]
                    manager = page.antigravity_manager
                    assert page.antigravity_tabs.widget(0) is manager
                    assert manager.worker is None and not manager.embedded
                    assert not hasattr(manager, "detach_button")
                    from antigravity_runtime import verify_bundle
                    verify_bundle()
                    report["antigravity_manager"] = True
                    antigravity = page.profiles["antigravity"]
                    assert antigravity.advanced_options.isHidden()
                    assert all(widget.isVisibleTo(antigravity) for widget in (
                        antigravity.mode, antigravity.proxy_port, antigravity.program,
                        antigravity.detect_button, antigravity.test_button,
                    ))
                    assert not page.antigravity_token_stats.details_button.isChecked()
                    rectangle = window.nav.visualItemRect(window.nav_items["prompt_library"])
                    QTest.mouseClick(window.nav.viewport(), Qt.MouseButton.LeftButton, pos=rectangle.center())
                    library = window.prompt_library_page
                    assert window.content_stack.currentWidget() is library
                    assert library.library_view.isVisible()
                    library.add_button.click()
                    assert library.editor_view.isVisible()
                    library.body.setPlainText("安装包自检提示词\n第一版正文")
                    library.back_button.click()
                    assert library.library_view.isVisible() and library.prompt_list.count() == 1
                    qt.processEvents()
                    item = library.prompt_list.item(0)
                    assert item.data(CARD_NAME_ROLE) == "安装包自检提示词"
                    card = library.prompt_list.visualItemRect(item)
                    assert card.width() > 0 and card.height() == card.width()
                    QTest.mouseClick(library.prompt_list.viewport(), Qt.MouseButton.LeftButton, pos=card.center())
                    assert library.editor_view.isVisible() and library.body.toPlainText() == "安装包自检提示词\n第一版正文"
                    with patch.object(QInputDialog, "getText", return_value=("安装包卡片标题", True)):
                        library.rename_button.click()
                    library.body.setPlainText("安装包自检提示词\n已更新正文")
                    rectangle = window.nav.visualItemRect(window.nav_items["settings"])
                    QTest.mouseClick(window.nav.viewport(), Qt.MouseButton.LeftButton, pos=rectangle.center())
                    assert window.content_stack.currentWidget() is window.settings_page
                    prompts = PromptLibraryStore(app_module.APP_DIR).prompts
                    assert [prompt["body"] for prompt in prompts.values()] == ["安装包自检提示词\n已更新正文"]
                    assert [prompt["card_name"] for prompt in prompts.values()] == ["安装包卡片标题"]
                    report["independent_token_panels"] = True
                    report["prompt_library"] = True
                    report["desktop_settings"] = True
                    expanded_width = window.sidebar.width()
                    assert not window.sidebar_toggle.icon().isNull() and not window.sidebar_toggle.text()
                    QTest.mouseClick(window.sidebar_toggle, Qt.MouseButton.LeftButton)
                    qt.processEvents()
                    assert window.sidebar.width() < expanded_width
                    assert window.nav.item(0).toolTip() == "首页"
                    assert window.nav.item(2).toolTip() == page.tabs.tabText(1)
                    window.set_sidebar_collapsed(False)
                    report["ai_sidebar_navigation"] = True
                    assert window.theme_button.isVisible() and not window.theme_button.icon().isNull()
                    assert not window.theme_button.text()
                    was_dark = window.dark_theme
                    window_color = window.palette().color(QPalette.ColorRole.Window)
                    QTest.mouseClick(window.theme_button, Qt.MouseButton.LeftButton)
                    qt.processEvents()
                    assert window.dark_theme != was_dark
                    assert window.palette().color(QPalette.ColorRole.Window) != window_color
                    saved_layout = app_module.load_json(root / "window-layout.json", {})
                    assert saved_layout["theme"] == ("深色" if window.dark_theme else "浅色")
                    QTest.mouseClick(window.theme_button, Qt.MouseButton.LeftButton)
                    assert window.dark_theme == was_dark
                    report["theme_toggle_persistence"] = True
                    assert page.root == workspace
                    assert queue.read_bytes() == b'[{"id":"old-queue","status":"queued"}]'
                    assert app_module.load_json(settings_file, {})["last_feature"] == "notes"
                    report["legacy_local_data_preserved"] = True
                    home_rect = window.nav.visualItemRect(window.nav.item(0))
                    QTest.mouseClick(window.nav.viewport(), Qt.MouseButton.LeftButton, pos=home_rect.center())
                    assert window.content_stack.currentWidget() is window.welcome_page
                    capture = os.environ.get("OMINI_DESKTOP_CAPTURE")
                    if capture:
                        capture_path = Path(capture)
                        capture_path.parent.mkdir(parents=True, exist_ok=True)
                        assert window.grab().save(str(capture_path))
                finally:
                    window.quitting = True
                    window.close()
                    QTest.qWait(100)
                    window.deleteLater()
                    qt.processEvents()
            report["ok"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["ok"] else 1
