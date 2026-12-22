"""Pro utilities in the desktop sidebar."""
from pathlib import Path

from PySide6.QtCore import Qt, QStandardPaths, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QComboBox, QApplication,
    QProgressBar, QPushButton, QVBoxLayout, QWidget,
)
from pro_tunnel import Tunnel
from pro_device import PROFILE, SERVICES, generate_pair, load_codes, stage_codes, validate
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
        super().__init__("端口映射", "首次打开此页时自动连接服务器，映射端口仅限本机访问。",
                         "我的设备", "连接", "断开")
        self.directory = directory
        self.first_visit = True
        self.restart = False
        self.editing = False
        self.ready = False
        self.service = QComboBox()
        self.service.addItem("SSH 命令行", "ssh")
        self.service.addItem("Docker 测试页", "docker")
        self.service.currentIndexChanged.connect(self.change_service)
        self.form.addRow("连接服务", self.service)
        self.device, self.code = QLineEdit(), QLineEdit()
        self.code.setEchoMode(QLineEdit.EchoMode.Password)
        self.reveal = QPushButton("显示")
        self.reveal.setCheckable(True)
        self.reveal.toggled.connect(self.toggle_code)
        self.random_buttons = []
        for i, (field, name) in enumerate(((self.device, "设备码"), (self.code, "验证码"))):
            field.setAccessibleName(name)
            field.setMaxLength(32)
            copy = QPushButton("复制")
            copy.setAccessibleName("复制" + name)
            copy.clicked.connect(lambda checked=False, widget=field: self.copy_value(widget))
            generate = QPushButton("重新生成")
            generate.setAccessibleName("重新生成" + name)
            generate.clicked.connect(lambda checked=False, index=i: self.regenerate(index))
            self.random_buttons.append(generate)
            controls = [field, generate, copy]
            if i == 1:
                controls.insert(1, self.reveal)
            self.form.addRow(name, row(*controls))
        self.edit = QPushButton("编辑")
        self.edit.clicked.connect(self.edit_or_save)
        self.cancel = QPushButton("取消")
        self.cancel.clicked.connect(self.restore_codes)
        options = row(self.edit, self.cancel)
        options.addStretch()
        self.form.addRow("", options)
        self.form.addRow(label("设备码和验证码与本机授权绑定。保存修改后，服务器会在重连时核验新码。"))
        self.hint = label("")
        self.hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.layout_box.insertWidget(self.layout_box.count() - 1, self.hint)
        self.update_hint()
        self.set_editing(False)
        self.status.setText("首次打开时自动连接")

    def showEvent(self, event):
        super().showEvent(event)
        if self.first_visit:
            self.first_visit = False
            if self.restore_codes():
                self.start()

    def hideEvent(self, event):
        self.reveal.setChecked(False)
        super().hideEvent(event)

    def restore_codes(self):
        try:
            device, code = load_codes(self.directory)["pair"]
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            self.status.setText("设备信息读取失败，已保留原文件。请检查 Windows 用户配置。")
            self.inputs.setEnabled(False)
            return False
        self.device.setText(device)
        self.code.setText(code)
        self.set_editing(False)
        if self.job and self.ready:
            self.status.setText(self.connection_text)
        return True

    def set_editing(self, enabled):
        self.editing = enabled
        for widget in (self.device, self.code):
            widget.setReadOnly(not enabled)
        for button in self.random_buttons:
            button.setVisible(enabled)
        self.reveal.setChecked(enabled)
        self.cancel.setVisible(enabled)
        self.edit.setText("保存并连接" if enabled else "编辑")
        self.service.setEnabled(not enabled)
        self.go.setEnabled(not enabled and not self.job)

    def toggle_code(self, visible):
        self.code.setEchoMode(QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password)
        self.reveal.setText("隐藏" if visible else "显示")

    def regenerate(self, index):
        (self.device, self.code)[index].setText(generate_pair()[index])
        if index:
            self.reveal.setChecked(True)

    def copy_value(self, widget):
        QApplication.clipboard().setText(widget.text())
        self.status.setText(widget.accessibleName() + "已复制。")

    def edit_or_save(self):
        if not self.editing:
            self.set_editing(True)
            self.device.setFocus()
            self.device.selectAll()
            return
        pair = [self.device.text().strip(), self.code.text().strip()]
        try:
            validate(pair)
            stage_codes(self.directory, pair)
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        except (OSError, RuntimeError, KeyError, TypeError):
            self.status.setText("本机加密保存失败，请重试。")
            return
        self.restore_codes()
        self.reconnect()

    def update_hint(self):
        service = self.service.currentData()
        local, _ = SERVICES[service]
        self.hint.setText(f"连接后在终端运行   ssh -p {local} 用户名@127.0.0.1"
                          if service == "ssh" else f"连接后在浏览器打开   http://127.0.0.1:{local}/")

    def change_service(self):
        self.update_hint()
        self.reconnect()

    def reconnect(self):
        if not self.job:
            self.start()
            return
        self.restart = True
        self.inputs.setEnabled(False)
        super().stop()

    def start(self):
        if self.job or self.editing or not self.restore_codes():
            return
        self.inputs.setEnabled(True)
        if not (self.directory / PROFILE).is_file():
            self.status.setText("设备码已保存在本机。此 Windows 用户尚未授权，请联系管理员。")
            return
        job = Tunnel(self.directory, self.service.currentData())
        job.connected.connect(self.online)
        self.begin(job, "正在连接服务器并核验设备…")

    def online(self, text):
        if self.job and not self.job.cancel.is_set():
            self.ready = True
            self.connection_text = text
            self.status.setText(text)
            self.inputs.setEnabled(True)

    def stop(self):
        self.restart = False
        super().stop()

    def done(self):
        super().done()
        self.ready = False
        self.go.setEnabled(not self.editing)
        if self.restart:
            self.restart = False
            self.start()
