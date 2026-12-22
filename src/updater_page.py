"""Check for desktop updates and download only the version the user accepts."""
from pathlib import Path
import threading

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout

from delta_apply import prefer_full_update
from delta_package import BaselineMismatch, DeltaError, read_delta, verify_tree
from updater import ProUpdater as GitHubUpdater, UpdateCancelled, UpdateError


class UpdateDialog(QDialog):
    def __init__(self, version, parent=None):
        super().__init__(parent)
        self.release = None
        self.setWindowTitle("软件更新")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumWidth(350)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(12)
        current = QLabel(f"当前版本 v{version}")
        current.setObjectName("sectionTitle")
        layout.addWidget(current)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.hide()
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)

        buttons = QHBoxLayout()
        buttons.addStretch()
        self.install_button = QPushButton("立即更新")
        self.install_button.setObjectName("primary")
        self.install_button.setAutoDefault(False)
        self.install_button.hide()
        buttons.addWidget(self.install_button)
        self.check_button = QPushButton("检查更新")
        self.check_button.setObjectName("primary")
        self.check_button.setAutoDefault(False)
        buttons.addWidget(self.check_button)
        self.dismiss_button = QPushButton("稍后")
        self.dismiss_button.setAutoDefault(False)
        self.dismiss_button.clicked.connect(self.reject)
        self.dismiss_button.hide()
        buttons.addWidget(self.dismiss_button)
        layout.addLayout(buttons)

    def set_status(self, text):
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def checking(self):
        self.set_status("正在检查更新…")
        self.check_button.setEnabled(False)

    def checked(self, release):
        self.release = release
        self.check_button.setEnabled(True)
        self.check_button.setVisible(release is None)
        self.install_button.setVisible(release is not None)
        self.dismiss_button.setText("稍后")
        self.dismiss_button.setVisible(release is not None)
        if release:
            self.set_status(f"新版本 v{release.version}")
            self.dismiss_button.setFocus()
        else:
            self.set_status("已是最新版本")

    def downloading(self):
        self.install_button.hide()
        self.dismiss_button.setText("取消")
        self.progress.setRange(0, 0)
        self.progress.show()
        self.set_status(f"正在下载 v{self.release.version}…")

    def failed(self, error):
        self.release = None
        self.set_status(error)
        self.progress.hide()
        self.install_button.hide()
        self.dismiss_button.hide()
        self.check_button.setEnabled(True)
        self.check_button.show()


class UpdateWorker(QThread):
    phase_changed = Signal(str)
    progress = Signal(int, int)

    def __init__(self, version, parent, *, release=None, directory=None, delta_root=None):
        super().__init__(parent)
        self.version = version
        self.release = release
        self.directory = directory
        self.delta_root = delta_root
        self.cancel = threading.Event()
        self.result = None
        self.error = ""

    def run(self):
        client = None
        try:
            client = GitHubUpdater(self.version, "")
            if not self.cancel.is_set():
                self.result = client.check() if self.release is None else self.download_release(client)
        except UpdateCancelled:
            self.cancel.set()
        except (UpdateError, DeltaError) as error:
            self.error = str(error)
        except Exception:
            self.error = "更新失败，请稍后重试。"
        finally:
            if client:
                client.close()

    def download_release(self, client):
        release = self.release
        if (release.from_version and self.delta_root is not None
                and not prefer_full_update(self.delta_root, release.from_version, release.version)):
            patch = client.download(release, self.directory, self.cancel, self.progress.emit)
            self.phase_changed.emit("正在校验更新…")
            manifest = read_delta(patch.path, patch.from_version, patch.version, verify_payload=True)
            try:
                verify_tree(self.delta_root, manifest, "before")
                return patch
            except BaselineMismatch:
                pass  # Use the full installer for the same approved version.
        if self.cancel.is_set():
            raise UpdateCancelled("更新已取消。")
        self.phase_changed.emit(f"正在下载安装包 v{release.version}…")
        return client.download(release.full or release, self.directory, self.cancel, self.progress.emit)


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
        self.center = None
        self.stopping = False

    def workers(self):
        return (self.worker, self.status_worker)

    @Slot()
    def check_status(self):
        if self.worker or self.status_worker or self.stopping or self.center:
            return
        self.status_worker = UpdateWorker(self.version, self)
        self.status_worker.finished.connect(self.status_finished)
        self.status_worker.start()

    @Slot()
    def status_finished(self):
        worker = self.status_worker
        self.status_worker = None
        worker.deleteLater()
        if not self.stopping and not worker.cancel.is_set():
            self.publish_status(worker)

    def publish_status(self, worker):
        if worker.error:
            self.status_changed.emit("unknown", "")
        elif worker.result is None:
            self.status_changed.emit("current", "")
        else:
            self.status_changed.emit("available", worker.result.version)

    @Slot()
    def open_install_center(self):
        if self.center or self.stopping:
            return
        center = UpdateDialog(self.version, self.parent())
        self.center = center
        if self.worker:
            center.check_button.setEnabled(False)  # The previous dialog just cancelled a request.
        center.check_button.clicked.connect(self.check)
        center.install_button.clicked.connect(self.install)
        center.finished.connect(self.close_center)
        center.open()

    @Slot()
    def close_center(self):
        if self.worker:
            self.worker.cancel.set()
        center = self.center
        self.center = None
        center.deleteLater()

    @Slot()
    def check(self):
        if not self.center or self.worker or self.stopping or self.center.release:
            return
        if self.status_worker:
            self.status_worker.cancel.set()
        self.center.checking()
        self.start_worker(UpdateWorker(self.version, self))

    @Slot()
    def install(self):
        if not self.center or self.worker or self.stopping or not self.center.release:
            return
        self.center.downloading()
        self.start_worker(UpdateWorker(self.version, self, release=self.center.release,
                                       directory=self.directory / "downloads", delta_root=self.delta_root))

    def start_worker(self, worker):
        self.worker = worker
        worker.phase_changed.connect(self.show_phase)
        worker.progress.connect(self.show_progress)
        worker.finished.connect(self.finished)
        worker.start()

    @Slot(str)
    def show_phase(self, label):
        if self.center and self.worker and not self.worker.cancel.is_set():
            self.center.set_status(label)
            self.center.progress.setRange(0, 0)

    @Slot(int, int)
    def show_progress(self, done, total):
        if self.center and self.worker and not self.worker.cancel.is_set():
            self.center.progress.setRange(0, total)
            self.center.progress.setValue(done)

    @Slot()
    def finished(self):
        worker = self.worker
        self.worker = None
        worker.deleteLater()
        if self.stopping or not self.center:
            return
        if worker.cancel.is_set():
            self.center.check_button.setEnabled(True)
            return
        if worker.release is None:
            self.publish_status(worker)
        if worker.error:
            self.center.failed(worker.error)
        elif worker.release is None:
            self.center.checked(worker.result)
        else:
            self.center.accept()
            self.install_requested.emit(worker.result)

    def stop(self):
        self.stopping = True
        for worker in self.workers():
            if worker:
                worker.cancel.set()
        if self.center:
            self.center.reject()
