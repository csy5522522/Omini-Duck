"""Native pages for paired folder sync and remote assistance."""
from __future__ import annotations

from pathlib import Path
from threading import Event

from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFormLayout, QFrame, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from folder_pairing import FolderPairingService
from remote_desktop import RemoteDesktop, RemoteDesktopSettings
from ui_layout import FlowLayout


def _button(text, action):
    button = QPushButton(text)
    button.clicked.connect(action)
    return button


def _note(text=""):
    label = QLabel(text)
    label.setObjectName("muted")
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


class _DeviceWorker(QThread):
    completed = Signal(object)
    failed = Signal(str)
    progress = Signal(str)

    def __init__(self, action, on_success, parent):
        super().__init__(parent)
        self.action = action
        self.on_success = on_success
        self.done = Event()

    def run(self):
        try:
            self.completed.emit(self.action(self))
        except (OSError, RuntimeError, ValueError) as error:
            self.failed.emit(str(error))
        finally:
            self.done.set()


class _DevicePage(QWidget):
    def __init__(self, title, subtitle, parent):
        super().__init__(parent)
        self._worker = None
        self._shutdown_worker = None
        self._closing = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 22, 28, 20)
        layout.setSpacing(16)
        header = QFrame()
        header.setObjectName("pageHeader")
        heading = QVBoxLayout(header)
        heading.setContentsMargins(22, 15, 22, 15)
        heading.setSpacing(5)
        title_label = QLabel(title)
        title_label.setObjectName("pageTitle")
        subtitle_label = _note(subtitle)
        subtitle_label.setObjectName("pageSubtitle")
        heading.addWidget(title_label)
        heading.addWidget(subtitle_label)
        layout.addWidget(header)

        content = QWidget()
        self.sections = QVBoxLayout(content)
        self.sections.setContentsMargins(0, 2, 4, 2)
        self.sections.setSpacing(12)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)
        self.status = _note()
        self.status.setAccessibleName("操作状态")
        layout.addWidget(self.status)

    def _run(self, action, on_success, message=""):
        if self._closing or self._worker is not None:
            return False
        worker = _DeviceWorker(action, on_success, self)
        self._worker = worker
        worker.completed.connect(self._operation_completed)
        worker.failed.connect(self._operation_failed)
        worker.progress.connect(self._show_progress)
        worker.finished.connect(self._operation_finished)
        if message:
            self.status.setText(message)
        self._update_buttons()
        worker.start()
        return True

    def _operation_completed(self, result):
        worker = self.sender()
        if worker is self._worker and not self._closing:
            worker.on_success(result)

    def _operation_failed(self, message):
        if not self._closing:
            self.status.setText(message)

    def _show_progress(self, message):
        if not self._closing:
            self.status.setText(message)

    def _operation_finished(self):
        worker = self.sender()
        if self._worker is worker:
            self._worker = None
            if not self._closing:
                self._update_buttons()
        worker.deleteLater()

    def active_workers(self) -> tuple[QThread, ...]:
        return tuple(worker for worker in (self._worker, self._shutdown_worker) if worker is not None)

    def stop(self) -> None:
        self._closing = True
        if self._worker is not None:
            self._worker.requestInterruption()


_FOLDER_STATES = {
    "up-to-date": "已同步", "peer-offline": "等待对方上线", "unshared": "尚未共享到对方",
    "waiting-send": "同步中 · 待发送", "waiting-receive": "同步中 · 待接收", "syncing": "同步中",
    "paused": "已暂停", "scanning": "正在扫描", "sync-waiting": "等待同步", "sync-preparing": "准备同步",
    "idle": "等待确认", "unconfirmed": "等待确认", "error": "同步异常", "unknown": "状态未知",
}


class SyncthingPage(_DevicePage):
    def __init__(self, data_dir: Path, parent=None):
        super().__init__("文件夹", "与已配对的设备同步指定文件夹。", parent)
        self.service = FolderPairingService(data_dir / "folder-sync")
        self._running = False
        self._starting = False
        self._cancel_start = False
        self._owns_service = False
        self._poll = QTimer(self)
        self._poll.setInterval(3500)
        self._poll.timeout.connect(self._poll_status)

        service_box = QGroupBox("本机同步")
        self.service_form = QFormLayout(service_box)
        self.service_status = _note("尚未启用同步。首次启用时会按需准备 Syncthing。")
        self.service_form.addRow(self.service_status)
        self.local_id = QLineEdit()
        self.local_id.setReadOnly(True)
        self.local_id.setPlaceholderText("启动同步后显示")
        self.copy_button = _button("复制 ID", self._copy_id)
        self.device_id_row = QWidget()
        id_row = QHBoxLayout(self.device_id_row)
        id_row.setContentsMargins(0, 0, 0, 0)
        id_row.addWidget(self.local_id, 1)
        id_row.addWidget(self.copy_button)
        self.service_form.addRow("本机 ID", self.device_id_row)
        actions = FlowLayout(spacing=8)
        self.start_button = _button("启用同步", self.start_sync)
        self.start_button.setObjectName("primary")
        self.stop_button = _button("停止同步", self.stop_sync)
        self.refresh_button = _button("刷新状态", self.refresh_status)
        for button in (self.start_button, self.stop_button, self.refresh_button):
            actions.addWidget(button)
        self.service_form.addRow(actions)
        self.background_note = _note("关闭窗口时可在托盘继续同步。彻底退出会暂停同步，下次打开工具箱时自动恢复。")
        self.service_form.addRow(self.background_note)
        self.sections.addWidget(service_box)

        self.share_box = QGroupBox("共享文件夹")
        form = QFormLayout(self.share_box)
        self.peer_id = QLineEdit()
        self.peer_id.setPlaceholderText("粘贴对方的 Syncthing 设备 ID")
        self.folder_id = QLineEdit()
        self.folder_id.setPlaceholderText("两台设备使用相同的标识")
        self.folder_path = QLineEdit()
        self.folder_path.setReadOnly(True)
        self.folder_path.setPlaceholderText("选择要同步的本机目录")
        self.choose_button = _button("选择目录", self.choose_folder)
        path_row = QHBoxLayout()
        path_row.addWidget(self.folder_path, 1)
        path_row.addWidget(self.choose_button)
        form.addRow("对方 ID", self.peer_id)
        form.addRow("共享标识", self.folder_id)
        form.addRow("本机目录", path_row)
        share_actions = FlowLayout(spacing=8)
        self.share_button = _button("共享文件夹", self.share_folder)
        self.share_button.setObjectName("primary")
        self.add_peer_button = _button("仅添加设备", self.add_peer)
        share_actions.addWidget(self.share_button)
        share_actions.addWidget(self.add_peer_button)
        form.addRow(share_actions)
        form.addRow(_note("请在对方设备上确认配对与共享。同步会传递文件修改和删除。"))

        self.pending_box = QGroupBox("待确认")
        pending_layout = QVBoxLayout(self.pending_box)
        self.pending = QListWidget()
        self.pending.setAccessibleName("待确认的设备与文件夹")
        self.pending.setMaximumHeight(100)
        pending_layout.addWidget(self.pending)
        self.accept_button = _button("接受选中项", self.accept_selected)
        pending_layout.addWidget(self.accept_button, alignment=Qt.AlignmentFlag.AlignLeft)

        self.folders_box = QGroupBox("共享文件夹")
        folders_layout = QVBoxLayout(self.folders_box)
        self.empty_folders = _note("尚未添加共享文件夹。")
        folders_layout.addWidget(self.empty_folders)
        self.folders = QListWidget()
        self.folders.setAccessibleName("同步中的文件夹")
        self.folders.setMaximumHeight(150)
        folders_layout.addWidget(self.folders)
        self.folder_action_row = QWidget()
        folder_actions = FlowLayout(self.folder_action_row, spacing=8)
        self.pause_button = _button("暂停", self.toggle_selected)
        self.scan_button = _button("重新扫描", self.scan_selected)
        self.remove_button = _button("解除共享", self.remove_selected)
        for button in (self.pause_button, self.scan_button, self.remove_button):
            folder_actions.addWidget(button)
        folders_layout.addWidget(self.folder_action_row)
        self.sections.addWidget(self.folders_box)
        self.sections.addWidget(self.pending_box)
        self.share_toggle = QPushButton("添加共享文件夹")
        self.share_toggle.setObjectName("primary")
        self.share_toggle.setCheckable(True)
        self.share_toggle.toggled.connect(self._update_buttons)
        self.sections.addWidget(self.share_toggle, alignment=Qt.AlignmentFlag.AlignLeft)
        self.sections.addWidget(self.share_box)
        self.sections.addStretch()

        for field in (self.peer_id, self.folder_id, self.folder_path):
            field.textChanged.connect(self._update_buttons)
        for item_list in (self.pending, self.folders):
            item_list.itemSelectionChanged.connect(self._update_buttons)
        self._update_buttons()

    def showEvent(self, event):
        super().showEvent(event)
        if self._running and not self._closing:
            self._poll.start()

    def hideEvent(self, event):
        self._poll.stop()
        super().hideEvent(event)

    def _update_buttons(self):
        idle = not self._closing and self._worker is None
        available = idle and self._running
        self.start_button.setVisible(not self._running and not self._starting)
        self.start_button.setEnabled(idle and not self._running)
        self.stop_button.setText("取消启动" if self._starting else "停止同步")
        self.stop_button.setVisible(self._running or self._starting)
        self.stop_button.setEnabled(available or (self._starting and not self._closing))
        self.refresh_button.setVisible(self._running)
        self.refresh_button.setEnabled(idle)
        self.service_form.setRowVisible(self.device_id_row, self._running)
        self.background_note.setVisible(self._running)
        self.copy_button.setEnabled(bool(self.local_id.text()))
        self.folders_box.setVisible(self._running)
        self.empty_folders.setVisible(self.folders.count() == 0)
        self.folders.setVisible(self.folders.count() != 0)
        self.pending_box.setVisible(self._running and self.pending.count() > 0)
        self.share_toggle.setVisible(self._running)
        expanded = self.share_toggle.isChecked()
        self.share_toggle.setText("收起配对表单" if expanded else "添加共享文件夹")
        self.share_box.setVisible(self._running and expanded)
        has_peer = bool(self.peer_id.text().strip())
        self.add_peer_button.setEnabled(available and has_peer)
        self.share_button.setEnabled(available and has_peer and bool(self.folder_id.text().strip())
                                     and bool(self.folder_path.text()))
        self.accept_button.setEnabled(available and self.pending.currentItem() is not None)
        folder = self._selected_folder()
        paused = bool(folder and folder.get("paused"))
        self.folder_action_row.setVisible(folder is not None)
        self.pause_button.setText("继续" if paused else "暂停")
        self.pause_button.setEnabled(available and folder is not None)
        self.scan_button.setEnabled(available and folder is not None and not paused)
        self.remove_button.setEnabled(available and folder is not None)

    def _operation_finished(self):
        cancel_start = self._cancel_start
        self._cancel_start = False
        self._starting = False
        super()._operation_finished()
        if cancel_start and not self._closing:
            self._stop_requested()

    def _apply_snapshot(self, snapshot):
        role = Qt.ItemDataRole.UserRole
        folder = self._selected_folder()
        selected_id = folder.get("id") if folder else None
        pending = self.pending.currentItem()
        pending_data = pending.data(role) if pending else None
        self._running = bool(snapshot["running"])
        self.local_id.setText(snapshot.get("device_id", ""))
        devices = snapshot.get("devices", [])
        connected = sum(bool(device.get("connected")) for device in devices)
        state_text = f"同步运行中 · {connected}/{len(devices)} 台设备已连接" if self._running else "同步未运行。"
        self.service_status.setText(state_text)
        if self._running and self.isVisible():
            self._poll.start()
        elif not self._running:
            self._poll.stop()
        self.folders.clear()
        for row in snapshot.get("folders", []):
            identifier = row["id"]
            state = _FOLDER_STATES.get(row.get("state"), row.get("state") or "状态未知")
            message = f"{row.get('label') or identifier} · {state}"
            if row.get("error"):
                message += f" · {row['error']}"
            item = QListWidgetItem(message, self.folders)
            item.setData(role, row)
            item.setToolTip(f"{identifier}\n{row.get('path', '')}\n{message}")
            if identifier == selected_id:
                self.folders.setCurrentItem(item)
        self.pending.clear()
        for invitation in snapshot.get("pending_devices", []):
            self._append_invitation("device", invitation, pending_data)
        for invitation in snapshot.get("pending", []):
            self._append_invitation("folder", invitation, pending_data)
        self._update_buttons()

    def _append_invitation(self, kind, details, selected):
        role = Qt.ItemDataRole.UserRole
        device_id = details["device_id"]
        name = details.get("name") or device_id
        label = f"设备 · {name}" if kind == "device" else f"文件夹 · {details.get('label') or details['folder_id']}"
        item = QListWidgetItem(label, self.pending)
        data = (kind, details)
        item.setData(role, data)
        item.setToolTip(device_id)
        if selected == data:
            self.pending.setCurrentItem(item)

    def _selected_folder(self):
        item = self.folders.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _copy_id(self):
        QApplication.clipboard().setText(self.local_id.text())
        self.status.setText("已复制本机设备 ID。")

    def start_sync(self):
        if self._worker is not None or self._closing or self._running:
            return
        self._starting = True
        self._owns_service = True

        def started(snapshot):
            if self._cancel_start:
                return
            self._apply_snapshot(snapshot)
            self.status.setText("同步已启动。可复制本机 ID 进行配对。")

        self._run(lambda worker: self.service.start(progress=worker.progress.emit,
                                                    cancelled=worker.isInterruptionRequested),
                  started, "正在准备同步服务…")

    @property
    def wants_background(self) -> bool:
        return self._running or self._starting

    def resume_if_requested(self):
        if self._closing or self._worker is not None or self._running:
            return
        try:
            if self.service.auto_start_requested():
                self.start_sync()
        except (OSError, RuntimeError, ValueError) as error:
            self.status.setText(str(error))

    def _poll_status(self):
        self._run(lambda _: self.service.status(), self._apply_snapshot)

    def refresh_status(self):
        self._mutate("正在读取同步状态…", "已刷新同步状态。", lambda: None)

    def _mutate(self, pending_text, done_text, action):
        def perform(_):
            action()
            return self.service.status()

        def updated(snapshot):
            self._apply_snapshot(snapshot)
            self.status.setText(done_text)

        self._run(perform, updated, pending_text)

    def stop_sync(self):
        if self._starting and self._worker is not None:
            self._cancel_start = True
            self._worker.requestInterruption()
            self.status.setText("正在取消启动…")
        elif self._running:
            self._stop_requested()

    def _stop_requested(self):
        self._mutate("正在停止同步…", "同步已停止。", lambda: self.service.stop(remember=True))

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "选择要同步的本机目录", self.folder_path.text())
        if folder:
            self.folder_path.setText(folder)

    def add_peer(self):
        device = self.peer_id.text().strip()
        self._mutate("正在添加设备…", "设备已添加，等待对方确认。", lambda: self.service.add_device(device))

    def share_folder(self):
        device, identifier = self.peer_id.text().strip(), self.folder_id.text().strip()
        path = Path(self.folder_path.text())
        self._mutate("正在保存共享…", "共享已保存，等待对方确认。", lambda: self.service.pair(device, path, identifier))

    def accept_selected(self):
        item = self.pending.currentItem()
        if item is None:
            return
        kind, invitation = item.data(Qt.ItemDataRole.UserRole)
        device = invitation["device_id"]
        if kind == "device":
            name = invitation.get("name", "")
            self._mutate("正在接受设备…", "设备已添加。", lambda: self.service.add_device(device, name=name))
            return
        folder = QFileDialog.getExistingDirectory(self, "选择接收文件的本机目录")
        if folder:
            identifier = invitation["folder_id"]
            label = invitation.get("label", "")
            self._mutate("正在接受共享…", "共享已接受。",
                         lambda: self.service.accept_folder(device, identifier, Path(folder), label=label))

    def toggle_selected(self):
        if (folder := self._selected_folder()) is not None:
            paused = not folder.get("paused", False)
            self._mutate("正在更新共享…", "已暂停同步。" if paused else "已继续同步。",
                         lambda: self.service.set_folder_paused(folder["id"], paused))

    def scan_selected(self):
        if (folder := self._selected_folder()) is not None:
            self._mutate("正在请求扫描…", "已请求扫描。", lambda: self.service.scan(folder["id"]))

    def remove_selected(self):
        if (folder := self._selected_folder()) is None:
            return
        answer = QMessageBox.question(self, "解除共享", "解除选中的共享？本机文件会保留。",
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self._mutate("正在解除共享…", "已解除共享，本机文件已保留。",
                         lambda: self.service.remove_folder(folder["id"]))

    def stop(self) -> None:
        if self._closing:
            return
        self._poll.stop()
        active_done = self._worker.done if self._worker is not None else None
        super().stop()
        if not self._owns_service:
            return

        def shutdown(_):
            if active_done is not None:
                active_done.wait()
            self.service.stop()

        self._shutdown_worker = _DeviceWorker(shutdown, None, self)
        self._shutdown_worker.start()


class RustDeskPage(_DevicePage):
    def __init__(self, data_dir: Path, parent=None):
        super().__init__("远程控制", "使用 RustDesk 连接对方设备，在原生窗口完成协助授权。", parent)
        self.client = RemoteDesktop(data_dir)
        self._settings = None
        self._client_available = None

        group = QGroupBox("连接对方")
        form = QFormLayout(group)
        self.route_status = _note()
        form.addRow(self.route_status)
        self.peer_id = QLineEdit()
        self.peer_id.setPlaceholderText("输入对方的 RustDesk ID")
        form.addRow("对方 ID", self.peer_id)
        actions = FlowLayout(spacing=8)
        self.connect_button = _button("连接对方", self.connect_peer)
        self.connect_button.setObjectName("primary")
        actions.addWidget(self.connect_button)
        self.install_button = _button("准备客户端", self.prepare_client)
        self.install_button.setToolTip("仅在本机找不到客户端时下载并校验官方版本。")
        actions.addWidget(self.install_button)
        form.addRow(actions)
        self.client_status = _note("正在检查本机 RustDesk 客户端…")
        form.addRow(self.client_status)
        self.sections.addWidget(group)

        receiver = QGroupBox("接收协助")
        receive_form = QFormLayout(receiver)
        self.local_id = QLineEdit()
        self.local_id.setReadOnly(True)
        self.local_id.setPlaceholderText("可在 RustDesk 原生窗口查看")
        self.copy_button = _button("复制 ID", self._copy_id)
        id_row = QHBoxLayout()
        id_row.addWidget(self.local_id, 1)
        id_row.addWidget(self.copy_button)
        receive_form.addRow("本机 ID", id_row)
        self.read_id_button = _button("读取本机 ID", self.read_id)
        self.receive_button = _button("准备接收协助", self.prepare_receiver)
        self.open_button = _button("打开 RustDesk", self.open_client)
        self.copy_settings_button = _button("复制服务器配置", self.copy_native_settings)
        receive_actions = FlowLayout(spacing=8)
        for button in (self.receive_button, self.read_id_button, self.open_button):
            receive_actions.addWidget(button)
        receive_form.addRow(receive_actions)
        receive_form.addRow(_note("每次协助均在 RustDesk 原生窗口确认。"))
        self.sections.addWidget(receiver)

        route_box = QGroupBox("国内中继")
        route_layout = QVBoxLayout(route_box)
        self.settings_button = QPushButton("中继设置")
        self.settings_button.setCheckable(True)
        route_layout.addWidget(self.settings_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.settings_panel = QWidget()
        fields = QFormLayout(self.settings_panel)
        fields.setContentsMargins(0, 2, 0, 2)
        self.id_server = QLineEdit()
        self.relay_server = QLineEdit()
        self.public_key = QLineEdit()
        self.id_server.setPlaceholderText("主机名或 IP，可含端口")
        self.relay_server.setPlaceholderText("主机名或 IP，可含端口")
        self.public_key.setPlaceholderText("中继服务提供方的服务器公钥")
        for label, widget in (("ID 服务器", self.id_server), ("中继服务器", self.relay_server), ("服务器公钥", self.public_key)):
            fields.addRow(label, widget)
        self.save_button = _button("保存中继设置", self.save_settings)
        self.import_button = _button("导入配置", self.import_settings)
        settings_actions = FlowLayout(spacing=8)
        settings_actions.addWidget(self.import_button)
        settings_actions.addWidget(self.save_button)
        settings_actions.addWidget(self.copy_settings_button)
        fields.addRow(settings_actions)
        fields.addRow(_note("接收端如已有 RustDesk 配置，可先导出备份，再在「设置 → 网络」导入复制的配置，"
                            "并在安全设置允许点击批准。"))
        route_layout.addWidget(self.settings_panel)
        self.settings_panel.hide()
        self.settings_button.toggled.connect(self.settings_panel.setVisible)
        self.sections.addWidget(route_box)
        self.sections.addStretch()
        self.peer_id.textChanged.connect(self._update_buttons)
        try:
            self._apply_settings(self.client.load_settings())
        except (OSError, RuntimeError, ValueError) as error:
            self._apply_settings(None)
            self.status.setText(str(error))
        self._update_buttons()

    def showEvent(self, event):
        super().showEvent(event)
        if self._client_available is None:
            self._run(lambda _: self.client.find_client(), self._show_client_availability)

    def _show_client_availability(self, path):
        self._client_available = bool(path)
        self.client_status.setText("" if path else "本机缺少可用客户端，点击「准备客户端」后再连接。")
        self.client_status.setVisible(not path)

    def _populate_settings(self, settings):
        self.id_server.setText(settings.id_server)
        self.relay_server.setText(settings.relay_server)
        self.public_key.setText(settings.public_key)

    def _apply_settings(self, settings):
        self._settings = settings
        if settings is None:
            self.route_status.setText("尚未配置国内中继，请先保存服务器配置。")
        else:
            self._populate_settings(settings)
            self.route_status.setText(f"已配置中继 · {settings.relay_server or settings.id_server}")

    def _update_buttons(self):
        idle = not self._closing and self._worker is None
        ready = idle and bool(self._client_available) and self._settings is not None
        self.copy_button.setEnabled(bool(self.local_id.text()))
        self.connect_button.setEnabled(ready and bool(self.peer_id.text().strip()))
        self.copy_settings_button.setEnabled(idle and self._settings is not None)
        self.read_id_button.setEnabled(ready)
        self.receive_button.setEnabled(ready)
        self.open_button.setEnabled(idle and bool(self._client_available))
        for button in (self.read_id_button, self.receive_button, self.open_button):
            button.setVisible(bool(self._client_available))
        self.install_button.setVisible(not self._client_available)
        for button in (self.install_button, self.import_button, self.save_button):
            button.setEnabled(idle)
        for field in (self.id_server, self.relay_server, self.public_key):
            field.setEnabled(idle)

    def _copy_id(self):
        QApplication.clipboard().setText(self.local_id.text())
        self.status.setText("已复制本机 RustDesk ID。")

    def prepare_client(self):
        def installed(path):
            self._show_client_availability(path)
            self.status.setText("RustDesk 客户端已就绪。")

        self._run(lambda worker: self.client.ensure_client(progress=worker.progress.emit,
                                                           cancelled=worker.isInterruptionRequested),
                  installed, "正在准备 RustDesk…")

    def copy_native_settings(self):
        def copied(text):
            QApplication.clipboard().setText(text)
            self.status.setText("已复制服务器配置，请在 RustDesk 的「设置 → 网络」导入。")

        self._run(lambda _: self.client.native_settings_text(), copied)

    def read_id(self):
        def shown(identifier):
            self.local_id.setText(identifier or "")
            self.status.setText("已读取本机 ID。" if identifier else "请在 RustDesk 原生窗口查看本机 ID。")

        self._run(lambda _: self.client.get_local_id(), shown, "正在读取本机 ID…")

    def open_client(self):
        self._run(lambda _: self.client.open_client(), lambda _: self.status.setText("已打开 RustDesk 原生窗口。"),
                  "正在打开 RustDesk…")

    def prepare_receiver(self):
        if QMessageBox.question(
            self, "准备接收协助",
            "为新的便携 RustDesk 配置国内中继和单击批准，并打开原生窗口？已有设置会保留。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self._run(lambda _: self.client.prepare_receiver(),
                      lambda _: self.status.setText("已打开 RustDesk，请将本机 ID 发给对方并在原生窗口确认。"),
                      "正在准备接收协助…")

    def connect_peer(self):
        peer = self.peer_id.text().strip()
        self._run(lambda _: self.client.connect(peer),
                  lambda _: self.status.setText("已交给 RustDesk，在原生窗口确认本次连接。"), "正在交给 RustDesk…")

    def import_settings(self):
        filename, _ = QFileDialog.getOpenFileName(self, "导入 RustDesk 配置", "", "JSON 文件 (*.json)")
        if not filename:
            return

        def imported(settings):
            self._populate_settings(settings)
            self.status.setText("配置已填入表单。确认后点击「保存中继设置」。")

        self._run(lambda _: RemoteDesktopSettings.from_file(Path(filename)), imported, "正在读取配置…")

    def save_settings(self):
        values = self.id_server.text().strip(), self.relay_server.text().strip(), self.public_key.text().strip()

        def saved(settings):
            self._apply_settings(settings)
            self.status.setText("中继设置已保存。接收端也需在 RustDesk 中使用同一套设置。")

        self._run(lambda _: self.client.save_settings(*values), saved, "正在保存中继设置…")
