"""Installation center for the existing local package and GitHub updates."""
from pathlib import Path
import threading

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QGroupBox, QHBoxLayout, QLabel, QMessageBox,
    QProgressDialog, QPushButton, QVBoxLayout,
)

from delta_package import BaselineMismatch, DeltaError, read_delta, verify_tree
from updater import Delta, GitHubUpdater, UpdateCancelled, UpdateError, find_local_installer, local_installer, version_tuple


class InstallCenter(QDialog):
    def __init__(self, version, path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("安装与更新")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumWidth(460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        version_label = QLabel(f"当前版本 v{version}")
        version_label.setObjectName("sectionTitle")
        layout.addWidget(version_label)

        local = QGroupBox("本地安装包")
        local_layout = QVBoxLayout(local)
        detail = QLabel(path.name if path else "选择当前版本或新版安装包，校验文件需放在同一目录。")
        detail.setObjectName("muted")
        detail.setTextFormat(Qt.TextFormat.PlainText)
        detail.setWordWrap(True)
        if path:
            detail.setToolTip(str(path))
        local_layout.addWidget(detail)
        local_buttons = QHBoxLayout()
        self.local_button = QPushButton("使用已有安装包" if path else "选择安装包…")
        self.local_button.setObjectName("primary")
        local_buttons.addWidget(self.local_button)
        self.choose_button = QPushButton("选择其他安装包…", local)
        self.choose_button.setVisible(path is not None)
        local_buttons.addWidget(self.choose_button)
        local_buttons.addStretch()
        local_layout.addLayout(local_buttons)
        layout.addWidget(local)

        online = QGroupBox("GitHub 更新")
        online_layout = QVBoxLayout(online)
        description = QLabel("有增量更新时，下载完成后会自动重启工具箱。完整安装包会在安装前询问。")
        description.setObjectName("muted")
        description.setWordWrap(True)
        online_layout.addWidget(description)
        self.github_button = QPushButton("检查更新并重启")
        online_layout.addWidget(self.github_button, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(online)

        close_button = QPushButton("关闭")
        close_button.clicked.connect(self.reject)
        layout.addWidget(close_button, alignment=Qt.AlignmentFlag.AlignRight)


class UpdateWorker(QThread):
    release_found = Signal(str)
    phase_changed = Signal(str)
    progress = Signal(int, int)

    def __init__(self, version, directory, parent=None, *, local_path=None, check_only=False, delta_root=None):
        super().__init__(parent)
        self.version = version
        self.directory = directory
        self.local_path = local_path
        self.delta_root = delta_root
        self.check_only = check_only
        self.checked = False
        self.available_version = ""
        self.cancel = threading.Event()
        self.result = None
        self.error = ""
        self.fallback_reason = ""

    def run(self):
        client = None
        try:
            if self.local_path is not None:
                self.result = local_installer(self.local_path, self.version)
                return
            client = GitHubUpdater(self.version, "")
            release = client.check()
            self.checked = True
            self.available_version = release.version if release else ""
            if release and not self.check_only and not self.cancel.is_set():
                self.release_found.emit(release.version)
                self.result = self.download_release(client, release)
        except UpdateCancelled:
            self.cancel.set()
        except (UpdateError, DeltaError) as error:
            self.error = str(error)
        except Exception:
            self.error = ("读取本地安装包失败，请检查文件后重试。" if self.local_path is not None
                          else "更新失败，请检查网络和磁盘空间后重试。")
        finally:
            if client:
                client.close()

    def download_release(self, client, release):
        if release.from_version and self.delta_root is not None:
            from delta_apply import prefer_full_update
            if prefer_full_update(self.delta_root, release.from_version, release.version):
                self.fallback_reason = "上次增量更新未能完成，已选用完整安装包。"
            else:
                self.phase_changed.emit(f"正在下载增量更新 v{release.version}…")
                patch = client.download(release, self.directory, self.cancel, self.progress.emit)
                self.phase_changed.emit("正在核对更新内容和已安装的文件…")
                manifest = read_delta(patch.path, patch.from_version, patch.version, verify_payload=True)
                try:
                    verify_tree(self.delta_root, manifest, "before")
                    return patch
                except BaselineMismatch:
                    self.fallback_reason = "本机程序文件与增量版本不匹配，已选用完整安装包。"
        release = release.full or release
        self.phase_changed.emit(self.fallback_reason + f"正在下载完整安装包 v{release.version}…")
        return client.download(release, self.directory, self.cancel, self.progress.emit)


class DesktopUpdateController(QObject):
    install_requested = Signal(object)
    status_changed = Signal(str, str)

    def __init__(self, version, directory, parent=None, *, delta_root=None):
        super().__init__(parent)
        self.version = version
        self.directory = Path(directory)
        self.delta_root = delta_root
        self.worker = None
        self.status_worker = None
        self.progress = None
        self.message = None
        self.center = None
        self.stopping = False

    def workers(self):
        return (self.worker, self.status_worker)

    @Slot()
    def check_status(self):
        if self.worker or self.status_worker or self.stopping:
            return
        worker = UpdateWorker(self.version, None, self, check_only=True)
        self.status_worker = worker
        worker.finished.connect(self.status_finished)
        worker.start()

    @Slot()
    def status_finished(self):
        worker = self.status_worker
        self.status_worker = None
        worker.deleteLater()
        if not self.stopping and not worker.cancel.is_set():
            self.publish_status(worker)

    def publish_status(self, worker):
        status = "unknown"
        if worker.checked:
            status = "available" if worker.available_version else "current"
        self.status_changed.emit(status, worker.available_version)

    @Slot()
    def open_install_center(self):
        if self.worker or self.message or self.center or self.stopping:
            return
        path = find_local_installer(self.version)
        center = InstallCenter(self.version, path, self.parent())
        self.center = center
        center.local_button.clicked.connect(
            lambda: self.verify_local(path) if path else self.choose_local())
        center.choose_button.clicked.connect(lambda: self.choose_local(path.parent if path else None))
        center.github_button.clicked.connect(self.start)
        center.finished.connect(lambda _result: self.close_install_center(center))
        center.open()

    def close_install_center(self, center):
        if self.center is center:
            self.center = None
        center.deleteLater()

    def choose_local(self, directory=None):
        filename, _ = QFileDialog.getOpenFileName(
            self.center, "选择 Omini 安装包", str(directory or Path.home()), "Windows 安装包 (*.exe)")
        if filename:
            self.verify_local(Path(filename))

    def verify_local(self, path):
        if self.worker or self.message or self.stopping:
            return
        if self.center:
            self.center.reject()
        worker = UpdateWorker(self.version, None, self, local_path=path)
        self.start_worker(worker, "正在校验本地安装包…")

    @Slot()
    def start(self):
        if self.worker or self.message or self.stopping:
            return
        if self.center:
            self.center.reject()
        if self.status_worker:
            self.status_worker.cancel.set()
        worker = UpdateWorker(self.version, self.directory / "downloads", self, delta_root=self.delta_root)
        self.start_worker(worker, "正在检查 GitHub 正式发布…")

    def start_worker(self, worker, label):
        self.worker = worker
        worker.release_found.connect(self.show_download)
        worker.phase_changed.connect(self.show_phase)
        worker.progress.connect(self.show_progress)
        worker.finished.connect(self.finished)

        progress = QProgressDialog(label, "取消", 0, 0, self.parent())
        progress.setWindowTitle("安装与更新")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumWidth(365)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.canceled.connect(worker.cancel.set)
        self.progress = progress
        progress.show()
        worker.start()

    @Slot(str)
    def show_download(self, version):
        if self.progress and self.worker and not self.worker.cancel.is_set():
            self.status_changed.emit("available", version)

    @Slot(str)
    def show_phase(self, label):
        if self.progress and self.worker and not self.worker.cancel.is_set():
            self.progress.setRange(0, 0)
            self.progress.setLabelText(label)

    @Slot(int, int)
    def show_progress(self, done, total):
        if self.progress and self.worker and not self.worker.cancel.is_set():
            self.progress.setRange(0, total)
            self.progress.setValue(done)

    @Slot()
    def finished(self):
        worker = self.worker
        self.worker = None
        cancelled = worker.cancel.is_set() or bool(self.progress and self.progress.wasCanceled())
        self.close_progress()
        worker.deleteLater()
        if self.stopping or cancelled:
            return
        if worker.local_path is None:
            self.publish_status(worker)
        if worker.error:
            title = "本地安装包校验失败" if worker.local_path is not None else "更新失败"
            self.show_message(QMessageBox.Icon.Warning, title, worker.error)
        elif worker.local_path is not None:
            target = worker.result.version
            action = (f"升级到 v{target}" if version_tuple(target) > version_tuple(self.version)
                      else f"重新安装 v{target}")
            self.show_message(QMessageBox.Icon.Information, "本地安装包已准备好",
                              f"已核对 v{target} 安装包的完整性。现在退出工具箱并{action}？",
                              worker.result)
        elif worker.result is None:
            self.show_message(QMessageBox.Icon.Information, "暂无更新",
                              f"当前版本 v{self.version}，GitHub 暂无更新的正式版本。")
        elif isinstance(worker.result, Delta):
            self.install_requested.emit(worker.result)
        else:
            self.show_message(QMessageBox.Icon.Information, "更新已准备好",
                              worker.fallback_reason + f"已下载并校验 v{worker.result.version}。现在退出工具箱并运行安装程序？",
                              worker.result)

    def show_message(self, icon, title, text, artifact=None):
        dialog = QMessageBox(icon, title, text, parent=self.parent())
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        if artifact is not None:
            dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            dialog.button(QMessageBox.StandardButton.Yes).setText("退出并安装")
            dialog.button(QMessageBox.StandardButton.No).setText("稍后")
            dialog.setDefaultButton(QMessageBox.StandardButton.No)
            dialog.setEscapeButton(QMessageBox.StandardButton.No)
        else:
            dialog.setStandardButtons(QMessageBox.StandardButton.Ok)

        def dismissed(result):
            self.message = None
            dialog.deleteLater()
            if artifact is not None and result == QMessageBox.StandardButton.Yes and not self.stopping:
                self.install_requested.emit(artifact)

        dialog.finished.connect(dismissed)
        self.message = dialog
        dialog.open()

    def close_progress(self):
        if self.progress:
            self.progress.hide()
            self.progress.deleteLater()
            self.progress = None

    def stop(self):
        self.stopping = True
        for worker in self.workers():
            if worker:
                worker.cancel.set()
        self.close_progress()
        if self.center:
            self.center.reject()
        if self.message:
            self.message.reject()
