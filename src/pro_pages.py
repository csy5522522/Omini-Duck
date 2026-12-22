"""Pro utilities in the desktop sidebar."""
from pathlib import Path
import re

from PySide6.QtCore import Qt, QStandardPaths, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QProgressBar, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)
from pro_tunnel import Tunnel
from pro_video import VideoJob


def label(text, style="muted"):
    widget = QLabel(text)
    widget.setObjectName(style)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    return widget


def row(*items):
    layout = QHBoxLayout()
    layout.setSpacing(10)
    for item in items:
        layout.addWidget(item)
    return layout


def port(default):
    control = QSpinBox()
    control.setRange(1, 65535)
    control.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
    control.setValue(default)
    control.setMinimumWidth(100)
    return control


class ToolPage(QWidget):
    def __init__(self, title, subtitle, group, action, stop):
        super().__init__()
        self.job = None
        self.layout_box = QVBoxLayout(self)
        box = self.layout_box
        box.setContentsMargins(28, 26, 28, 24)
        box.setSpacing(12)
        box.addWidget(label(title, "pageTitle"))
        box.addWidget(label(subtitle, "pageSubtitle"))
        box.addSpacing(6)
        self.inputs = QGroupBox(group)
        self.form = QFormLayout(self.inputs)
        self.form.setVerticalSpacing(14)
        self.form.setHorizontalSpacing(18)
        box.addWidget(self.inputs)
        self.go, self.stop_button = QPushButton(action), QPushButton(stop)
        self.go.setObjectName("primary")
        self.stop_button.setEnabled(False)
        self.go.clicked.connect(self.start)
        self.stop_button.clicked.connect(self.stop)
        self.actions = row(self.go, self.stop_button)
        self.actions.addStretch()
        box.addLayout(self.actions)
        self.status = label("")
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.status)
        box.addStretch()

    def begin(self, job, message):
        self.status.setText(message)
        self.inputs.setEnabled(False)
        self.go.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.job = job
        job.finished.connect(self.done)
        job.start()

    def done(self):
        self.status.setText(self.job.result)
        self.job.deleteLater()
        self.job = None
        self.inputs.setEnabled(True)
        self.go.setEnabled(True)
        self.stop_button.setEnabled(False)

    def stop(self):
        if self.job:
            self.status.setText("正在停止…")
            self.stop_button.setEnabled(False)
            self.job.stop()


class VideoPage(ToolPage):
    def __init__(self):
        super().__init__("短视频下载", "粘贴抖音或哔哩哔哩的单条视频分享链接，保存到这台电脑。",
                         "视频与保存位置", "开始下载", "取消")
        self.link = QLineEdit()
        self.link.setPlaceholderText("粘贴分享文字、视频网址或短链接")
        self.link.returnPressed.connect(self.start)
        self.form.addRow("视频链接", self.link)
        downloads = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        self.folder = QLineEdit(str(Path(downloads or Path.home()) / "Omini Duck Pro"))
        browse = QPushButton("选择目录")
        browse.clicked.connect(self.choose_folder)
        self.form.addRow("保存到", row(self.folder, browse))
        self.cookies = QLineEdit()
        self.cookies.setPlaceholderText("可选，仅在平台要求登录时选择本站 cookies.txt")
        choose = QPushButton("选择文件")
        choose.clicked.connect(self.choose_file)
        self.form.addRow("Cookie", row(self.cookies, choose))
        self.form.addRow(label("请只保存有权下载的视频。抖音公开分享视频保留水印，登录信息仅在本机处理。"))
        open_dir = QPushButton("打开目录")
        open_dir.clicked.connect(self.open_folder)
        self.actions.addWidget(open_dir)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.layout_box.insertWidget(self.layout_box.count() - 2, self.bar)
        self.status.setText("等待视频链接")

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择保存目录", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def choose_file(self):
        file, _ = QFileDialog.getOpenFileName(self, "选择本站 Cookie 文件", "", "Netscape Cookie (*.txt)")
        if file:
            self.cookies.setText(file)

    def open_folder(self):
        folder = Path(self.folder.text().strip())
        if not folder.is_absolute() or not folder.is_dir():
            self.status.setText("目录尚未创建，首次下载时会自动创建。")
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def start(self):
        folder = Path(self.folder.text().strip())
        if self.job:
            return
        if not folder.is_absolute() or not self.link.text().strip():
            self.status.setText("请输入视频链接并选择完整的保存路径。")
            return
        self.bar.setValue(0)
        job = VideoJob(self.link.text(), folder, self.cookies.text().strip())
        job.progress.connect(self.bar.setValue)
        job.status.connect(self.status.setText)
        self.begin(job, "正在解析链接…")


class TunnelPage(ToolPage):
    def __init__(self, directory):
        super().__init__("端口映射", "通过 SSH 从本机访问服务器上的命令行或 Docker 服务。",
                         "SSH 连接", "连接映射", "断开")
        self.directory = directory
        self.host, self.ssh_port = QLineEdit(), port(22)
        self.host.setPlaceholderText("服务器 IPv4 地址或域名")
        self.form.addRow("服务器", row(self.host, QLabel("SSH 端口"), self.ssh_port))
        self.user, self.password = QLineEdit(), QLineEdit()
        self.user.setPlaceholderText("SSH 用户名")
        self.password.setPlaceholderText("仅用于本次连接")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.form.addRow("用户名", self.user)
        self.form.addRow("密码", self.password)
        self.local, self.target = port(2222), port(22)
        self.form.addRow("本机端口", row(self.local, QLabel("  →  服务器端口"), self.target))
        self.form.addRow(label("只监听本机 127.0.0.1。连接 Docker 时，请填容器发布到服务器的端口。"))
        self.hint = label("")
        self.form.addRow(self.hint)
        for spin in (self.local, self.target):
            spin.valueChanged.connect(self.update_hint)
        self.update_hint()
        self.status.setText("未连接 · 退出程序会断开映射")

    def update_hint(self):
        local = self.local.value()
        self.hint.setText(f"连接后在终端运行   ssh -p {local} 用户名@127.0.0.1"
                          if self.target.value() == 22 else f"连接后访问   127.0.0.1:{local}")

    def trust(self, details):
        if not self.job or self.job.cancel.is_set():
            return
        answer = QMessageBox.question(self, "核对 SSH 主机密钥", f"请与服务器管理员核对指纹。\n\n{details}\n\n信任并继续连接？",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if self.job:
            if answer == QMessageBox.StandardButton.Yes:
                self.job.confirmed.set()
            else:
                self.stop()

    def start(self):
        host, user = self.host.text().strip(), self.user.text().strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", host) or not user or not self.password.text():
            self.status.setText("请填写服务器地址、用户名和密码。地址无需添加协议或端口。")
            return
        job = Tunnel(host, self.ssh_port.value(), user, self.password.text(),
                     self.local.value(), self.target.value(), self.directory)
        self.password.clear()
        job.confirm.connect(self.trust)
        job.connected.connect(self.status.setText)
        self.begin(job, "正在连接并检查目标端口…")
