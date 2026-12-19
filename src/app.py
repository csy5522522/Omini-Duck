"""Omini Duck Windows desktop entry point."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

from delta_apply import acknowledge_startup, installed_update_root, launch_delta, recover_interrupted_update

if __name__ == "__main__" and getattr(sys, "frozen", False) and recover_interrupted_update():
    sys.exit(0)

from project_paths import PROJECT_ROOT, RESOURCE_ROOT
from app_version import APP_VERSION
from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow,
    QMenu, QMessageBox, QStackedWidget, QSystemTrayIcon, QToolButton, QVBoxLayout, QWidget,
)

from updater import Delta, launch_installer

# Keep the original data directory and installer identity for in-place upgrades.
APP_NAME = "Omini工具箱"
WINDOW_TITLE = "Omini Duck"
APP_DIR = Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
SETTINGS_FILE = APP_DIR / "settings.json"


def resource_path(relative: str) -> Path:
    return RESOURCE_ROOT / relative


def load_json(path: Path, fallback: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return fallback


def save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def assistant_workspace(settings: dict[str, Any]) -> Path:
    local = APP_DIR / "ai-assistants"
    if settings.get("account_workspace_active") is not True:
        return local

    # Reopen the last active workspace using only the legacy local identity.
    from account_client import DEFAULT_SERVICE, DesktopSession, account_key, service_url

    try:
        url = service_url(settings.get("account_server", DEFAULT_SERVICE))
    except (ValueError, TypeError, AttributeError):
        return local
    user = DesktopSession(APP_DIR / "account-session.bin").user(url)
    if user is None:
        return local
    existing = APP_DIR / "account-workspaces" / account_key(url, user["id"]) / "ai-assistants"
    return existing if existing.is_dir() else local


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        from ai_assistants_page import AiAssistantsPage
        from device_pages import OminiDeskPage, SyncthingPage
        from desktop_settings import DesktopSettingsPage
        from prompt_library import PromptLibraryPage
        from updater_page import DesktopUpdateController

        APP_DIR.mkdir(parents=True, exist_ok=True)
        self.layout_file = APP_DIR / "window-layout.json"
        settings = load_json(SETTINGS_FILE, {})
        if not isinstance(settings, dict):
            settings = {}
        self.dark_theme = settings.get("theme", "深色") == "深色"
        self.pending_update = None
        self.quitting = False
        self.setWindowTitle(WINDOW_TITLE)
        icon = QIcon(str(resource_path("assets/omini_icon.ico")))
        QApplication.setWindowIcon(icon)
        self.setWindowIcon(icon)
        self.resize(1200, 860)
        self.setMinimumSize(900, 640)
        self.ai_assistants_page = AiAssistantsPage(assistant_workspace(settings), self)
        self.settings_page = DesktopSettingsPage(
            APP_DIR, source_launcher=PROJECT_ROOT / "app.py", tray_available=QSystemTrayIcon.isSystemTrayAvailable()
        )
        self.prompt_library_page = PromptLibraryPage(APP_DIR)
        self.folder_page = SyncthingPage(APP_DIR)
        self.remote_page = OminiDeskPage(APP_DIR)
        self._exit_after_remote = False
        self.remote_page.host.session_changed.connect(self._remote_session_changed)
        self.remote_page.host.close_stalled.connect(self._remote_close_stalled)
        self.settings_page.sync_preferences_submitted.connect(self.folder_page.save_sync_preferences)
        self.settings_page.sync_now_requested.connect(self.folder_page.sync_now)
        self.settings_page.sync_stop_requested.connect(self.folder_page.stop_sync)
        self.folder_page.sync_preferences_changed.connect(self.settings_page.apply_sync_preferences)
        self.folder_page.sync_activity_changed.connect(self.settings_page.set_sync_activity)
        self.folder_page.sync_feedback.connect(self.settings_page.show_sync_feedback)
        self.folder_page.sync_schedule_error_changed.connect(self.settings_page.show_sync_schedule_error)
        self.folder_page.load_sync_preferences()
        self.update_controller = DesktopUpdateController(
            APP_VERSION, APP_DIR / "updates", self, delta_root=installed_update_root()
        )
        self.update_controller.install_requested.connect(self.install_update)
        self._build_ui()
        self.update_controller.status_changed.connect(self.set_version_status)
        self.set_version_status("pending", "")
        self.restore_window_layout()
        self.apply_theme()
        self.window_layout_timer = QTimer(self)
        self.window_layout_timer.setSingleShot(True)
        self.window_layout_timer.setInterval(500)
        self.window_layout_timer.timeout.connect(self.save_window_layout)
        self._build_tray()
        QTimer.singleShot(0, self.folder_page.resume_if_requested)

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(10, 0, 10, 12)
        side.setSpacing(8)

        self.brand_header = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.brand_header.setContentsMargins(0, 36, 0, 36)
        self.brand_header.setSpacing(8)
        self.brand_icon = QLabel()
        self.brand_icon.setFixedSize(36, 36)
        self.brand_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_size = self.brand_icon.size()
        self.brand_icon.setPixmap(self.windowIcon().pixmap(icon_size, self.devicePixelRatioF()))
        self.brand_header.addWidget(self.brand_icon, alignment=Qt.AlignmentFlag.AlignCenter)
        self.brand_title = QLabel("Omini Ai工具箱")
        self.brand_title.setObjectName("sidebarBrand")
        self.brand_header.addWidget(self.brand_title, alignment=Qt.AlignmentFlag.AlignCenter)
        self.version_button = QToolButton()
        self.version_button.setText(f"v{APP_VERSION}")
        self.version_button.setObjectName("versionButton")
        self.version_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.version_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.version_button.clicked.connect(self.update_controller.open_install_center)
        self.brand_header.addWidget(self.version_button, alignment=Qt.AlignmentFlag.AlignCenter)
        side.addLayout(self.brand_header)
        side.setAlignment(self.brand_header, Qt.AlignmentFlag.AlignHCenter)

        tabs = self.ai_assistants_page.tabs
        tabs.tabBar().hide()
        self.nav = QListWidget()
        self.nav.setObjectName("navigation")
        self.nav.setAccessibleName("工具箱导航")
        self.nav.setIconSize(QSize(20, 20))
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.assistant_sections = {
            tabs.tabBar().tabData(index): index for index in range(tabs.count())
        }
        entries = [("home", "首页")]
        entries.extend((key, tabs.tabText(index)) for key, index in self.assistant_sections.items())
        entries.extend((("prompt_library", "提示词工程"), ("folders", "文件夹"),
                        ("remote_control", "远程控制"), ("settings", "设置")))
        self.nav_items = {}
        for key, label in entries:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setToolTip(label)
            item.setData(Qt.ItemDataRole.AccessibleTextRole, label)
            item.setSizeHint(QSize(0, 44))
            self.nav.addItem(item)
            self.nav_items[key] = item
        side.addWidget(self.nav, 1)

        divider = QFrame()
        divider.setObjectName("sidebarDivider")
        divider.setFixedHeight(1)
        side.addWidget(divider)
        self.sidebar_actions = QHBoxLayout()
        self.sidebar_actions.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.sidebar_actions.setSpacing(6)
        self.sidebar_toggle = QToolButton()
        self.sidebar_toggle.setObjectName("sidebarToggle")
        self.sidebar_toggle.clicked.connect(lambda: self.set_sidebar_collapsed(not self.sidebar_collapsed))
        self.theme_button = QToolButton()
        self.theme_button.setObjectName("themeToggle")
        self.theme_button.setCheckable(True)
        self.theme_button.clicked.connect(self.toggle_theme)
        for button in (self.sidebar_toggle, self.theme_button):
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.setFixedSize(40, 36)
            button.setIconSize(QSize(20, 20))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            self.sidebar_actions.addWidget(button)
        side.addLayout(self.sidebar_actions)
        self.set_sidebar_collapsed(False, save=False)
        layout.addWidget(self.sidebar)
        from welcome_page import WelcomePage

        self.welcome_page = WelcomePage(resource_path("assets/desktop-welcome-duck.png"))
        self.content_stack = QStackedWidget()
        self.standalone_pages = {
            "home": self.welcome_page,
            "prompt_library": self.prompt_library_page,
            "folders": self.folder_page,
            "remote_control": self.remote_page,
            "settings": self.settings_page,
        }
        self.content_stack.addWidget(self.welcome_page)
        self.content_stack.addWidget(self.ai_assistants_page)
        self.content_stack.addWidget(self.prompt_library_page)
        self.content_stack.addWidget(self.folder_page)
        self.content_stack.addWidget(self.remote_page)
        self.content_stack.addWidget(self.settings_page)
        layout.addWidget(self.content_stack, 1)

        self.nav.currentItemChanged.connect(self.change_section)
        tabs.currentChanged.connect(self.select_assistant_section)
        self.nav.setCurrentItem(self.nav_items["home"])

    def change_section(self, item, _previous) -> None:
        if item is None:
            return
        section = item.data(Qt.ItemDataRole.UserRole)
        if (self.content_stack.currentWidget() is self.prompt_library_page
                and section != "prompt_library" and not self.prompt_library_page.flush()):
            with QSignalBlocker(self.nav):
                self.nav.setCurrentItem(self.nav_items["prompt_library"])
            return
        if section in self.standalone_pages:
            self.content_stack.setCurrentWidget(self.standalone_pages[section])
            return
        self.content_stack.setCurrentWidget(self.ai_assistants_page)
        self.ai_assistants_page.tabs.setCurrentIndex(self.assistant_sections[section])

    def select_assistant_section(self, index: int) -> None:
        if index >= 0 and self.content_stack.currentWidget() is self.ai_assistants_page:
            section = self.ai_assistants_page.tabs.tabBar().tabData(index)
            self.nav.setCurrentItem(self.nav_items[section])

    def set_sidebar_collapsed(self, collapsed: bool, *, save: bool = True) -> None:
        self.sidebar_collapsed = collapsed
        self.sidebar.setFixedWidth(76 if collapsed else 256)
        direction = QBoxLayout.Direction.TopToBottom if collapsed else QBoxLayout.Direction.LeftToRight
        self.brand_header.setDirection(direction)
        self.brand_title.setVisible(not collapsed)
        for index in range(self.nav.count()):
            item = self.nav.item(index)
            item.setText("" if collapsed else item.toolTip())
        self.sidebar_actions.setDirection(direction)
        self.update_sidebar_controls()
        if save:
            self.save_window_layout()

    def set_version_status(self, status: str, latest: str) -> None:
        label = {
            "pending": "正在检查更新",
            "current": "当前已是最新版本",
            "available": f"可更新到 v{latest}",
            "unknown": "暂未确认更新状态",
        }[status]
        button = self.version_button
        button.setProperty("updateStatus", status)
        button.setToolTip(label + " · 软件更新")
        button.setAccessibleName(f"v{APP_VERSION}，{label}，软件更新")
        button.style().unpolish(button)
        button.style().polish(button)
        button.update()

    def update_sidebar_controls(self) -> None:
        from desktop_theme import navigation_icon

        label = "展开侧边栏" if self.sidebar_collapsed else "折叠侧边栏"
        icon = "expand" if self.sidebar_collapsed else "collapse"
        self.sidebar_toggle.setIcon(navigation_icon(icon, self.dark_theme))
        self.sidebar_toggle.setToolTip(label)
        self.sidebar_toggle.setAccessibleName(label)

        theme_label = "切换浅色主题" if self.dark_theme else "切换深色主题"
        self.theme_button.setIcon(navigation_icon("sun" if self.dark_theme else "moon", self.dark_theme))
        self.theme_button.setToolTip(theme_label)
        self.theme_button.setAccessibleName(theme_label)
        self.theme_button.setChecked(self.dark_theme)

    def toggle_theme(self) -> None:
        self.dark_theme = not self.dark_theme
        self.apply_theme()
        self.save_window_layout()

    def apply_theme(self) -> None:
        from desktop_theme import apply_desktop_theme, navigation_icon

        apply_desktop_theme(self, self.dark_theme)
        self.welcome_page.set_dark(self.dark_theme)
        self.ai_assistants_page.sync_theme(self.dark_theme)
        for index in range(self.nav.count()):
            item = self.nav.item(index)
            item.setIcon(navigation_icon(item.data(Qt.ItemDataRole.UserRole), self.dark_theme))
        self.update_sidebar_controls()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        from desktop_theme import apply_desktop_caption

        apply_desktop_caption(self, self.dark_theme)

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(self.windowIcon(), self)
        self.tray.setToolTip(WINDOW_TITLE)
        menu = QMenu(self)
        menu.addAction("打开工具箱", self.restore_window)
        menu.addAction("打开 Codex 主程序", self._start_primary_codex_from_tray)
        menu.addSeparator()
        self.tray_recent_action = menu.addAction("启动上次使用的配置", self._start_recent_from_tray)
        self.tray_favorites_menu = menu.addMenu("启动收藏预设")
        self.tray_log_action = menu.addAction("打开运行日志", self._open_log_from_tray)
        menu.addSeparator()
        menu.addAction("退出工具箱", self.quit_from_tray)
        menu.aboutToShow.connect(self._refresh_tray_presets)
        self._refresh_tray_presets()
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def _refresh_tray_presets(self) -> None:
        page = self.ai_assistants_page
        last = page.tray_last_launch_option()
        action = self.tray_recent_action
        action.setData(last[0] if last else None)
        action.setText("启动上次使用 · " + last[1].replace("&", "&&") if last else "启动上次使用的配置")
        action.setEnabled(last is not None)
        favorites = self.tray_favorites_menu
        favorites.clear()
        for target, label in page.tray_launch_options():
            action = favorites.addAction(label.replace("&", "&&"))
            action.triggered.connect(lambda checked=False, target=target: self._start_from_tray(target))
        if not favorites.actions():
            favorites.addAction("在程序启动页收藏配置").setEnabled(False)

    def _start_recent_from_tray(self) -> None:
        target = self.tray_recent_action.data()
        if isinstance(target, str):
            self._start_from_tray(target)

    def _start_primary_codex_from_tray(self) -> None:
        if self.quitting or self.ai_assistants_page.launch_primary_codex(saved_only=True):
            return
        self.nav.setCurrentItem(self.nav_items["codex"])
        self.restore_window()

    def _start_from_tray(self, target: str) -> None:
        if self.quitting or self.ai_assistants_page.launch_from_tray(target):
            return
        section = target.removeprefix("assistant/").partition("/")[0]
        if section in self.assistant_sections:
            self.nav.setCurrentItem(self.nav_items[section])
        self.restore_window()

    def _open_log_from_tray(self) -> None:
        self.nav.setCurrentItem(self.nav_items["history"])
        self.restore_window()

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.restore_window()

    def install_update(self, artifact) -> None:
        self.pending_update = artifact
        if isinstance(artifact, Delta) and self.remote_page.host.is_active():
            self.nav.setCurrentItem(self.nav_items["remote_control"])
            self.remote_page.status.setText("更新已准备好。本次远控结束后，工具箱会自动重启。")
            return
        self.quitting = True
        self.close()

    def restore_window(self) -> None:
        if self.isMinimized():
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.show()
        self.raise_()
        self.activateWindow()

    def quit_from_tray(self) -> None:
        self.quitting = True
        self.close()

    def restore_window_layout(self):
        import base64
        value = load_json(self.layout_file, {})
        if not isinstance(value, dict):
            return
        theme = value.get("theme")
        if theme in ("浅色", "深色"):
            self.dark_theme = theme == "深色"
        self.set_sidebar_collapsed(value.get("sidebar_collapsed") is True, save=False)
        try:
            geometry = value.get("geometry", "")
            if geometry:
                self.restoreGeometry(base64.b64decode(geometry, validate=True))
        except (ValueError, TypeError):
            pass

    def save_window_layout(self):
        import base64
        if self.isMinimized(): return
        save_json(self.layout_file, {
            "geometry": base64.b64encode(bytes(self.saveGeometry())).decode("ascii"),
            "sidebar_collapsed": self.sidebar_collapsed,
            "theme": "深色" if self.dark_theme else "浅色",
        })

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "window_layout_timer"): self.window_layout_timer.start()

    def moveEvent(self, event):
        super().moveEvent(event)
        if hasattr(self, "window_layout_timer"): self.window_layout_timer.start()

    def closeEvent(self, event: Any) -> None:
        if not self.prompt_library_page.flush():
            self.pending_update = None
            self.quitting = False
            self.nav.setCurrentItem(self.nav_items["prompt_library"])
            self.restore_window()
            event.ignore()
            return
        self.window_layout_timer.stop()
        self.save_window_layout()
        if (not self.quitting and QSystemTrayIcon.isSystemTrayAvailable()
                and (self.ai_assistants_page.wants_background or self.folder_page.wants_background)):
            self.hide()
            self.tray.showMessage(APP_NAME, "已在托盘后台运行，右键托盘图标可退出。")
            event.ignore()
            return
        if self.remote_page.host.is_active():
            self.quitting = True
            self._exit_after_remote = True
            self.nav.setCurrentItem(self.nav_items["remote_control"])
            self.restore_window()
            self.remote_page.host.close_session()
            event.ignore()
            return
        self.ai_assistants_page.stop()
        self.update_controller.stop()
        self.folder_page.stop()
        self.remote_page.stop()
        workers = (*self.ai_assistants_page.active_workers(), *self.update_controller.workers(),
                   *self.folder_page.active_workers(), *self.remote_page.active_workers())
        if any(worker and worker.isRunning() for worker in workers):
            self.quitting = True
            # A thread may finish between isRunning() and connecting finished.
            # Recheck on the event loop so that race cannot leave a hidden app alive.
            QTimer.singleShot(50, self.close)
            event.ignore(); return
        self.tray.hide()
        event.accept()
        if self.quitting:
            # Closing an already-hidden window does not emit lastWindowClosed.
            QTimer.singleShot(0, QApplication.instance().quit)

    def _remote_session_changed(self, active):
        if self._exit_after_remote and not active:
            self._exit_after_remote = False
            QTimer.singleShot(0, self.close)
        elif not active and isinstance(self.pending_update, Delta):
            # Recheck the session when the event loop resumes before requesting exit.
            QTimer.singleShot(0, self._resume_pending_delta)

    def _resume_pending_delta(self):
        if isinstance(self.pending_update, Delta):
            self.install_update(self.pending_update)

    def _remote_close_stalled(self):
        if self._exit_after_remote:
            self._exit_after_remote = False
            self.pending_update = None
            self.quitting = False
            self.remote_page.status.setText("尚未确认远程会话已结束。请查看 RustDesk 中的会话，再退出或安装更新。")


def main() -> None:
    from desktop_settings import startup_minimized

    app = QApplication(sys.argv)
    app.setApplicationName(WINDOW_TITLE)
    window = MainWindow()
    if "--startup" not in sys.argv or not window.tray.isVisible() or not startup_minimized(APP_DIR):
        window.show()
    QTimer.singleShot(0, lambda: acknowledge_startup(APP_VERSION))
    if os.environ.pop("OMINI_UPDATE_NOTICE", ""):
        QTimer.singleShot(0, lambda: QMessageBox.information(
            window, "更新已回退", "已恢复到更新前的版本。再次检查更新时，可以使用完整安装包。"
        ))
    QTimer.singleShot(250, window.update_controller.check_status)
    exit_code = app.exec()
    if window.pending_update:
        try:
            artifact = window.pending_update
            if isinstance(artifact, Delta):
                launch_delta(artifact.path, artifact.sha256, artifact.from_version, artifact.version)
            else:
                launch_installer(artifact)
        except (ValueError, OSError) as error:
            detail = str(error) if isinstance(error, ValueError) else "更新文件读取或启动失败。"
            QMessageBox.warning(None, "更新未启动", detail + "\n请重新打开工具箱，点击左上角版本号再试。")
            exit_code = 1
    sys.exit(exit_code)


if __name__ == "__main__":
    if "--self-test-desktop" in sys.argv:
        from self_tests.desktop import run_desktop_test
        sys.exit(run_desktop_test(sys.modules[__name__]))
    if "--self-test-ai-assistants" in sys.argv:
        from self_tests.ai_assistants import run_ai_assistants_test
        sys.exit(run_ai_assistants_test(sys.modules[__name__]))
    if "--self-test-update" in sys.argv:
        from self_tests.update import run_update_test
        sys.exit(run_update_test(sys.modules[__name__]))
    main()
