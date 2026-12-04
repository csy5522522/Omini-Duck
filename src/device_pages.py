"""Native pages for paired folder sync and remote assistance."""
from __future__ import annotations

from pathlib import Path
from threading import Event

from PySide6.QtCore import QSignalBlocker, QThread, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QGroupBox, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QScrollArea, QSizePolicy, QTabWidget, QToolButton,
    QVBoxLayout, QWidget,
)

from device_invites import DeviceInvites
from folder_pairing import FolderPairingService, preview_receive_folder, receive_folder_name
from remote_desktop import ReceiverInUse, RemoteDesktop, normalize_remote_code, normalize_remote_device_id
from remote_devices import MAX_DEVICE_NAME_LENGTH, RemoteDevices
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
        self.invites = DeviceInvites(data_dir)
        self._running = False
        self._starting = False
        self._cancel_start = False
        self._owns_service = False
        self._open_add_after_start = False
        self._issue_after_worker = False
        self._pairing = False
        self._native_id = ""
        self._local_invite = None
        self._incoming_peer = ""
        self._redeemed_peer = None
        self._peers = []
        self._poll = QTimer(self)
        self._poll.setInterval(3500)
        self._poll.timeout.connect(self._poll_status)
        self._invite_expiry = QTimer(self)
        self._invite_expiry.setSingleShot(True)
        self._invite_expiry.timeout.connect(self._expire_local_invite)
        self._claim_poll = QTimer(self)
        self._claim_poll.setInterval(5000)
        self._claim_poll.timeout.connect(self._poll_invite_claim)

        self.add_folder_button = _button("添加文件夹", self.add_folder)
        self.add_folder_button.setObjectName("primary")
        self.new_device_button = _button("配对新设备", self._open_pairing)
        actions = FlowLayout(spacing=8)
        actions.addWidget(self.add_folder_button)
        actions.addWidget(self.new_device_button)
        self.sections.addLayout(actions)

        self.service_status = _note()
        self.share_box = QTabWidget()
        self.share_box.setAccessibleName("文件夹配对方式")
        self.share_box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self.share_panel = self._build_share_panel()
        self.receive_panel = self._build_receive_panel()
        self.share_box.addTab(self.share_panel, "分享文件夹")
        self.share_box.addTab(self.receive_panel, "接收文件夹")
        self.share_box.currentChanged.connect(self._pairing_role_changed)
        self._pairing_role_changed()

        self.pending_box = QGroupBox("待确认")
        pending_layout = QVBoxLayout(self.pending_box)
        self.pending = QListWidget()
        self.pending.setAccessibleName("待确认的共享文件夹")
        self.pending.setMaximumHeight(100)
        pending_layout.addWidget(self.pending)
        self.accept_button = QToolButton()
        self.accept_button.setText("接收到新文件夹")
        self.accept_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.accept_button.clicked.connect(self.accept_selected)
        receive_menu = QMenu(self.accept_button)
        receive_menu.addAction("使用已有目录…", lambda: self.accept_selected(existing=True))
        self.accept_button.setMenu(receive_menu)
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

        for field in (self.peer_id, self.peer_code):
            field.textChanged.connect(self._clear_redeemed_peer)
            field.textChanged.connect(self._update_buttons)
        for item_list in (self.pending, self.folders):
            item_list.itemSelectionChanged.connect(self._update_buttons)
        self._update_buttons()

    def _build_share_panel(self):
        panel = QWidget()
        form = QFormLayout(panel)
        self.peer_id = QLineEdit()
        self.peer_id.setPlaceholderText("6 位数字")
        self.peer_id.setMaxLength(6)
        self.peer_code = QLineEdit()
        self.peer_code.setPlaceholderText("6 位数字")
        self.peer_code.setMaxLength(6)
        form.addRow("对方短 ID", self.peer_id)
        form.addRow("对方验证码", self.peer_code)

        self.folder_path = _note()
        self.folder_path.setAccessibleName("选中的本机目录")
        self.folder_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.choose_button = _button("选择目录", self.choose_folder)
        path_row = QHBoxLayout()
        path_row.addWidget(self.choose_button)
        path_row.addWidget(self.folder_path, 1)
        form.addRow("本机目录", path_row)

        self.share_button = _button("配对并共享", self._confirm_pairing)
        self.share_button.setObjectName("primary")
        self.cancel_pairing_button = _button("取消", self._cancel_pairing)
        actions = FlowLayout(spacing=8)
        actions.addWidget(self.share_button)
        actions.addWidget(self.cancel_pairing_button)
        form.addRow(actions)
        return panel

    def _build_receive_panel(self):
        panel = QWidget()
        form = QFormLayout(panel)
        form.addRow(_note("把本机短 ID 和验证码发给分享方。"))
        self.local_id = QLabel()
        self.local_code = QLabel()
        for label, field in (("本机短 ID", self.local_id), ("本机验证码", self.local_code)):
            field.setAccessibleName(label)
            field.setTextFormat(Qt.TextFormat.PlainText)
            field.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                          Qt.TextInteractionFlag.TextSelectableByKeyboard)
            form.addRow(label, field)
        self.copy_button = _button("复制配对信息", self._copy_id)
        self.invite_button = _button("生成验证码", self._issue_local_invite)
        self.cancel_receive_button = _button("取消", self._cancel_pairing)
        actions = FlowLayout(spacing=8)
        for button in (self.copy_button, self.invite_button, self.cancel_receive_button):
            actions.addWidget(button)
        form.addRow(actions)

        self.incoming_pair = QGroupBox("配对请求")
        incoming_layout = QVBoxLayout(self.incoming_pair)
        incoming_layout.addWidget(_note("有一台设备使用了本机验证码。"))
        self.allow_pair_button = _button("允许配对", self._allow_pairing)
        self.decline_pair_button = _button("拒绝", self._cancel_pairing)
        incoming_actions = FlowLayout(spacing=8)
        incoming_actions.addWidget(self.allow_pair_button)
        incoming_actions.addWidget(self.decline_pair_button)
        incoming_layout.addLayout(incoming_actions)
        form.addRow(self.incoming_pair)
        return panel

    def _update_buttons(self):
        idle = not self._closing and self._worker is None
        available = idle and self._running
        self.sync_activity_changed.emit(self._running, not idle)
        self.add_folder_button.setText("取消启动" if self._starting else "添加文件夹")
        self.add_folder_button.setEnabled(idle or (self._starting and not self._closing))
        self.new_device_button.setVisible(self._running and bool(self._peers) and not self._pairing)
        self.new_device_button.setEnabled(available)
        self.service_status.setVisible(self._running and bool(self._peers))
        self.copy_button.setEnabled(bool(self.local_code.text()))
        self.invite_button.setEnabled(available and bool(self._native_id))
        self.cancel_pairing_button.setEnabled(idle)
        self.cancel_receive_button.setEnabled(idle)
        self.incoming_pair.setVisible(bool(self._incoming_peer))
        self.allow_pair_button.setEnabled(available and bool(self._incoming_peer))
        self.decline_pair_button.setEnabled(available and bool(self._incoming_peer))
        self.empty_folders.setVisible(self.folders.count() == 0)
        self.folders.setVisible(self.folders.count() != 0)
        self.pending_box.setVisible(self._running and self.pending.count() > 0)
        self.share_box.setVisible(self._running and self._pairing)
        peer_fields = (self.peer_id.text(), self.peer_code.text())
        self.share_button.setEnabled(available and bool(self._native_id) and bool(self.folder_path.text()) and all(
            len(value) == 6 and value.isascii() and value.isdecimal() for value in peer_fields
        ))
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
        elif self._issue_after_worker and not self._closing:
            self._pairing_role_changed()

    def _apply_snapshot(self, snapshot):
        role = Qt.ItemDataRole.UserRole
        folder = self._selected_folder()
        selected_id = folder.get("id") if folder else None
        pending = self.pending.currentItem()
        pending_data = pending.data(role) if pending else None
        self._running = bool(snapshot["running"])
        self._native_id = snapshot.get("device_id", "") if self._running else ""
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
            self._clear_local_invite()
        self.folders.clear()
        for row in snapshot.get("folders", []):
            identifier = row["id"]
            state = _FOLDER_STATES.get(row.get("state"), row.get("state") or "状态未知")
            path = row.get("path") or ""
            message = f"{row.get('label') or Path(path).name or '共享文件夹'} · {state}"
            if row.get("error"):
                message += f" · {row['error']}"
            item = QListWidgetItem(message, self.folders)
            item.setData(role, row)
            item.setToolTip(f"{path}\n{message}" if path else message)
            if identifier == selected_id:
                self.folders.setCurrentItem(item)
        self.pending.clear()
        trusted = self._paired_device_labels()
        for invitation in snapshot.get("pending", []):
            if invitation["device_id"] in trusted:
                label = receive_folder_name(invitation.get("label"), invitation["folder_id"])
                item = QListWidgetItem(f"{label} · {trusted[invitation['device_id']]}", self.pending)
                item.setData(role, invitation)
                if pending_data == invitation:
                    self.pending.setCurrentItem(item)
        self._update_buttons()

    def _selected_folder(self):
        item = self.folders.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _paired_device_labels(self):
        labels = {}
        used = set()
        for index, peer in enumerate(self._peers, start=1):
            native_id = peer["id"]
            name = (peer.get("name") or "").strip()
            label = name if name and native_id.casefold() not in name.casefold() else f"设备 {index}"
            while label in used:
                label = f"{label}（{index}）"
            labels[native_id] = label
            used.add(label)
        return labels

    def _copy_id(self):
        code = self.local_code.text()
        if code:
            QApplication.clipboard().setText(f"本机短 ID {self.local_id.text()}\n验证码 {code}")
            self.status.setText("已复制本机短 ID 和验证码。")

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
            self._open_pairing()
            return
        device = self._peers[0]["id"]
        if len(self._peers) > 1:
            choices = {label: peer for peer, label in self._paired_device_labels().items()}
            choice, accepted = QInputDialog.getItem(self, "选择设备", "与哪台设备同步？", list(choices), 0, False)
            if not accepted:
                return
            device = choices[choice]
        folder = QFileDialog.getExistingDirectory(self, "选择要共享的本机文件夹")
        if folder:
            self._share_to(device, Path(folder))

    def _close_pairing(self):
        self._pairing = False
        self._issue_after_worker = False
        self._claim_poll.stop()
        self.peer_id.clear()
        self.peer_code.clear()
        self.folder_path.clear()
        self._clear_redeemed_peer()
        self._update_buttons()

    def _cancel_pairing(self):
        if self._worker is not None:
            return
        invite = self._local_invite
        self._clear_local_invite()
        self._close_pairing()
        if invite is not None:
            self._run(lambda _: self.invites.revoke("folder", invite),
                      lambda _: self._sync_message("已取消配对。"))

    def _open_pairing(self):
        if self._closing or not self._running or self._worker is not None:
            return
        if not self._pairing:
            self.share_box.setCurrentWidget(self.share_panel)
            self.status.clear()
        self._pairing = True
        self._update_buttons()
        self.peer_id.setFocus()

    def _pairing_role_changed(self):
        panel = self.share_box.currentWidget()
        for option in (self.share_panel, self.receive_panel):
            height = QSizePolicy.Policy.Preferred if option is panel else QSizePolicy.Policy.Ignored
            option.setSizePolicy(QSizePolicy.Policy.Preferred, height)
        self._issue_after_worker = False
        if not self._pairing or panel is not self.receive_panel:
            self._claim_poll.stop()
        elif self._local_invite is None:
            if self._worker is None:
                self._issue_local_invite()
            else:
                self._issue_after_worker = True
        elif not self._incoming_peer:
            self._claim_poll.start()

    def _issue_local_invite(self):
        native_id = self._native_id
        if (not native_id or self._closing or self._worker is not None
                or self.share_box.currentWidget() is not self.receive_panel):
            return
        previous = self._local_invite
        self._clear_local_invite()

        def issue(_):
            if previous is not None:
                self.invites.revoke("folder", previous)
            return self.invites.issue("folder", native_id)

        def issued(invite):
            self._local_invite = invite
            self.local_id.setText(invite["id"])
            self.local_code.setText(invite["code"])
            self._invite_expiry.start(invite["expires_in"] * 1000)
            if self.share_box.currentWidget() is self.receive_panel:
                self._claim_poll.start()
            self.invite_button.setText("更换验证码")
            self.status.clear()

        self._run(issue, issued, "正在获取本机验证码…")

    def _clear_local_invite(self):
        self._invite_expiry.stop()
        self._claim_poll.stop()
        self._local_invite = None
        self._incoming_peer = ""
        self.local_id.clear()
        self.local_code.clear()
        self.invite_button.setText("生成验证码")
        self.copy_button.setEnabled(False)
        self.incoming_pair.hide()

    def _expire_local_invite(self):
        self._clear_local_invite()
        if self._pairing and self.share_box.currentWidget() is self.receive_panel:
            self.status.setText("验证码已过期，可重新生成。")

    def _poll_invite_claim(self):
        invite = self._local_invite
        if (invite is None or not self._pairing or not self.isVisible()
                or self.share_box.currentWidget() is not self.receive_panel
                or QApplication.activeModalWidget() is not None):
            return

        def claimed(peer):
            if peer and peer != self._native_id and self._local_invite is invite:
                self._incoming_peer = peer
                self._claim_poll.stop()
                self._update_buttons()

        self._run(lambda _: self.invites.claim(invite), claimed)

    def _allow_pairing(self):
        peer = self._incoming_peer
        invite = self._local_invite
        if not peer or invite is None:
            return

        def accept(_):
            self.service.add_device(peer)
            try:
                self.invites.revoke("folder", invite)
            except (OSError, RuntimeError, ValueError):
                # The code has already been redeemed and expires automatically.
                pass
            return self.service.status()

        def accepted(snapshot):
            self._apply_snapshot(snapshot)
            self._clear_local_invite()
            self._close_pairing()
            self._sync_message("设备已配对，可等待文件夹邀请。")

        self._run(accept, accepted, "正在配对…")

    def _clear_redeemed_peer(self):
        self._redeemed_peer = None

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
        if self._closing or self._worker is not None or QApplication.activeModalWidget() is not None:
            return
        if not self.isVisible():
            running, schedule_error = self.service.runtime_health()
            self._show_schedule_error(schedule_error)
            if running:
                return
        self._run(lambda _: self.service.status(), self._apply_snapshot)

    def refresh_status(self):
        self._mutate("正在读取同步状态…", "已刷新同步状态。", lambda: None)

    def _mutate(self, pending_text, done_text, action):
        def perform(_):
            action()
            return self.service.status()

        def updated(snapshot):
            self._apply_snapshot(snapshot)
            self._sync_message(done_text)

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
            self._update_buttons()

    def _confirm_pairing(self):
        if not self.share_button.isEnabled():
            return
        short_id, code = self.peer_id.text(), self.peer_code.text()
        if short_id == self.local_id.text():
            self.status.setText("请输入对方的短 ID 和验证码。")
            return
        path = Path(self.folder_path.text())
        native_id = self._native_id
        redeemed = self._redeemed_peer[2] if self._redeemed_peer and self._redeemed_peer[:2] == (short_id, code) else ""

        def pair_device(worker):
            device = redeemed or self.invites.redeem("folder", short_id, code, requester_device_id=native_id)
            if worker.isInterruptionRequested():
                return None
            try:
                self.service.share_new_folder(device, path, label=path.name)
                return device, self.service.status(), ""
            except (OSError, RuntimeError, ValueError) as error:
                return device, None, str(error)

        def paired(result):
            if result is None:
                return
            device, snapshot, error = result
            if error:
                self._redeemed_peer = short_id, code, device
                self._sync_message(error)
                return
            self._apply_snapshot(snapshot)
            self._close_pairing()
            self._sync_message("共享已保存，等待对方配对并接受。")

        self._run(pair_device, paired, "正在验证对方的配对信息…")

    def _share_to(self, device, path):
        self._mutate("正在保存共享…", "共享已保存，等待对方确认。",
                     lambda: self.service.share_new_folder(device, path, label=path.name))

    def accept_selected(self, *, existing=False):
        item = self.pending.currentItem()
        if item is None or not self.accept_button.isEnabled():
            return
        invitation = item.data(Qt.ItemDataRole.UserRole)
        device = invitation["device_id"]
        picker_title = "选择直接参与双向同步的已有目录" if existing else "选择父目录，将在其中新建接收文件夹"
        directory = QFileDialog.getExistingDirectory(self, picker_title)
        if not directory:
            return
        identifier = invitation["folder_id"]
        label = invitation.get("label", "")
        try:
            if existing:
                target = Path(directory).resolve(strict=True)
                if not target.is_dir():
                    raise ValueError("请选择已存在的本地文件夹。")
            else:
                target = preview_receive_folder(Path(directory), identifier, label)
        except (OSError, RuntimeError, ValueError) as error:
            self._sync_message(str(error))
            return
        if existing:
            peer = self._paired_device_labels().get(device, "对方设备")
            warning = QMessageBox(self)
            warning.setWindowTitle("同步已有目录")
            warning.setIcon(QMessageBox.Icon.Warning)
            warning.setTextFormat(Qt.TextFormat.PlainText)
            warning.setText(f"将与{peer}（设备 ID {device}）双向同步整个目录\n\n{target}\n\n"
                            "目录中已有的文件可能会发送给对方。在任一端删除文件，删除也会同步到另一端。"
                            "确认使用这个目录？")
            warning.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
            warning.setDefaultButton(QMessageBox.StandardButton.Cancel)
            answer = warning.exec()
            warning.deleteLater()
        else:
            answer = QMessageBox.question(self, "接受共享文件夹", f"将在以下位置新建空文件夹\n\n{target}\n\n"
                                          "只有这个子文件夹会与对方双向同步。接受共享？",
                                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                          QMessageBox.StandardButton.No)
        if answer == QMessageBox.StandardButton.Yes:
            self._mutate("正在接受共享…", f"共享已接受，接收位置为 {target}",
                         lambda: self.service.accept_folder(device, identifier, target, label=label, create=not existing))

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
        self._invite_expiry.stop()
        self._claim_poll.stop()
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
        from PySide6.QtGui import QKeySequence, QShortcut

        from remote_desktop_window import EmbeddedRemoteDesktop, RemoteDesktopViewport

        super().__init__("远程控制", "OminiDesk", parent)
        self.client = RemoteDesktop(data_dir)
        self._engine_ready = False
        self._receiver_started = False
        self._receiver_id = ""
        self._view_generation = 0
        self._worker_generation = 0
        self._refresh_on_idle = False
        self._fullscreen = None
        self._changing_fullscreen = False
        self._auto_connect = QTimer(self)
        self._auto_connect.setInterval(350)
        self._auto_connect.setSingleShot(True)
        self._auto_connect.timeout.connect(self.connect_peer)

        self.home = QWidget()
        home = QVBoxLayout(self.home)
        home.setContentsMargins(0, 0, 0, 0)
        home.setSpacing(12)
        receive = QGroupBox("本机")
        receive_layout = QFormLayout(receive)
        self.local_id = self._credential_label("本机 ID")
        self.code_button = _button("在 RustDesk 查看或更换", self._open_code)
        receive_layout.addRow("设备 ID", self.local_id)
        receive_layout.addRow("临时验证码", self.code_button)
        home.addWidget(receive)

        send = QGroupBox("连接对方")
        send_layout = QFormLayout(send)
        self.peer_id = QLineEdit()
        self.peer_id.setAccessibleName("对方 ID")
        self.peer_id.setPlaceholderText("输入对方的固定设备 ID")
        self.peer_id.setMaxLength(32)
        self.peer_code = QLineEdit()
        self.peer_code.setAccessibleName("对方临时验证码")
        self.peer_code.setPlaceholderText("输入 6 位数字后自动连接")
        self.peer_code.setEchoMode(QLineEdit.EchoMode.Password)
        self.peer_code.setInputMethodHints(Qt.InputMethodHint.ImhDigitsOnly | Qt.InputMethodHint.ImhSensitiveData)
        self.peer_code.setMaxLength(12)
        send_layout.addRow("对方 ID", self.peer_id)
        send_layout.addRow("临时验证码（可选）", self.peer_code)
        self.connect_button = _button("请求对方确认", self.connect_peer)
        self.connect_button.setObjectName("primary")
        send_layout.addRow("", self.connect_button)
        self.session_result = _note()
        self.session_result.setAccessibleName("上次远程会话结果")
        self.session_result.hide()
        send_layout.addRow("", self.session_result)
        self.peer_id.textChanged.connect(self._peer_id_changed)
        self.peer_code.textChanged.connect(self._queue_auto_connect)
        self.peer_id.returnPressed.connect(self.connect_peer)
        self.peer_code.returnPressed.connect(self.connect_peer)
        home.addWidget(send)
        home.addWidget(self._build_my_devices(data_dir))

        self.retry_button = _button("重新获取", self._retry_receive)
        self.retry_button.hide()
        home.addWidget(self.retry_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.migrate_button = _button("确认开启接收", self._confirm_configuration)
        self.migrate_button.hide()
        home.addWidget(self.migrate_button, alignment=Qt.AlignmentFlag.AlignLeft)
        home.addStretch()
        self.sections.addWidget(self.home, 1)

        self.session = QWidget()
        session_layout = QVBoxLayout(self.session)
        session_layout.setContentsMargins(0, 0, 0, 0)
        session_layout.setSpacing(4)
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(4, 2, 4, 2)
        self.session_title = QLabel("远程会话")
        toolbar.addWidget(self.session_title, 1)
        self.host = EmbeddedRemoteDesktop(self.session)
        self.viewport = RemoteDesktopViewport(self.host, self.session)
        self.zoom_out_button = _button("−", self.viewport.zoom_out)
        self.fit_button = _button("100%", self.viewport.fit)
        self.zoom_in_button = _button("+", self.viewport.zoom_in)
        zoom_controls = (
            (self.zoom_out_button, "缩小画面", "Ctrl+Alt+-", self.viewport.zoom_out),
            (self.fit_button, "适应窗口", "Ctrl+Alt+0", self.viewport.fit),
            (self.zoom_in_button, "放大画面", "Ctrl+Alt+=", self.viewport.zoom_in),
        )
        self._zoom_shortcuts = []
        for button, label, sequence, action in zoom_controls:
            button.setAccessibleName(label)
            button.setToolTip(f"{label}（焦点在会话工具栏时按 {sequence}）")
            toolbar.addWidget(button)
            shortcut = QShortcut(QKeySequence(sequence), self.session)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)
            self._zoom_shortcuts.append(shortcut)
        self._can_zoom = False
        self.host.view_ready.connect(self._remote_view_ready)
        self.viewport.zoom_changed.connect(self._refresh_zoom_controls)
        self._refresh_zoom_controls()
        self.fullscreen_button = _button("全屏", self._toggle_fullscreen)
        toolbar.addWidget(self.fullscreen_button)
        self.disconnect_button = _button("断开连接", self.host.close_session)
        toolbar.addWidget(self.disconnect_button)
        self.handoff_button = _button("交由 RustDesk 管理", self._handoff)
        self.handoff_button.hide()
        toolbar.addWidget(self.handoff_button)
        session_layout.addLayout(toolbar)
        session_layout.addWidget(self.viewport, 1)
        self.session.hide()
        self.sections.addWidget(self.session, 1)
        self.host.session_changed.connect(self._session_changed)
        self.host.status_changed.connect(self.status.setText)
        self.host.close_stalled.connect(self.handoff_button.show)
        self.host.session_result.connect(self._show_session_result)
        self._escape = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape.setContext(Qt.ShortcutContext.WindowShortcut)
        self._escape.setEnabled(False)
        self._escape.activated.connect(self._restore_window)
        self._update_buttons()

    def _remote_view_ready(self, ready):
        self._can_zoom = ready
        if not ready:
            self.viewport.fit()
        self._refresh_zoom_controls()

    def _refresh_zoom_controls(self):
        level = self.viewport.zoom
        self.fit_button.setText(f"{level}%")
        self.zoom_out_button.setEnabled(self._can_zoom and level > self.viewport.minimum_zoom)
        self.fit_button.setEnabled(self._can_zoom)
        self.zoom_in_button.setEnabled(self._can_zoom and level < self.viewport.maximum_zoom)
        for shortcut in self._zoom_shortcuts:
            shortcut.setEnabled(self._can_zoom)

    def _build_my_devices(self, data_dir):
        self.saved_devices = RemoteDevices(data_dir)
        group = QGroupBox("我的设备")
        layout = QVBoxLayout(group)
        self.saved_device_note = _note()
        layout.addWidget(self.saved_device_note)
        self.saved_device_list = QListWidget()
        self.saved_device_list.setAccessibleName("我的设备列表")
        self.saved_device_list.setMaximumHeight(140)
        layout.addWidget(self.saved_device_list)
        actions = FlowLayout(spacing=8)
        self.add_device_button = _button("添加到我的设备", self._add_saved_device)
        self.rename_device_button = _button("重命名", self._rename_saved_device)
        self.remove_device_button = _button("移除", self._remove_saved_device)
        for button in (self.add_device_button, self.rename_device_button, self.remove_device_button):
            actions.addWidget(button)
        layout.addLayout(actions)
        self.saved_device_list.currentItemChanged.connect(self._select_saved_device)
        self.saved_device_list.itemClicked.connect(self._fill_saved_device)
        try:
            self._show_saved_devices(self.saved_devices.load())
        except ValueError as error:
            self._show_saved_devices({})
            self._show_saved_device_error(str(error))
        return group

    def _show_saved_devices(self, devices, selected=""):
        self.saved_device_list.setVisible(bool(devices))
        self.saved_device_note.setText("尚未添加设备。" if not devices else "")
        self.saved_device_note.setVisible(not devices)
        with QSignalBlocker(self.saved_device_list):
            self.saved_device_list.clear()
            for device_id, name in sorted(devices.items(), key=lambda item: (item[1].casefold() or item[0], item[0])):
                label = f"{name}（{device_id}）" if name else device_id
                item = QListWidgetItem(label)
                item.setData(Qt.ItemDataRole.UserRole, (device_id, name))
                self.saved_device_list.addItem(item)
                if device_id == selected:
                    self.saved_device_list.setCurrentItem(item)
        self._update_saved_device_actions()

    def _show_saved_device_error(self, message):
        self.saved_device_note.setText(message)
        self.saved_device_note.show()

    def _update_saved_device_actions(self):
        has_selection = self.saved_device_list.currentItem() is not None
        self.rename_device_button.setEnabled(has_selection)
        self.remove_device_button.setEnabled(has_selection)

    def _select_saved_device(self, current, _previous):
        self._update_saved_device_actions()
        self._fill_saved_device(current)

    def _fill_saved_device(self, item):
        if item is not None:
            device_id, _ = item.data(Qt.ItemDataRole.UserRole)
            self.peer_id.setText(device_id)

    def _add_saved_device(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("添加到我的设备")
        form = QFormLayout(dialog)
        device_id = QLineEdit(normalize_remote_device_id(self.peer_id.text()))
        device_id.setPlaceholderText("对方 OminiDesk 显示的设备 ID")
        device_id.setMaxLength(32)
        name = QLineEdit()
        name.setMaxLength(MAX_DEVICE_NAME_LENGTH)
        form.addRow("设备 ID", device_id)
        form.addRow("设备名称（可选）", name)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setEnabled(bool(normalize_remote_device_id(device_id.text())))
        device_id.textChanged.connect(lambda value: save.setEnabled(bool(normalize_remote_device_id(value))))
        form.addRow(buttons)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        value, label = device_id.text(), name.text()
        dialog.deleteLater()
        if accepted and self._save_device(value, label):
            self._fill_saved_device(self.saved_device_list.currentItem())

    def _rename_saved_device(self):
        if item := self.saved_device_list.currentItem():
            device_id, name = item.data(Qt.ItemDataRole.UserRole)
            value, accepted = QInputDialog.getText(self, "重命名设备", "设备名称（可选）", text=name)
            if accepted:
                self._save_device(device_id, value)

    def _remove_saved_device(self):
        if item := self.saved_device_list.currentItem():
            device_id, _ = item.data(Qt.ItemDataRole.UserRole)
            self._save_device(device_id, None)

    def _save_device(self, device_id, name):
        try:
            devices = self.saved_devices.update(device_id, name)
        except (OSError, ValueError) as error:
            self._show_saved_device_error(str(error))
            return False
        self._show_saved_devices(devices, device_id)
        return True

    @staticmethod
    def _credential_label(name):
        label = QLabel("—")
        label.setAccessibleName(name)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    def showEvent(self, event):
        super().showEvent(event)
        if not self._changing_fullscreen:
            QTimer.singleShot(0, self._refresh_visible)

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._changing_fullscreen:
            return
        self._view_generation += 1
        self._refresh_on_idle = False
        if self._worker is not None:
            self._worker.requestInterruption()
        self._auto_connect.stop()
        self.peer_code.clear()
        self.peer_id.clear()
        self._restore_window()

    def _update_buttons(self):
        idle = not self._closing and self._worker is None
        code = self.peer_code.text().strip()
        valid = normalize_remote_device_id(self.peer_id.text()) and (not code or normalize_remote_code(code))
        self.connect_button.setEnabled(bool(idle and self._engine_ready and valid and not self.host.is_active()))
        self.connect_button.setText("连接" if code else "请求对方确认")
        self.retry_button.setEnabled(idle)
        self.migrate_button.setEnabled(idle)
        self.code_button.setEnabled(idle and bool(self._receiver_id))

    def _peer_id_changed(self):
        self.peer_code.clear()
        self._update_buttons()

    def _queue_auto_connect(self):
        self._auto_connect.stop()
        self._update_buttons()
        if self.isVisible() and self.connect_button.isEnabled() and normalize_remote_code(self.peer_code.text()):
            self._auto_connect.start()

    def _refresh_visible(self):
        if (self._closing or not self.isVisible() or not self.session.isHidden() or self._receiver_id
                or not self.migrate_button.isHidden() or not self.retry_button.isHidden()):
            return
        if self._worker is not None:
            self._refresh_on_idle = True
        else:
            self._prepare()

    def _run_visible(self, action, on_success, progress, failure):
        if not self.isVisible() or self._closing or self._worker is not None:
            return
        generation = self._view_generation
        self._worker_generation = generation

        def work(worker):
            try:
                return action(worker)
            except ReceiverInUse:
                raise
            except (OSError, RuntimeError, ValueError):
                raise ValueError(failure) from None

        def completed(result):
            if generation == self._view_generation and self.isVisible():
                on_success(result)

        self._run(work, completed, progress)

    def _operation_failed(self, message):
        if self._closing or self._worker_generation != self._view_generation or not self.isVisible():
            return
        self.status.setText(message)
        self.retry_button.show()

    def _operation_finished(self):
        super()._operation_finished()
        self._queue_auto_connect()
        if self._refresh_on_idle:
            self._refresh_on_idle = False
            self._refresh_visible()

    def _prepare(self, *, allow_reconfigure=False):
        from remote_desktop import ReceiverConfigurationRequired

        self._receiver_started = True

        def prepare(worker):
            if self.client.load_settings() is None:
                return None, False
            self.client.ensure_client(cancelled=worker.isInterruptionRequested)
            if worker.isInterruptionRequested():
                return "", False
            try:
                self.client.prepare_receiver(allow_reconfigure=allow_reconfigure)
            except ReceiverConfigurationRequired:
                return "", True
            for attempt in range(5):
                if worker.isInterruptionRequested():
                    break
                if device_id := self.client.get_local_id():
                    return device_id, False
                if attempt < 4:
                    worker.msleep(550)
            return "", False

        def prepared(result):
            device_id, needs_consent = result
            if device_id is None:
                self.status.setText("此版本尚未接入远程服务，请联系提供安装包的人员。")
                self.retry_button.show()
                return
            self._engine_ready = True
            if needs_consent:
                self.status.setText("开启本机接收前，请确认更新现有的接收方式。")
                self.migrate_button.show()
            elif device_id:
                self._receiver_id = device_id
                self.local_id.setText(device_id)
                self.status.clear()
            else:
                self.status.setText("暂时无法获取本机信息，请稍后重试。")
                self.retry_button.show()

        self._run_visible(prepare, prepared, "正在准备远程控制…", "暂时无法启动远程控制，请稍后重试。")

    def _confirm_configuration(self):
        if QMessageBox.question(
            self, "开启本机接收", "将应用 OminiDesk 接收配置。持有效一次性验证码的人可以连接。仅提供 ID 的请求需要你在本机批准。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.migrate_button.hide()
            self._prepare(allow_reconfigure=True)

    def _retry_receive(self):
        self.retry_button.hide()
        self._refresh_visible()

    def _open_code(self):
        try:
            self.client.open_client()
        except (OSError, RuntimeError, ValueError):
            self.status.setText("暂时无法打开 RustDesk，请稍后重试。")
        else:
            self.status.setText("在 RustDesk 的「一次性密码」旁查看或更换验证码。")

    def connect_peer(self):
        if not self.connect_button.isEnabled() or not self.isVisible() or self.host.is_active():
            return
        peer = normalize_remote_device_id(self.peer_id.text())
        code = normalize_remote_code(self.peer_code.text())
        self._auto_connect.stop()
        self.peer_code.clear()
        if peer.casefold() == self._receiver_id.casefold():
            self.status.setText("请输入对方的设备 ID。")
            return
        self.session_title.setText("远程会话")
        try:
            self.host.start(self.client, peer, code=code or None)
        except (OSError, RuntimeError, ValueError):
            self.status.setText("暂时无法打开远程会话，请稍后重试。")

    def _session_changed(self, active):
        self.handoff_button.hide()
        if active:
            self.session_result.hide()
            self._auto_connect.stop()
            self.peer_code.clear()
        else:
            self._restore_window()
        self.home.setVisible(not active)
        self.session.setVisible(active)
        self._update_buttons()
        if not active and self.isVisible():
            self.peer_id.setFocus()
            self._refresh_visible()

    def _show_session_result(self, message):
        # Refreshing the receiving credentials has its own, independent status.
        self.session_result.setText(message)
        self.session_result.show()

    def _handoff(self):
        if QMessageBox.question(
            self, "交由 RustDesk 管理",
            "此次远程连接可能仍在运行。停止跟踪后，请在 RustDesk 中检查并结束连接。现在停止跟踪？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes:
            self.host.handoff()

    def _toggle_fullscreen(self):
        if self._fullscreen is not None:
            self._restore_window()
        elif not self.session.isHidden():
            window = self.window()
            header = self.layout().itemAt(0).widget()
            sidebar = getattr(window, "sidebar", None)
            visible_chrome = [item for item in (header, sidebar) if item is not None and not item.isHidden()]
            self._fullscreen = (window, window.windowState(), self.layout().contentsMargins(), visible_chrome)
            self._changing_fullscreen = True
            try:
                for item in visible_chrome:
                    item.hide()
                self.layout().setContentsMargins(4, 2, 4, 2)
                self._escape.setEnabled(True)
                self.fullscreen_button.setText("退出全屏")
                self.fullscreen_button.setToolTip("退出全屏（Esc）")
                window.showFullScreen()
            finally:
                self._changing_fullscreen = False

    def _restore_window(self):
        if self._fullscreen is None:
            return
        window, state, margins, chrome = self._fullscreen
        self._fullscreen = None
        self._changing_fullscreen = True
        try:
            window.setWindowState(state)
            for item in chrome:
                item.show()
            self.layout().setContentsMargins(margins)
            self._escape.setEnabled(False)
            self.fullscreen_button.setText("全屏")
            self.fullscreen_button.setToolTip("")
        finally:
            self._changing_fullscreen = False

    def stop(self):
        if self._closing:
            return
        preparing = self._worker.done if self._worker is not None else None
        super().stop()
        self._auto_connect.stop()
        self.peer_code.clear()
        self._restore_window()
        self.host.close_session()
        if self._receiver_started:
            def shutdown(_):
                if preparing is not None:
                    preparing.wait()
                self.client.stop_receiver()

            self._shutdown_worker = _DeviceWorker(shutdown, None, self)
            self._shutdown_worker.start()


# Retain the module's earlier public page name for existing callers.
RustDeskPage = OminiDeskPage
