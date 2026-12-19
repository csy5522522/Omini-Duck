"""On-demand desktop integration with Antigravity Tools."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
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
from desktop_theme import navigation_icon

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


class _ManagerBanner(QWidget):
    """Keep the vector illustration in the space to the right of the controls."""

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(bounds, 16, 16)
        painter.setClipPath(path)
        background = QLinearGradient(bounds.topLeft(), bounds.bottomRight())
        background.setColorAt(0, QColor("#142138"))
        background.setColorAt(0.58, QColor("#192D4D"))
        background.setColorAt(1, QColor("#0D4155"))
        painter.fillRect(bounds, background)

        width = self.width()
        if width < 490:
            return
        size = min(self.height(), width * .31, 268)
        painter.translate(width - size * .77, self.height() / 2)
        painter.scale(size / 220, size / 220)
        glow = QRadialGradient(0, 0, 180)
        glow.setColorAt(0, QColor(55, 186, 228, 130))
        glow.setColorAt(1, QColor(67, 139, 245, 0))
        painter.fillRect(QRectF(-180, -180, 360, 360), glow)
        painter.rotate(-24)
        for radius, height in ((106, 45), (151, 70), (204, 98)):
            painter.setPen(QPen(QColor(135, 226, 245, 68), 1))
            painter.drawEllipse(QPointF(), radius, height)
        painter.setPen(Qt.PenStyle.NoPen)
        for x, y, r, color in ((-151, 0, 4, "#FFCB74"), (0, -70, 3, "#7EE6EE"),
                               (91, 56, 3, "#F3F9FF"), (-49, 95, 2, "#7EE6EE")):
            painter.setBrush(QColor(color))
            painter.drawEllipse(QPointF(x, y), r, r)
        painter.rotate(38)
        tip, left, right = QPointF(0, -69), QPointF(-65, 56), QPointF(65, 56)
        ridge, base = QPointF(0, 6), QPointF(0, 28)
        for points, start, end in (
            ([tip, left, ridge], "#FFFFFF", "#82EEE6"),
            ([tip, right, ridge], "#ACF9FD", "#4799FE"),
            ([ridge, left, base], "#2D91B6", "#174A82"),
            ([ridge, right, base], "#3286DF", "#203E98"),
        ):
            shade = QLinearGradient(points[0], points[1])
            shade.setColorAt(0, QColor(start))
            shade.setColorAt(1, QColor(end))
            painter.setBrush(shade)
            painter.drawPolygon(QPolygonF(points))


class AntigravityManagerPanel(QWidget):
    """Only an explicit click downloads or starts the native manager."""

    embedded_changed = Signal()
    launch_requested = Signal()
    stats_requested = Signal()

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
        self.sync_theme(False)
        self._idle()

    def _build_intro(self):
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 16, 0, 0)
        layout.setSpacing(14)

        banner = _ManagerBanner()
        banner.setMinimumHeight(214)
        banner_layout = QHBoxLayout(banner)
        banner_layout.setContentsMargins(26, 22, 18, 22)
        controls = QVBoxLayout()
        controls.setSpacing(10)
        heading = QHBoxLayout()
        heading.addWidget(_label("Antigravity Tools", "managerTitle"))
        heading.addWidget(_label(f"v{VERSION}", "managerVersion"), 0, Qt.AlignmentFlag.AlignVCenter)
        heading.addStretch()
        controls.addLayout(heading)
        controls.addWidget(_label("切换账号、查询模型额度，配置 API 反代和流量日志。", "managerDescription"))
        controls.addSpacing(5)
        actions = QHBoxLayout()
        self.open_button = QPushButton()
        self.open_button.setObjectName("primary")
        self.open_button.setMinimumHeight(40)
        self.open_button.clicked.connect(self.open_manager)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.clicked.connect(self._cancel)
        actions.addWidget(self.open_button)
        actions.addWidget(self.cancel_button)
        actions.addStretch()
        controls.addLayout(actions)
        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("managerProgress")
        self.progress_bar.setAccessibleName("下载进度")
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        controls.addWidget(self.progress_bar)
        self.status = _label("", "managerStatus")
        self.status.setAccessibleName("管理器状态")
        controls.addWidget(self.status)
        banner_layout.addLayout(controls, 3)
        banner_layout.addStretch(2)
        layout.addWidget(banner)

        self.launch_button = QPushButton("启动配置")
        self.launch_button.clicked.connect(self.launch_requested)
        self.stats_button = QPushButton("查看统计")
        self.stats_button.clicked.connect(self.stats_requested)
        self.shortcut_icons = {}
        for key, title, note, button in (
            ("antigravity", "Antigravity 客户端", "检测程序路径，设置网络和启动参数。", self.launch_button),
            ("usage", "本地 Token 用量", "查看每日消耗、活跃热力图和使用明细。", self.stats_button),
        ):
            card = QFrame()
            card.setObjectName("metricCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(18, 15, 18, 15)
            row.setSpacing(14)
            icon = QLabel()
            icon.setObjectName("shortcutIcon")
            icon.setFixedSize(40, 40)
            icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.shortcut_icons[key] = icon
            row.addWidget(icon)
            text = QVBoxLayout()
            text.setSpacing(4)
            text.addWidget(_label(title, "shortcutTitle"))
            text.addWidget(_label(note))
            row.addLayout(text, 1)
            row.addWidget(button)
            layout.addWidget(card)
        footer = QHBoxLayout()
        footer.setContentsMargins(2, 2, 2, 0)
        footer.addWidget(_label(
            "沿用管理器原有的账号和设置。关闭工具箱后，可从系统托盘退出管理器。"
        ), 1)
        self.source = QPushButton("查看源项目")
        self.source.setToolTip(_RELEASE)
        self.source.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(_RELEASE)))
        footer.addWidget(self.source)
        layout.addLayout(footer)
        layout.addStretch()
        scroll.setWidget(body)
        return scroll

    def sync_theme(self, dark):
        for key, label in self.shortcut_icons.items():
            label.setPixmap(navigation_icon(key, dark).pixmap(QSize(22, 22), self.devicePixelRatioF()))
        for button in (self.source, self.detach_button):
            button.setIcon(navigation_icon("external_link", dark))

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
        self.open_button.setIcon(navigation_icon("play" if cached else "download", False))
        self.open_button.setEnabled(True)
        self.cancel_button.hide()
        self.progress_bar.hide()
        self.status.setText(message or (
            "本地组件已就绪，校验后在此页打开。" if cached else
            f"首次从 GitHub 下载约 {DOWNLOAD_SIZE / 1024**2:.0f} MB，自动校验后在此页打开。"
        ))
        self.embedded_changed.emit()

    def open_manager(self):
        if self._stopping or self.worker or self._timer.isActive():
            return
        self._cancelled = False
        self.open_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.cancel_button.show()
        self.progress_bar.setRange(0, 0)
        self.progress_bar.show()
        self.status.setText("正在准备管理器…")
        self.worker = _PrepareManager(self.root, self)
        self.worker.progress.connect(self._progress)
        self.worker.finished.connect(self._prepared)
        self.worker.start()

    def _progress(self, message):
        if not self._cancelled and not self._stopping:
            percent = message.rsplit("·", 1)[-1].strip().removesuffix("%")
            if message.endswith("%") and percent.isdecimal():
                self.progress_bar.setRange(0, 100)
                self.progress_bar.setValue(int(percent))
            else:
                self.progress_bar.setRange(0, 0)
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
        self.progress_bar.setRange(0, 0)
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
