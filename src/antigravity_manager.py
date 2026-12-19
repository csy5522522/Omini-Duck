"""Host the bundled Antigravity dashboard directly in Omini's native UI."""
from __future__ import annotations

import subprocess
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from antigravity_runtime import ManagerBundle, verify_bundle
from antigravity_server import ManagerServer, ServerSession
from desktop_theme import navigation_icon


class _ManagerWorker(QThread):
    """Own the service for the entire tab session, including graceful shutdown."""

    prepared = Signal(object, object)

    def __init__(self, parent):
        super().__init__(parent)
        self.cancelled = Event()
        self.error = ""

    def cancel(self):
        self.cancelled.set()

    def run(self):
        try:
            bundle = verify_bundle()
            if self.cancelled.is_set():
                return
            server = ManagerServer(bundle.executable, bundle.dist)
            try:
                session = server.start(self.cancelled.is_set)
                if self.cancelled.is_set():
                    return
                self.prepared.emit(bundle, session)
                del session
                while not self.cancelled.wait(1):
                    if not server.running():
                        self.error = "本地服务已停止。请检查服务设置后重试。"
                        return
            finally:
                server.stop()
        except RuntimeError as exc:
            self.error = str(exc)
        except (OSError, ValueError, subprocess.SubprocessError):
            self.error = "本地服务启动失败，请检查安装文件和数据目录权限。"


class AntigravityManagerPanel(QWidget):
    def __init__(self, root: Path, parent=None):
        super().__init__(parent)
        self.root = root
        self.worker: _ManagerWorker | None = None
        self.view = None
        self._auto_start = False
        self._stopping = False
        self._dark = False
        self._error = ""

        self.stack = QStackedLayout(self)
        self.stack.setContentsMargins(0, 8, 0, 0)
        self.placeholder = QFrame()
        self.placeholder.setObjectName("metricCard")
        self.stack.addWidget(self.placeholder)
        layout = QVBoxLayout(self.placeholder)
        layout.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.setContentsMargins(32, 30, 32, 30)
        layout.setSpacing(14)
        layout.addStretch()
        self.icon = QLabel()
        self.icon.setObjectName("shortcutIcon")
        self.icon.setFixedSize(52, 52)
        self.icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignHCenter)
        self.title = QLabel("Gemini 反重力")
        self.title.setObjectName("sectionTitle")
        layout.addWidget(self.title, 0, Qt.AlignmentFlag.AlignHCenter)
        self.status = QLabel("正在准备内置管理页…")
        self.status.setObjectName("muted")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setAccessibleName("管理页状态")
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setWordWrap(True)
        self.status.setMaximumWidth(420)
        layout.addWidget(self.status, 0, Qt.AlignmentFlag.AlignHCenter)
        self.progress = QProgressBar()
        self.progress.setFixedSize(188, 6)
        self.progress.setRange(0, 0)
        self.progress.setObjectName("managerProgress")
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress, 0, Qt.AlignmentFlag.AlignHCenter)
        self.retry = QPushButton("重试")
        self.retry.setObjectName("primary")
        self.retry.clicked.connect(self.open_manager)
        self.retry.hide()
        layout.addWidget(self.retry, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addStretch()

        self.controls = QWidget(self)
        row = QHBoxLayout(self.controls)
        row.setContentsMargins(0, 0, 0, 4)
        row.setSpacing(10)
        self.state = QLabel("本地服务")
        self.state.setObjectName("muted")
        row.addWidget(self.state)
        self.stop_button = QPushButton("停止服务")
        self.stop_button.setToolTip("关闭内置管理页，同时停止本地代理。")
        self.stop_button.clicked.connect(self.pause)
        row.addWidget(self.stop_button)
        self.controls.hide()
        self.sync_theme(False)

    @property
    def embedded(self):
        return self.view is not None and self.stack.currentWidget() is self.view

    def sync_theme(self, dark):
        self._dark = dark
        self.icon.setPixmap(navigation_icon("antigravity", dark).pixmap(30))
        if self.view:
            self.view.set_theme(dark)

    def enable(self):
        """Arm lazy startup for the desktop session, never for hidden preloaded tabs."""
        self._auto_start = True
        if self.isVisible():
            self.open_manager()

    def showEvent(self, event):
        super().showEvent(event)
        if self._auto_start:
            QTimer.singleShot(0, self, self._open_if_visible)

    def _open_if_visible(self):
        if self._auto_start and self.isVisible():
            self.open_manager()

    def open_manager(self):
        if self.worker is not None or self._stopping:
            return
        self._auto_start = False
        self._error = ""
        self.retry.hide()
        self.progress.show()
        self.title.setText("Gemini 反重力")
        self.status.setText("正在启动内置管理页…")
        self.state.setText("正在启动")
        self.stop_button.setEnabled(True)
        self.controls.show()
        self.worker = _ManagerWorker(self)
        self.worker.prepared.connect(self._prepared)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _create_view(self):
        from antigravity_webview import ManagerWebView

        return ManagerWebView()

    def _prepared(self, bundle: ManagerBundle, session: ServerSession):
        if (self._stopping or self.worker is None or self.worker.cancelled.is_set()
                or not self.worker.isRunning()):
            return
        self.status.setText("正在加载账号与代理…")
        try:
            self.view = self._create_view()
            self.view.setAccessibleName("反重力账号与代理")
            self.stack.addWidget(self.view)
            self.view.set_theme(self._dark)
            self.view.ready.connect(self._ready)
            self.view.failed.connect(self._failed)
            self.view.external_requested.connect(self._external_requested)
            self.view.open(session.url, bundle.loader, self.root / "manager-webview", session.password)
        except (OSError, RuntimeError, ValueError, ImportError):
            self._failed("内置管理页初始化失败，请检查 Microsoft Edge WebView2 运行时。")

    def _ready(self):
        if self.view is None or self._stopping or self.sender() is not self.view:
            return
        self.stack.setCurrentWidget(self.view)
        self.state.setText("本地运行中")

    def _external_requested(self, url):
        # Never open the dashboard, popups or links in an external window.
        if self.sender() is not self.view or self._stopping:
            return
        try:
            target = urlsplit(url)
        except ValueError:
            return
        if target.scheme != "https" or target.netloc.lower() != "accounts.google.com":
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Google 账号授权")
        dialog.setText("复制 Google 授权链接到浏览器，完成登录后回到这里。")
        copy = dialog.addButton("复制授权链接", QMessageBox.ButtonRole.AcceptRole)
        dialog.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        dialog.finished.connect(
            lambda _: QApplication.clipboard().setText(url) if dialog.clickedButton() is copy else None
        )
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open()

    def _close_view(self):
        self.stack.setCurrentWidget(self.placeholder)
        view, self.view = self.view, None
        if view:
            self.stack.removeWidget(view)
            view.shutdown()
            view.deleteLater()

    def _failed(self, message):
        if self.worker is None or self.worker.cancelled.is_set() or self._stopping:
            return
        self._error = message
        self.pause()

    def pause(self):
        self._auto_start = False
        self._close_view()
        self.controls.hide()
        if self.worker:
            self.status.setText("正在关闭本地服务…")
            self.worker.cancel()

    def _finished(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        self.controls.hide()
        self._close_view()
        if self._stopping:
            return
        error = self._error or (worker.error if not worker.cancelled.is_set() else "")
        self.title.setText("管理页暂时不可用" if error else "本地服务已停止")
        self.status.setText(error or "可在这里重新启动管理页和本地代理。")
        self.progress.hide()
        self.retry.setText("重试" if error else "启动服务")
        self.retry.show()

    def stop(self):
        self._stopping = True
        self.pause()
