"""Desktop appearance and current-user Windows startup preferences."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from assistant_data import atomic_bytes
from desktop_theme import navigation_icon

if sys.platform == "win32":
    import winreg
else:
    winreg = None


STARTUP_ARGUMENT = "--startup"
STARTUP_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_VALUE = "OminiToolbox"


def startup_command(source_launcher: Path) -> str:
    executable = Path(sys.executable).absolute()
    if getattr(sys, "frozen", False):
        return subprocess.list2cmdline([str(executable), STARTUP_ARGUMENT])

    pythonw = executable.with_name("pythonw.exe")
    if pythonw.is_file():
        executable = pythonw
    return subprocess.list2cmdline([str(executable), str(source_launcher.absolute()), STARTUP_ARGUMENT])


def registered_startup_command() -> str:
    if winreg is None:
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            command, kind = winreg.QueryValueEx(key, STARTUP_VALUE)
    except FileNotFoundError:
        return ""
    if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) and isinstance(command, str):
        return command.strip()
    return ""


def set_startup_enabled(enabled: bool, source_launcher: Path) -> None:
    if winreg is None:
        raise OSError("开机启动设置适用于 Windows。")
    if enabled:
        command = startup_command(source_launcher)
        if len(command.encode("utf-16-le")) // 2 > 260:
            raise ValueError("路径过长。请从更短的路径启动工具箱后重试。")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, STARTUP_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, STARTUP_VALUE, 0, winreg.REG_SZ, command)
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, STARTUP_VALUE)
        except FileNotFoundError:
            pass


def startup_minimized(data_dir: Path) -> bool:
    try:
        data = json.loads((data_dir / "startup-settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("start_minimized") is True


class DesktopSettingsPage(QWidget):
    theme_requested = Signal(bool)
    sidebar_requested = Signal(bool)

    def __init__(self, data_dir: Path, *, source_launcher: Path, tray_available: bool, parent=None):
        super().__init__(parent)
        self._data_dir = data_dir
        self._source_launcher = source_launcher
        self._tray_available = tray_available

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 22, 28, 20)
        layout.setSpacing(14)
        header = QFrame()
        header.setObjectName("pageHeader")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(5)
        title = QLabel("设置")
        title.setObjectName("pageTitle")
        header_layout.addWidget(title)
        subtitle = QLabel("更改只对当前 Windows 用户生效")
        subtitle.setObjectName("pageSubtitle")
        subtitle.setWordWrap(True)
        header_layout.addWidget(subtitle)
        layout.addWidget(header)

        appearance = QGroupBox("外观")
        options = QGridLayout(appearance)
        options.setColumnStretch(0, 1)
        options.setHorizontalSpacing(8)
        options.setVerticalSpacing(12)
        self.theme_buttons = self._choice_row(options, 0, "界面主题", ("浅色", "深色"), self.theme_requested)
        self.sidebar_buttons = self._choice_row(options, 1, "侧边栏", ("展开", "折叠"), self.sidebar_requested)
        self.sync_appearance(dark=False, collapsed=False)
        layout.addWidget(appearance)

        group = QGroupBox("启动")
        group_layout = QVBoxLayout(group)
        group_layout.setSpacing(10)
        self.autostart_checkbox = QCheckBox("开机自启")
        group_layout.addWidget(self.autostart_checkbox)
        self.minimized_checkbox = QCheckBox("登录时最小化到托盘")
        self.minimized_checkbox.setToolTip("仅在开机自启时生效" if tray_available else "当前系统托盘不可用")
        group_layout.addWidget(self.minimized_checkbox)
        description = QLabel("仅影响登录 Windows 时的启动方式。手动打开时仍会显示主窗口。"
                             if tray_available else "当前系统托盘不可用，启动时将显示主窗口。")
        description.setObjectName("muted")
        description.setWordWrap(True)
        group_layout.addWidget(description)
        self.status = QLabel()
        self.status.setObjectName("muted")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        group_layout.addWidget(self.status)
        layout.addWidget(group)
        layout.addStretch()

        self.autostart_checkbox.clicked.connect(self._change_autostart)
        self.minimized_checkbox.clicked.connect(self._change_minimized)
        self.refresh()

    def _choice_row(self, grid: QGridLayout, row: int, title: str, labels: tuple[str, str], requested) -> QButtonGroup:
        grid.addWidget(QLabel(title), row, 0)
        group = QButtonGroup(self)
        for index, text in enumerate(labels):
            button = QPushButton(text)
            button.setCheckable(True)
            button.setMinimumWidth(96)
            button.setIconSize(QSize(18, 18))
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAccessibleName(f"{title}，{text}")
            group.addButton(button, index)
            grid.addWidget(button, row, index + 1)

        def on_toggled(index: int, checked: bool) -> None:
            if checked:
                requested.emit(bool(index))

        group.idToggled.connect(on_toggled)
        return group

    def sync_appearance(self, dark: bool, collapsed: bool) -> None:
        """Reflect changes from the window without requesting another change."""
        for group, value, icons in (
            (self.theme_buttons, dark, ("sun", "moon")),
            (self.sidebar_buttons, collapsed, ("expand", "collapse")),
        ):
            with QSignalBlocker(group):
                group.button(int(value)).setChecked(True)
                for index, icon in enumerate(icons):
                    group.button(index).setIcon(navigation_icon(icon, dark))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        command = ""
        message = ""
        available = winreg is not None
        if available:
            try:
                command = registered_startup_command()
            except OSError as error:
                available = False
                message = "读取开机自启设置失败：" + str(error)
            if command and command.casefold() != startup_command(self._source_launcher).casefold():
                message = "已登记其他位置的 Omini 工具箱。关闭再开启开关可登记当前版本。"
        else:
            message = "开机启动设置适用于 Windows。"
        self.autostart_checkbox.setEnabled(available)
        self.autostart_checkbox.setChecked(bool(command))
        self.minimized_checkbox.setChecked(startup_minimized(self._data_dir))
        self.minimized_checkbox.setEnabled(available and bool(command) and self._tray_available)
        self._show_status(message)

    def _show_status(self, message: str) -> None:
        self.status.setText(message)
        self.status.setVisible(bool(message))

    def _change_autostart(self, enabled: bool) -> None:
        try:
            set_startup_enabled(enabled, self._source_launcher)
        except (OSError, ValueError) as error:
            self.refresh()
            self._show_status("保存开机自启设置失败：" + str(error))
        else:
            self.refresh()

    def _change_minimized(self, enabled: bool) -> None:
        path = self._data_dir / "startup-settings.json"
        try:
            value = json.dumps({"start_minimized": enabled}).encode("utf-8")
            atomic_bytes(path, value)
        except OSError as error:
            self.refresh()
            self._show_status("保存托盘设置失败：" + str(error))
        else:
            self.refresh()
