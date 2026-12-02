"""Current-user Windows startup options for the desktop application."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from PySide6.QtCore import QTime, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QFrame, QGroupBox, QLabel, QPushButton, QSpinBox, QTimeEdit,
    QVBoxLayout, QWidget,
)

from assistant_data import atomic_bytes
from ui_layout import FlowLayout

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
    sync_preferences_submitted = Signal(dict)
    sync_now_requested = Signal()
    sync_stop_requested = Signal()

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
        layout.addWidget(self._folder_sync_settings())
        layout.addStretch()

        self.autostart_checkbox.clicked.connect(self._change_autostart)
        self.minimized_checkbox.clicked.connect(self._change_minimized)
        self.refresh()

    def _folder_sync_settings(self):
        group = QGroupBox("文件夹同步")
        self.sync_form = QFormLayout(group)
        self.sync_form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.sync_mode = QComboBox()
        for label, mode in (("自动同步", "automatic"), ("按间隔同步", "interval"), ("每天定时同步", "daily")):
            self.sync_mode.addItem(label, mode)
        self.sync_scan_interval = QSpinBox()
        self.sync_scan_interval.setRange(1, 86_400)
        self.sync_scan_interval.setValue(60)
        self.sync_scan_interval.setSuffix(" 秒")
        self.sync_interval = QSpinBox()
        self.sync_interval.setRange(1, 1_440)
        self.sync_interval.setValue(60)
        self.sync_interval.setSuffix(" 分钟")
        self.sync_daily_time = QTimeEdit(QTime(22, 0))
        self.sync_daily_time.setDisplayFormat("HH:mm")
        self.sync_form.addRow("同步方式", self.sync_mode)
        self.sync_form.addRow("自动同步补扫间隔", self.sync_scan_interval)
        self.sync_form.addRow("定时间隔", self.sync_interval)
        self.sync_form.addRow("每天同步时间", self.sync_daily_time)
        self.sync_mode_hint = QLabel()
        self.sync_mode_hint.setObjectName("muted")
        self.sync_mode_hint.setWordWrap(True)
        self.sync_form.addRow(self.sync_mode_hint)

        self.sync_save_button = QPushButton("保存同步设置")
        self.sync_save_button.clicked.connect(self._submit_sync_preferences)
        self.sync_now_button = QPushButton("立即同步")
        self.sync_now_button.clicked.connect(lambda: self.sync_now_requested.emit())
        self.sync_stop_button = QPushButton("停止同步")
        self.sync_stop_button.clicked.connect(lambda: self.sync_stop_requested.emit())
        actions = FlowLayout(spacing=8)
        for button in (self.sync_save_button, self.sync_now_button, self.sync_stop_button):
            actions.addWidget(button)
        self.sync_form.addRow(actions)
        self.sync_activity_label = QLabel()
        self.sync_activity_label.setObjectName("muted")
        self.sync_activity_label.setWordWrap(True)
        self.sync_form.addRow(self.sync_activity_label)
        self.sync_status = QLabel()
        self.sync_status.setObjectName("muted")
        self.sync_status.setTextFormat(Qt.TextFormat.PlainText)
        self.sync_status.setWordWrap(True)
        self.sync_status.hide()
        self.sync_form.addRow(self.sync_status)
        self.sync_schedule_warning = QLabel()
        self.sync_schedule_warning.setObjectName("muted")
        self.sync_schedule_warning.setTextFormat(Qt.TextFormat.PlainText)
        self.sync_schedule_warning.setWordWrap(True)
        self.sync_schedule_warning.hide()
        self.sync_form.addRow(self.sync_schedule_warning)
        self.sync_mode.currentIndexChanged.connect(self._show_sync_mode)
        self._show_sync_mode()
        self.set_sync_activity(False, False)
        return group

    def _show_sync_mode(self):
        mode = self.sync_mode.currentData()
        self.sync_form.setRowVisible(self.sync_scan_interval, mode == "automatic")
        self.sync_form.setRowVisible(self.sync_interval, mode == "interval")
        self.sync_form.setRowVisible(self.sync_daily_time, mode == "daily")
        hint = ("检测本机文件变化并定期补扫，双方在线时同步修改。" if mode == "automatic" else
                "只在指定的时间窗口传输。双方都用定时时，请让时间重叠。退出工具箱错过的时间不会补跑。")
        self.sync_mode_hint.setText(hint)

    def apply_sync_preferences(self, preferences):
        self.sync_mode.setCurrentIndex(max(0, self.sync_mode.findData(preferences["mode"])))
        self.sync_scan_interval.setValue(preferences["scan_interval_seconds"])
        self.sync_interval.setValue(preferences["interval_minutes"])
        self.sync_daily_time.setTime(QTime.fromString(preferences["daily_time"], "HH:mm"))

    def _submit_sync_preferences(self):
        self.sync_preferences_submitted.emit({
            "mode": self.sync_mode.currentData(),
            "scan_interval_seconds": self.sync_scan_interval.value(),
            "interval_minutes": self.sync_interval.value(),
            "daily_time": self.sync_daily_time.time().toString("HH:mm"),
        })

    def set_sync_activity(self, running, busy):
        for field in (self.sync_mode, self.sync_scan_interval, self.sync_interval, self.sync_daily_time, self.sync_save_button):
            field.setEnabled(not busy)
        self.sync_now_button.setEnabled(not busy)
        self.sync_stop_button.setVisible(running)
        self.sync_stop_button.setEnabled(running and not busy)
        self.sync_activity_label.setText(
            "正在托管同步。关闭窗口后可在托盘继续。" if running else "同步未运行。已有共享可点击「立即同步」。"
        )

    def show_sync_feedback(self, message):
        self.sync_status.setText(message)
        self.sync_status.setVisible(bool(message))

    def show_sync_schedule_error(self, message):
        self.sync_schedule_warning.setText(message)
        self.sync_schedule_warning.setVisible(bool(message))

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
