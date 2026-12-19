"""On-demand desktop integration with Antigravity Tools."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from antigravity_runtime import DOWNLOAD_SIZE, VERSION, ensure_runtime, runtime_path
from antigravity_window import (
    ManagerWindowHost,
    find_main_window,
    find_runtime_window,
    request_close,
)

_RELEASE = f"https://github.com/lbjlaq/Antigravity-Manager/releases/tag/v{VERSION}"


class _PrepareManager(QThread):
    progress = Signal(str)

    def __init__(self, root: Path, parent):
        super().__init__(parent)
        self.root = root
        self.executable: Path | None = None
        self.error = ""

    def run(self):
        try:
            self.executable = ensure_runtime(self.root, self.progress.emit, self.isInterruptionRequested)
        except (OSError, ValueError, RuntimeError) as error:
            self.error = str(error)


def _label(text, style="muted"):
    label = QLabel(text)
    label.setObjectName(style)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class AntigravityManagerPanel(QWidget):
    """Only an explicit click downloads or starts the native manager."""

    embedded_changed = Signal()

    def __init__(self, root: Path, parent=None):
        super().__init__(parent)
        self.root = root
        self.worker: _PrepareManager | None = None
        self._process = None
        self._stopping = False
        self._cancelled = False
        self._attached = None
        self._deadline = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._check_window)
        self.stack = QStackedLayout(self)
        self.stack.setContentsMargins(1, 1, 1, 1)
        self.intro = self._build_intro()
        self.stack.addWidget(self.intro)
        self.host = ManagerWindowHost()
        self.host.setAccessibleName("Antigravity Tools 管理界面")
        self.stack.addWidget(self.host)
        self.detach_button = QPushButton("独立窗口", self)
        self.detach_button.setToolTip("把管理器移到独立窗口，保留当前页面和服务")
        self.detach_button.clicked.connect(self.detach)
        self.detach_button.hide()
        self._idle()

    def _build_intro(self):
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(16)

        heading = QHBoxLayout()
        heading.addWidget(_label(f"Antigravity Tools  v{VERSION}", "sectionTitle"), 1)
        source = QPushButton("查看源项目")
        source.setToolTip(_RELEASE)
        source.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(_RELEASE)))
        heading.addWidget(source)
        layout.addLayout(heading)

        overview = QFrame()
        overview.setObjectName("metricCard")
        grid = QGridLayout(overview)
        grid.setContentsMargins(18, 16, 18, 16)
        grid.setHorizontalSpacing(24)
        grid.setVerticalSpacing(14)
        grid.setColumnStretch(1, 1)
        for row, (title, detail) in enumerate((
            ("账号管理", "在仪表盘查看额度，添加或切换账号。"),
            ("API 反代", "配置模型路由、中转站和用户 Token。"),
            ("流量日志", "查看请求记录和 Token 统计，管理 IP 访问规则。"),
        )):
            grid.addWidget(QLabel(title), row, 0)
            grid.addWidget(_label(detail), row, 1)
        layout.addWidget(overview)

        actions = QHBoxLayout()
        self.open_button = QPushButton()
        self.open_button.setObjectName("primary")
        self.open_button.clicked.connect(self.open_manager)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.clicked.connect(self._cancel)
        actions.addWidget(self.open_button)
        actions.addWidget(self.cancel_button)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = _label("")
        self.status.setAccessibleName("管理器状态")
        layout.addWidget(self.status)
        layout.addStretch()
        layout.addWidget(_label(
            "管理器沿用 Antigravity Tools 的账号与设置。退出工具箱后，管理器可在系统托盘继续运行。"
            "如需完全退出，请右键它的托盘图标。"
        ))
        scroll.setWidget(body)
        return scroll

    @property
    def embedded(self):
        return self._attached is not None

    def _idle(self, message=""):
        self._timer.stop()
        self._attached = None
        self.stack.setCurrentWidget(self.intro)
        self.detach_button.hide()
        cached = runtime_path(self.root).is_file()
        self.open_button.setText("打开管理器" if cached else "下载并打开管理器")
        self.open_button.setEnabled(True)
        self.cancel_button.hide()
        self.status.setText(message or (
            "将在当前标签页打开管理器，启动前会校验本地文件。" if cached else
            f"首次使用需从 GitHub 下载约 {DOWNLOAD_SIZE / 1024**2:.0f} MB，校验后在当前标签页打开。"
        ))
        self.embedded_changed.emit()

    def open_manager(self):
        if self._stopping or self.worker or self._timer.isActive():
            return
        self._cancelled = False
        self.open_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.cancel_button.show()
        self.status.setText("正在准备管理器…")
        self.worker = _PrepareManager(self.root, self)
        self.worker.progress.connect(self._progress)
        self.worker.finished.connect(self._prepared)
        self.worker.start()

    def _progress(self, message):
        if not self._cancelled and not self._stopping:
            self.status.setText(message)

    def _cancel(self):
        if self.worker:
            self._cancelled = True
            self.worker.requestInterruption()
            self.cancel_button.setEnabled(False)
            self.status.setText("正在取消…")

    def _prepared(self):
        worker, self.worker = self.worker, None
        worker.deleteLater()
        if self._stopping:
            return
        if self._cancelled:
            self._idle("已取消，点击按钮可重试。")
            return
        self.cancel_button.hide()
        executable = worker.executable
        if not executable:
            self._idle(worker.error or "准备管理器失败，请重试。")
            return
        existing = find_runtime_window(executable)
        if existing:
            self._embed(*existing)
            return
        self.status.setText("正在启动 Antigravity Tools…")
        try:
            self._process = subprocess.Popen(
                [str(executable)], cwd=executable.parent,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as error:
            self._idle(f"启动失败，请检查 WebView2 运行时。{error}")
            return
        self._deadline = time.monotonic() + 20
        self._timer.start(100)

    def _check_window(self):
        if self.embedded:
            if not self.host.is_attached():
                self._idle("管理器窗口已关闭。可重新打开或从系统托盘恢复。")
            return
        if self._process.poll() is not None:
            # A second invocation may have signalled the single-instance tray app.
            existing = find_runtime_window(runtime_path(self.root))
            if existing:
                self._embed(*existing)
            elif self._process.returncode:
                self._idle(f"管理器启动失败（退出码 {self._process.returncode}）。请检查 WebView2 运行时。")
            else:
                self._idle("请查看已打开的 Antigravity Tools。要嵌入此页，请先从托盘退出其他版本，再重试。")
            return
        # Attaching before Tauri restores its window state can undo SetParent.
        hwnd = find_main_window(self._process.pid, visible_only=True)
        if hwnd:
            self._embed(hwnd, self._process.pid)
        elif time.monotonic() >= self._deadline:
            self._idle("等待主窗口超时。请检查 Antigravity Tools 托盘或独立窗口，再重试。")

    def _embed(self, hwnd, pid):
        self.stack.setCurrentWidget(self.host)
        try:
            self.host.attach(hwnd, pid)
        except OSError as error:
            self._idle(f"嵌入失败，可在独立窗口中继续使用。{error}")
            return
        self._attached = hwnd, pid
        self._timer.start(1000)
        self.detach_button.show()
        self.embedded_changed.emit()

    def detach(self):
        try:
            self.host.detach()
        except OSError as error:
            self.detach_button.setToolTip(f"分离失败，请重试。{error}")
            return
        self._idle("管理器已在独立窗口中打开。点击「打开管理器」可移回此页。")

    def stop(self):
        self._stopping = True
        self._timer.stop()
        if self.worker:
            self.worker.requestInterruption()
        if self._attached:
            hwnd, pid = self._attached
            attached = self.host.is_attached()
            self.detach()
            if attached and not self.embedded:
                request_close(hwnd, pid)
