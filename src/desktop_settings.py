"""Current-user Windows startup options for the desktop application."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from PySide6.QtWidgets import QCheckBox, QFrame, QGroupBox, QLabel, QVBoxLayout, QWidget

from assistant_data import atomic_bytes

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
    def __init__(self, data_dir: Path, *, source_launcher: Path, tray_available: bool, parent=None):
        super().__init__(parent)
        self._data_dir = data_dir
        self._source_launcher = source_launcher
        self._tray_available = tray_available

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 22, 28, 20)
        layout.setSpacing(16)
        header = QFrame()
        header.setObjectName("pageHeader")
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(22, 15, 22, 15)
        header_layout.setSpacing(5)
        title = QLabel("设置")
        title.setObjectName("pageTitle")
        header_layout.addWidget(title)
        subtitle = QLabel("应用于当前 Windows 用户")
        subtitle.setObjectName("pageSubtitle")
        subtitle.setWordWrap(True)
        header_layout.addWidget(subtitle)
        layout.addWidget(header)

        group = QGroupBox("启动")
        group_layout = QVBoxLayout(group)
        group_layout.setSpacing(8)
        self.autostart_checkbox = QCheckBox("开机自启")
        group_layout.addWidget(self.autostart_checkbox)
        description = QLabel("登录 Windows 时打开工具箱。也可在 Windows 设置的「启动」中管理。")
        description.setObjectName("muted")
        description.setWordWrap(True)
        group_layout.addWidget(description)

        self.minimized_checkbox = QCheckBox("登录时最小化到托盘")
        self.minimized_checkbox.setToolTip("仅在开机自启时生效")
        group_layout.addWidget(self.minimized_checkbox)
        self.status = QLabel()
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        group_layout.addWidget(self.status)
        layout.addWidget(group)
        layout.addStretch()

        self.autostart_checkbox.clicked.connect(self._change_autostart)
        self.minimized_checkbox.clicked.connect(self._change_minimized)
        self.refresh()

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
