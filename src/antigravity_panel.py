"""Antigravity launch-page context status and plugin controls."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import QCheckBox, QGroupBox, QLabel, QPushButton, QVBoxLayout, QWidget

from antigravity_plugin import AntigravityPluginStore, default_plugin_settings, inspect_antigravity_host_integrity
from token_stats import format_tokens, read_latest_antigravity_context
from ui_layout import FlowLayout


_PLUGIN_INSTALL_KEYS = ("plugin_repo_url", "plugin_local_dir", "install_viewer_on_plugin_launch")


class _ContextWorker(QThread):
    ready = Signal(object)

    def __init__(self, ag_dir: Path | None, limits: dict, parent=None):
        super().__init__(parent)
        self.ag_dir = ag_dir
        self.limits = limits

    def run(self) -> None:
        try:
            result = read_latest_antigravity_context(ag_dir=self.ag_dir, custom_context_limits=self.limits)
        except (OSError, ValueError):
            result = None
        self.ready.emit(result)


class AntigravityContextStatus(QWidget):
    def __init__(self, store: AntigravityPluginStore, parent=None):
        super().__init__(parent)
        self.store = store
        self._ag_dir: Path | None = None
        self._worker: _ContextWorker | None = None
        self._stopping = False
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.refresh)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.status = QLabel()
        self.status.setObjectName("muted")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        if not self._stopping:
            self.poll_timer.start(max(1000, self.store.data.get("poll_interval_sec", 3) * 1000))

    def hideEvent(self, event) -> None:
        self.poll_timer.stop()
        super().hideEvent(event)

    def refresh(self) -> None:
        if self._stopping or self._worker is not None:
            return
        worker = _ContextWorker(self._ag_dir, dict(self.store.data.get("model_context_limits", {})), self)
        worker.ready.connect(self._show_context)
        worker.finished.connect(self._clear_worker)
        self._worker = worker
        worker.start()

    def _show_context(self, result: dict | None) -> None:
        if self._stopping:
            return
        self.status.setVisible(result is not None)
        if result is None:
            self.status.clear()
            return
        percent = result["context_percent"]
        used = format_tokens(result["context_tokens"])
        limit = format_tokens(result["context_limit"])
        warning = " · 接近上下文上限" if percent >= self.store.data["context_warn_percent"] else ""
        self.status.setText(f"最近会话上下文 {percent:.0f}%（{used} / {limit} Token）{warning}")

    def _clear_worker(self) -> None:
        worker = self.sender()
        if self._worker is worker:
            self._worker = None
        if worker is not None:
            worker.deleteLater()

    def stop(self) -> None:
        self._stopping = True
        self.poll_timer.stop()


class AntigravityPluginControls(QGroupBox):
    def __init__(
        self,
        store: AntigravityPluginStore,
        *,
        program_provider: Callable[[], str],
        launch_button: QPushButton,
        install_callback: Callable[[], None],
        restore_callback: Callable[[], None],
        parent=None,
    ):
        super().__init__("Antigravity 插件", parent)
        self.store = store
        self._program_provider = program_provider
        layout = QVBoxLayout(self)

        self.integrity_label = QLabel()
        self.integrity_label.setObjectName("muted")
        self.integrity_label.setTextFormat(Qt.TextFormat.PlainText)
        self.integrity_label.setWordWrap(True)
        layout.addWidget(self.integrity_label)

        self.restore_on_launch = QCheckBox("普通启动时自动还原原版")
        self.restore_on_launch.setChecked(store.data["restore_clean_on_plain_launch"])
        self.restore_on_launch.toggled.connect(self._save_restore_setting)
        layout.addWidget(self.restore_on_launch)

        self.install_button = QPushButton("安装或更新插件")
        self.install_button.clicked.connect(install_callback)
        self.restore_button = QPushButton("还原原版")
        self.restore_button.clicked.connect(restore_callback)
        self.reset_install_button = QPushButton("重置插件安装设置")
        self.reset_install_button.clicked.connect(self._reset_install_settings)
        actions = FlowLayout(spacing=8)
        for button in (launch_button, self.install_button, self.restore_button, self.reset_install_button):
            actions.addWidget(button)
        layout.addLayout(actions)
        self._sync_install_controls()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_status()

    def refresh_status(self) -> None:
        self._sync_install_controls()
        state = inspect_antigravity_host_integrity(self._program_provider())
        if state["installed"]:
            text = "已安装上下文插件。"
        elif state["found"] and state["clean"]:
            text = "当前为官方原版。"
        else:
            text = state["message"]
        self.integrity_label.setText(text)

    def _sync_install_controls(self) -> None:
        defaults = default_plugin_settings()
        changed = any(self.store.data[key] != defaults[key] for key in _PLUGIN_INSTALL_KEYS)
        self.reset_install_button.setVisible(changed)

    def _reset_install_settings(self) -> None:
        defaults = default_plugin_settings()
        if self._save_settings({key: defaults[key] for key in _PLUGIN_INSTALL_KEYS}):
            self._sync_install_controls()
            self.integrity_label.setText("已恢复默认插件安装设置。")

    def _save_restore_setting(self, enabled: bool) -> None:
        if not self._save_settings({"restore_clean_on_plain_launch": enabled}):
            with QSignalBlocker(self.restore_on_launch):
                self.restore_on_launch.setChecked(self.store.data["restore_clean_on_plain_launch"])

    def _save_settings(self, values: dict) -> bool:
        try:
            self.store.save({**self.store.data, **values})
        except (OSError, ValueError, RuntimeError):
            self.integrity_label.setText("设置保存失败，原设置已保留。")
            return False
        return True
