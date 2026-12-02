"""Native pages for paired folder sync and remote assistance."""
from __future__ import annotations

from pathlib import Path
from threading import Event

from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFormLayout, QFrame, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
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
    "scheduled-waiting": "等待计划时间", "idle": "等待确认", "unconfirmed": "等待确认",
    "error": "同步异常", "unknown": "状态未知",
}


class SyncthingPage(_DevicePage):
    sync_preferences_changed = Signal(dict)
    sync_activity_changed = Signal(bool, bool)
    sync_feedback = Signal(str)
    sync_schedule_error_changed = Signal(str)

    def __init__(self, data_dir: Path, parent=None):
        super().__init__("文件夹", "与已配对的设备同步指定文件夹。", parent)
        self.service = FolderPairingService(data_dir / "folder-sync")
        self._running = False
        self._starting = False
        self._cancel_start = False
        self._owns_service = False
        self._open_add_after_start = False
        self._pairing = False
        self._peers = []
        self._poll = QTimer(self)
        self._poll.setInterval(3500)
        self._poll.timeout.connect(self._poll_status)

        self.add_folder_button = _button("添加文件夹", self.add_folder)
        self.add_folder_button.setObjectName("primary")
        self.sections.addWidget(self.add_folder_button, alignment=Qt.AlignmentFlag.AlignLeft)

        self.share_box = QGroupBox("配对新设备")
        form = QFormLayout(self.share_box)
        self.service_status = _note()
        self.local_id = QLineEdit()
        self.local_id.setReadOnly(True)
        self.local_id.setPlaceholderText("启动同步后显示")
        self.copy_button = _button("复制 ID", self._copy_id)
        self.device_id_row = QWidget()
        id_row = QHBoxLayout(self.device_id_row)
        id_row.setContentsMargins(0, 0, 0, 0)
        id_row.addWidget(self.local_id, 1)
        id_row.addWidget(self.copy_button)
        form.addRow("本机 ID", self.device_id_row)
        self.peer_id = QLineEdit()
        self.peer_id.setPlaceholderText("粘贴对方的 Syncthing 设备 ID")
        self.folder_path = QLineEdit()
        self.folder_path.setReadOnly(True)
        self.folder_path.setPlaceholderText("选择要同步的本机目录")
        self.choose_button = _button("选择目录", self.choose_folder)
        path_row = QHBoxLayout()
        path_row.addWidget(self.folder_path, 1)
        path_row.addWidget(self.choose_button)
        form.addRow("对方 ID", self.peer_id)
        form.addRow("本机目录", path_row)
        share_actions = FlowLayout(spacing=8)
        self.share_button = _button("共享文件夹", self.share_folder)
        self.share_button.setObjectName("primary")
        self.add_peer_button = _button("仅添加设备", self.add_peer)
        share_actions.addWidget(self.share_button)
        share_actions.addWidget(self.add_peer_button)
        cancel_pairing = _button("取消", self._close_pairing)
        share_actions.addWidget(cancel_pairing)
        form.addRow(share_actions)
        form.addRow(_note("把本机 ID 发给对方。对方接受邀请时可选择自己的目录。"))

        self.pending_box = QGroupBox("待确认")
        pending_layout = QVBoxLayout(self.pending_box)
        self.pending = QListWidget()
        self.pending.setAccessibleName("待确认的设备与文件夹")
        self.pending.setMaximumHeight(100)
        pending_layout.addWidget(self.pending)
        self.accept_button = _button("接受选中项", self.accept_selected)
        pending_layout.addWidget(self.accept_button, alignment=Qt.AlignmentFlag.AlignLeft)

        self.folders_box = QGroupBox("已共享文件夹")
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
        self.sections.addWidget(self.share_box)
        self.sections.addWidget(self.service_status)
        self.schedule_warning = _note()
        self.schedule_warning.hide()
        self.sections.addWidget(self.schedule_warning)
        self.sections.addStretch()

        for field in (self.peer_id, self.folder_path):
            field.textChanged.connect(self._update_buttons)
        for item_list in (self.pending, self.folders):
            item_list.itemSelectionChanged.connect(self._update_buttons)
        self._update_buttons()

    def _update_buttons(self):
        idle = not self._closing and self._worker is None
        available = idle and self._running
        self.sync_activity_changed.emit(self._running, not idle)
        self.add_folder_button.setText("取消启动" if self._starting else "添加文件夹")
        self.add_folder_button.setEnabled(idle or (self._starting and not self._closing))
        self.service_status.setVisible(self._running)
        self.copy_button.setEnabled(bool(self.local_id.text()))
        self.empty_folders.setVisible(self.folders.count() == 0)
        self.folders.setVisible(self.folders.count() != 0)
        self.pending_box.setVisible(self._running and self.pending.count() > 0)
        self.share_box.setVisible(self._running and self._pairing)
        has_peer = bool(self.peer_id.text().strip())
        self.add_peer_button.setEnabled(available and has_peer)
        self.share_button.setEnabled(available and has_peer and bool(self.folder_path.text()))
        self.accept_button.setEnabled(available and self.pending.currentItem() is not None)
        folder = self._selected_folder()
        paused = bool(folder and folder.get("paused"))
        self.folder_action_row.setVisible(folder is not None)
        self.pause_button.setText("继续" if paused else "暂停")
        self.pause_button.setEnabled(available and folder is not None)
        self.scan_button.setEnabled(available and folder is not None and not paused)
        self.remove_button.setEnabled(available and folder is not None)

    def _operation_finished(self):
        open_add = self._starting and self._open_add_after_start and self._running
        cancel_start = self._cancel_start
        self._cancel_start = False
        self._open_add_after_start = False
        self._starting = False
        super()._operation_finished()
        if cancel_start and not self._closing:
            self._stop_requested()
        elif open_add and not self._closing:
            QTimer.singleShot(0, self, self.add_folder)

    def _apply_snapshot(self, snapshot):
        role = Qt.ItemDataRole.UserRole
        folder = self._selected_folder()
        selected_id = folder.get("id") if folder else None
        pending = self.pending.currentItem()
        pending_data = pending.data(role) if pending else None
        self._running = bool(snapshot["running"])
        self.local_id.setText(snapshot.get("device_id", ""))
        devices = snapshot.get("devices", [])
        self._peers = devices
        connected = sum(bool(device.get("connected")) for device in devices)
        state_text = f"同步运行中 · {connected}/{len(devices)} 台设备已连接" if self._running else "同步未运行。"
        self.service_status.setText(state_text)
        self._show_schedule_error(snapshot.get("schedule_error", ""))
        if self._running and not self._poll.isActive():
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

    def add_folder(self):
        if self._starting:
            self.stop_sync()
            return
        if self._closing or self._worker is not None:
            return
        if not self._running:
            self._open_add_after_start = True
            self.start_sync()
            return
        if not self._peers or self._pairing:
            self._pairing = True
            self._update_buttons()
            self.peer_id.setFocus()
            return
        device = self._peers[0]["id"]
        if len(self._peers) > 1:
            choices = {f"{item.get('name') or '设备'} · {item['id']}": item["id"] for item in self._peers}
            choice, accepted = QInputDialog.getItem(self, "选择设备", "与哪台设备同步？", list(choices), 0, False)
            if not accepted:
                return
            device = choices[choice]
        folder = QFileDialog.getExistingDirectory(self, "选择要共享的本机文件夹")
        if folder:
            self._share_to(device, Path(folder))

    def _close_pairing(self):
        self._pairing = False
        self._update_buttons()

    def start_sync(self):
        if self._worker is not None or self._closing or self._running:
            return
        self._starting = True
        self._owns_service = True

        def started(snapshot):
            if self._cancel_start:
                return
            self._apply_snapshot(snapshot)
            self._sync_message("同步已启动。")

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
            self._sync_message(str(error))

    def _sync_message(self, message):
        self.status.setText(message)
        self.sync_feedback.emit(message)

    def _show_schedule_error(self, error):
        message = f"定时同步遇到问题。{error}" if error else ""
        if message != self.schedule_warning.text():
            self.schedule_warning.setText(message)
            self.schedule_warning.setVisible(bool(message))
            self.sync_schedule_error_changed.emit(message)

    def _operation_failed(self, message):
        if not self._closing:
            self._sync_message(message)

    def load_sync_preferences(self):
        try:
            self.sync_preferences_changed.emit(self.service.sync_preferences())
        except (OSError, RuntimeError, ValueError) as error:
            self._sync_message(str(error))

    def save_sync_preferences(self, preferences):
        def saved(value):
            self.sync_preferences_changed.emit(value)
            self._sync_message("同步设置已保存。")

        self._run(lambda _: self.service.configure_sync(**preferences), saved, "正在保存同步设置…")

    def sync_now(self):
        if self._closing or self._worker is not None:
            return
        self._owns_service = True

        def request(worker):
            if not self.service.has_shared_folders():
                raise ValueError("请先在「文件夹」页添加共享文件夹。")
            snapshot = self.service.start(progress=worker.progress.emit, cancelled=worker.isInterruptionRequested,
                                          remember=False)
            if worker.isInterruptionRequested():
                return snapshot, ""
            try:
                self.service.sync_now()
                return self.service.status(), ""
            except (OSError, RuntimeError, ValueError) as error:
                return snapshot, str(error)

        def requested(result):
            snapshot, error = result
            self._apply_snapshot(snapshot)
            self._sync_message(error or "已请求立即同步。双方在线且允许同步时会传输更新。")

        self._sync_message("正在请求同步…")
        self._run(request, requested)

    def _poll_status(self):
        if self._closing or self._worker is not None:
            return
        if not self.isVisible():
            running, schedule_error = self.service.runtime_health()
            self._show_schedule_error(schedule_error)
            if running:
                return
        self._run(lambda _: self.service.status(), self._apply_snapshot)

    def refresh_status(self):
        self._mutate("正在读取同步状态…", "已刷新同步状态。", lambda: None)

    def _mutate(self, pending_text, done_text, action, *, after=None):
        def perform(_):
            action()
            return self.service.status()

        def updated(snapshot):
            self._apply_snapshot(snapshot)
            self._sync_message(done_text)
            if after is not None:
                after()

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
        self._mutate("正在添加设备…", "设备已添加，等待对方确认。", lambda: self.service.add_device(device),
                     after=self._close_pairing)

    def share_folder(self):
        self._share_to(self.peer_id.text().strip(), Path(self.folder_path.text()))

    def _share_to(self, device, path):
        def shared():
            self.folder_path.clear()
            self._close_pairing()

        self._mutate("正在保存共享…", "共享已保存，等待对方确认。",
                     lambda: self.service.share_new_folder(device, path, label=path.name), after=shared)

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


class OminiDeskPage(_DevicePage):
    def __init__(self, data_dir: Path, parent=None):
        from remote_desktop_window import EmbeddedRemoteDesktop

        super().__init__("远程控制", "OminiDesk", parent)
        self.client = RemoteDesktop(data_dir)
        self._settings = None
        self._started = False
        self._ready = False
        self._id_reads = 0
        self._id_timer = QTimer(self)
        self._id_timer.setSingleShot(True)
        self._id_timer.timeout.connect(self._read_id)

        self.home = QWidget()
        home = QVBoxLayout(self.home)
        home.setContentsMargins(0, 0, 0, 0)
        home.setSpacing(12)
        receive = QGroupBox("本机 ID")
        receive_layout = QVBoxLayout(receive)
        row = QHBoxLayout()
        self.local_id = QLabel("待读取")
        self.local_id.setAccessibleName("本机 ID")
        self.local_id.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        font = self.local_id.font()
        font.setPointSize(22)
        font.setBold(True)
        self.local_id.setFont(font)
        row.addWidget(self.local_id)
        self.copy_button = _button("复制 ID", self._copy_id)
        row.addWidget(self.copy_button)
        row.addStretch()
        receive_layout.addLayout(row)
        receive_layout.addWidget(_note("将 ID 发给对方。收到请求后，由你确认是否允许控制。"))
        home.addWidget(receive)

        send = QGroupBox("连接对方")
        send_layout = QHBoxLayout(send)
        self.peer_id = QLineEdit()
        self.peer_id.setAccessibleName("对方 ID")
        self.peer_id.setPlaceholderText("输入对方 ID")
        self.peer_id.setMaxLength(32)
        send_layout.addWidget(self.peer_id, 1)
        self.connect_button = _button("连接", self.connect_peer)
        self.connect_button.setObjectName("primary")
        send_layout.addWidget(self.connect_button)
        self.peer_id.returnPressed.connect(self.connect_peer)
        home.addWidget(send)

        options = QHBoxLayout()
        self.settings_button = QPushButton("连接设置")
        self.settings_button.setCheckable(True)
        options.addWidget(self.settings_button)
        self.retry_button = _button("重新读取 ID", self._prepare)
        self.retry_button.hide()
        options.addWidget(self.retry_button)
        self.migrate_button = _button("应用连接设置", self._confirm_configuration)
        self.migrate_button.hide()
        options.addWidget(self.migrate_button)
        options.addStretch()
        home.addLayout(options)
        self.settings_panel = QGroupBox("连接设置")
        fields = QFormLayout(self.settings_panel)
        self.id_server = QLineEdit()
        self.relay_server = QLineEdit()
        self.public_key = QLineEdit()
        for title, field in (("ID 服务地址", self.id_server), ("转发地址", self.relay_server), ("服务公钥", self.public_key)):
            fields.addRow(title, field)
        actions = QHBoxLayout()
        self.import_button = _button("导入配置", self.import_settings)
        self.save_button = _button("保存", self.save_settings)
        actions.addWidget(self.import_button)
        actions.addWidget(self.save_button)
        actions.addStretch()
        fields.addRow(actions)
        self.settings_panel.hide()
        self.settings_button.toggled.connect(self.settings_panel.setVisible)
        home.addWidget(self.settings_panel)
        home.addStretch()
        self.sections.addWidget(self.home, 1)

        self.session = QWidget()
        session_layout = QVBoxLayout(self.session)
        session_layout.setContentsMargins(0, 0, 0, 0)
        session_header = QHBoxLayout()
        self.session_title = QLabel()
        session_header.addWidget(self.session_title, 1)
        self.host = EmbeddedRemoteDesktop(self.session)
        self.disconnect_button = _button("断开连接", self.host.close_session)
        session_header.addWidget(self.disconnect_button)
        session_layout.addLayout(session_header)
        session_layout.addWidget(self.host, 1)
        self.session.hide()
        self.sections.addWidget(self.session, 1)
        self.host.session_changed.connect(self._session_changed)
        self.host.status_changed.connect(self.status.setText)
        self.peer_id.textChanged.connect(self._update_buttons)
        try:
            self._settings = self.client.load_settings()
            if self._settings:
                self._fill_settings(self._settings)
            else:
                self.status.setText("首次使用，请打开「连接设置」导入配置。")
        except (ValueError, OSError, RuntimeError) as error:
            self.status.setText(str(error))
        self._local_digits = ""
        self._update_buttons()

    def showEvent(self, event):
        super().showEvent(event)
        if self._settings and not self._started:
            self._prepare()

    def _update_buttons(self):
        idle = not self._closing and self._worker is None
        self.copy_button.setEnabled(bool(self._local_digits))
        self.connect_button.setEnabled(idle and self._ready and bool(self.peer_id.text().strip()))
        for button in (self.settings_button, self.save_button, self.import_button, self.retry_button, self.migrate_button):
            button.setEnabled(idle)

    def _prepare(self, *, allow_reconfigure=False):
        from remote_desktop import ReceiverConfigurationRequired

        if not self._settings or self._closing or self._worker is not None:
            return
        self._started = True
        self._ready = False
        self._local_digits = ""
        self._id_reads = 0
        self._id_timer.stop()
        self.retry_button.hide()
        self.migrate_button.hide()
        self.local_id.setText("读取中…")

        def prepare(worker):
            self.client.ensure_client(progress=worker.progress.emit, cancelled=worker.isInterruptionRequested)
            if worker.isInterruptionRequested():
                return None
            try:
                self.client.prepare_receiver(allow_reconfigure=allow_reconfigure)
            except ReceiverConfigurationRequired as error:
                return error
            return self.client.get_local_id()

        def prepared(result):
            if isinstance(result, ReceiverConfigurationRequired):
                self._ready = True
                self.local_id.setText("待读取")
                self.migrate_button.show()
                self.status.setText(str(result))
            else:
                self._ready = True
                self._show_id(result)

        self._run(prepare, prepared, "正在准备 OminiDesk…")

    def _confirm_configuration(self):
        if QMessageBox.question(self, "应用连接设置", "使用当前连接地址和公钥，并要求每次协助由本机点击批准？",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self._prepare(allow_reconfigure=True)

    def _show_id(self, value):
        if value:
            self._local_digits = str(value)
            display = self._local_digits
            if display.isdecimal():
                display = " ".join(display[i:i + 3] for i in range(0, len(display), 3))
            self.local_id.setText(display)
            self.status.clear()
        elif self._id_reads < 4:
            self._id_timer.start(1500)
        else:
            self.local_id.setText("等待读取")
            self.status.setText("尚未获取本机 ID，请检查网络后重试。")
            self.retry_button.show()

    def _read_id(self):
        if self._worker is not None:
            self._id_timer.start(500)
            return
        self._id_reads += 1
        self._run(lambda _: self.client.get_local_id(), self._show_id, "正在获取本机 ID…")

    def _copy_id(self):
        QApplication.clipboard().setText(self._local_digits)
        self.status.setText("已复制本机 ID。")

    def _operation_failed(self, message):
        super()._operation_failed(message)
        if not self._closing and self._settings and not self._local_digits:
            self.local_id.setText("待读取")
            self.retry_button.show()

    def _fill_settings(self, settings):
        self.id_server.setText(settings.id_server)
        self.relay_server.setText(settings.relay_server)
        self.public_key.setText(settings.public_key)

    def import_settings(self):
        filename, _ = QFileDialog.getOpenFileName(self, "导入 OminiDesk 配置", "", "JSON 文件 (*.json)")
        if filename:
            try:
                self._fill_settings(RemoteDesktopSettings.from_file(Path(filename)))
                self.status.setText("请确认后保存。")
            except (ValueError, OSError) as error:
                self.status.setText(str(error))

    def save_settings(self):
        try:
            self._settings = self.client.save_settings(self.id_server.text(), self.relay_server.text(),
                                                       self.public_key.text())
        except (ValueError, OSError) as error:
            self.status.setText(str(error))
            return
        self.settings_button.setChecked(False)
        self._prepare()

    def connect_peer(self):
        if not self.connect_button.isEnabled() or self.host.is_active():
            return
        peer = "".join(self.peer_id.text().split())
        if peer == self._local_digits:
            self.status.setText("请输入对方设备的 ID。")
            return
        self.session_title.setText(f"OminiDesk · {peer}")
        self._session_changed(True)
        try:
            self.host.start(self.client, peer)
        except (OSError, RuntimeError, ValueError) as error:
            self._session_changed(False)
            self.status.setText(str(error))

    def _session_changed(self, active):
        self.home.setVisible(not active)
        self.session.setVisible(active)
        if not active:
            self.peer_id.setFocus()

    def stop(self):
        if self._closing:
            return
        self._id_timer.stop()
        self.host.close_session()
        preparing = self._worker.done if self._worker is not None else None
        super().stop()
        if self._started:
            def shutdown(_):
                if preparing is not None:
                    preparing.wait()
                self.client.stop_receiver()

            self._shutdown_worker = _DeviceWorker(shutdown, None, self)
            self._shutdown_worker.start()


# Retain the module's earlier public page name for existing callers.
RustDeskPage = OminiDeskPage
