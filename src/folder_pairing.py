"""Isolated Syncthing engine and explicitly paired local folders."""
from __future__ import annotations

import copy
import hashlib
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import tempfile
from threading import RLock
from time import monotonic, sleep
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree
import zipfile

from PySide6.QtCore import QLockFile
import requests

from assistant_data import atomic_bytes
from cli_proxy_engine import _cancel_check, _download_archive, _verify_windows_x64


class _SyncthingRelease:
    version = "2.1.7"
    size = 14_281_765
    sha256 = "3ce7da770f546a8d02b65b2e7ee31f2a3b8b7c3f990ede045590cca4172ecfe1"
    executable_sha256 = "cd9aea20afda2b9bdba5aff2e6ac964ed5c2e741ed4ceb48ad9e1be096ca7891"
    archive_url = (
        "https://github.com/syncthing/syncthing/releases/download/v2.1.7/"
        "syncthing-windows-amd64-v2.1.7.zip"
    )


_ENGINE_SIZE_LIMIT = 100 * 1024 * 1024
_FOLDER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_DEVICE_ID = re.compile(r"[A-Z2-7]{56}")
_REST_ROOT = "/rest/"
_LOCAL_NEEDS = ("needBytes", "needTotalItems", "needDeletes")
_REMOTE_NEEDS = ("needBytes", "needItems", "needDeletes")


def _install_syncthing(directory: Path, progress, cancelled) -> Path:
    release = _SyncthingRelease()
    destination = directory / release.version
    executable = destination / "syncthing.exe"
    if executable.is_file():
        _verify_syncthing(executable, release.executable_sha256)
        return executable
    if os.name != "nt":
        raise ValueError("自动安装同步引擎适用于 Windows x64。")
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".syncthing-", dir=directory) as working:
        root = Path(working)
        archive_path = root / "syncthing.zip"
        _download_archive(release, archive_path, "", progress, cancelled)
        _cancel_check(cancelled)
        staged = root / "ready"
        staged.mkdir()
        try:
            with zipfile.ZipFile(archive_path) as archive:
                files = [member for member in archive.infolist() if not member.is_dir()]
                binaries = [member for member in files if member.filename.replace("\\", "/").split("/")[-1] == "syncthing.exe"]
                if len(binaries) != 1 or not 0 < binaries[0].file_size <= _ENGINE_SIZE_LIMIT:
                    raise ValueError("官方同步引擎压缩包缺少有效的 Windows x64 程序。")
                with archive.open(binaries[0]) as source, (staged / "syncthing.exe").open("wb") as target:
                    while chunk := source.read(256 * 1024):
                        _cancel_check(cancelled)
                        target.write(chunk)
                license_file = next(
                    (member for member in files if member.filename.split("/")[-1].lower() in ("license", "license.txt")),
                    None,
                )
                if license_file is not None and license_file.file_size <= 1024 * 1024:
                    (staged / "LICENSE.txt").write_bytes(archive.read(license_file))
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError):
            raise ValueError("无法解压官方同步引擎。") from None
        _verify_syncthing(staged / "syncthing.exe", release.executable_sha256)
        (staged / "release.txt").write_text(
            f"Syncthing v{release.version}\n{release.archive_url}\nSHA256: {release.sha256}\n",
            encoding="utf-8",
        )
        _cancel_check(cancelled)
        staged.rename(destination)
    return executable


def _verify_syncthing(executable: Path, expected: str) -> None:
    with executable.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError("同步引擎程序的 SHA-256 校验失败，已有文件已保留。")
    _verify_windows_x64(executable)


def _device_id(value: str) -> str:
    compact = "".join(value.split()).replace("-", "").upper()
    if not _DEVICE_ID.fullmatch(compact):
        raise ValueError("请填写有效的 Syncthing 设备 ID。")
    return "-".join(compact[index:index + 7] for index in range(0, len(compact), 7))


def _folder_id(value: str) -> str:
    value = value.strip()
    if not _FOLDER_ID.fullmatch(value):
        raise ValueError("文件夹 ID 需以字母或数字开头，使用 1–64 位字母、数字、点、下划线或连字符。")
    return value


def _device_address(value: str) -> str:
    value = value.strip()
    if value == "dynamic":
        return value
    try:
        address = urlsplit(value)
        if (address.scheme in ("tcp", "quic") and address.hostname and address.port
                and address.username is None and not address.path and not address.query and not address.fragment
                and not any(char.isspace() for char in value)):
            return value
    except ValueError:
        pass
    raise ValueError("设备地址应为 dynamic，或 tcp://主机:端口、quic://主机:端口。")


def _local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as stream:
        stream.bind(("127.0.0.1", 0))
        return stream.getsockname()[1]


def _overlap(left: Path, right: Path) -> bool:
    return left.is_relative_to(right) or right.is_relative_to(left)


def _element_value(element, name: str, value: str) -> None:
    child = element.find(name)
    if child is None:
        child = ElementTree.SubElement(element, name)
    child.text = value


def _has_pending_work(report: dict, keys: tuple[str, ...]) -> bool | None:
    counts = [report.get(key) for key in keys]
    if any(type(count) is not int or count < 0 for count in counts):
        return None
    return any(counts)


class FolderPairingService:
    """One managed Syncthing process. Call blocking operations from a worker."""

    def __init__(self, root: Path, *, executable=None, gui_port=None, listen_port=None, local_only=False):
        for port in (gui_port, listen_port):
            if port is not None and (type(port) is not int or not 1 <= port <= 65535):
                raise ValueError("同步端口应为 1–65535 的整数。")
        self.root = Path(root).resolve()
        self.home = self.root / "syncthing"
        self.executable = Path(executable).resolve() if executable is not None else None
        self._requested_gui_port = gui_port
        self.gui_port = gui_port
        self.listen_port = listen_port
        self.local_only = local_only
        self._guard = RLock()
        self._lock = None
        self._process = None
        self._session = None
        self._device_id = ""

    def _running(self) -> bool:
        return self._process is not None and self._process.poll() is None and self._session is not None

    def auto_start_requested(self) -> bool:
        try:
            with (self.root / "auto-start").open("rb") as stream:
                return stream.read(3) == b"1\n"
        except FileNotFoundError:
            return False

    def _remember_start(self, enabled: bool) -> None:
        if self.auto_start_requested() != enabled:
            atomic_bytes(self.root / "auto-start", b"1\n" if enabled else b"0\n")

    def _environment(self):
        # Keep ambient user Syncthing locations, GUI credentials and debug listeners outside this instance.
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("ST")}
        env.update(STNODEFAULTFOLDER="1", STMONITORED="1")
        return env

    def _configure(self, executable: Path) -> str:
        self.home.mkdir(parents=True, exist_ok=True)
        path = self.home / "config.xml"
        created = not path.exists()
        if created:
            result = subprocess.run(
                [str(executable), "generate", f"--home={self.home}", "--no-port-probing"],
                cwd=self.home, env=self._environment(), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=False,
            )
            if result.returncode:
                raise RuntimeError("同步引擎未能生成本机设备身份。")
        original = path.read_bytes()
        try:
            configuration = ElementTree.fromstring(original)
        except ElementTree.ParseError:
            raise ValueError("同步配置文件已损坏，原文件已保留。") from None
        gui = configuration.find("gui")
        options = configuration.find("options")
        if configuration.tag != "configuration" or gui is None or options is None:
            raise ValueError("同步配置结构无效，原文件已保留。")
        if created:
            for folder in configuration.findall("folder"):
                configuration.remove(folder)
        gui.set("enabled", "true")
        gui.set("tls", "false")
        address = f"127.0.0.1:{self.gui_port}"
        _element_value(gui, "address", address)
        key = gui.findtext("apikey") or secrets.token_urlsafe(32)
        _element_value(gui, "apikey", key)
        _element_value(options, "urAccepted", "-1")
        _element_value(options, "crashReportingEnabled", "false")
        _element_value(options, "autoUpgradeIntervalH", "0")
        if self.local_only:
            for option in ("localAnnounceEnabled", "globalAnnounceEnabled", "relaysEnabled", "natEnabled"):
                _element_value(options, option, "false")
        if self.listen_port is not None:
            for previous in options.findall("listenAddress"):
                options.remove(previous)
            host = "127.0.0.1" if self.local_only else "0.0.0.0"
            _element_value(options, "listenAddress", f"tcp://{host}:{self.listen_port}")
        updated = ElementTree.tostring(configuration, encoding="utf-8", xml_declaration=True)
        if updated != original:
            atomic_bytes(path, updated)
        return key

    def start(self, progress=None, cancelled=None, *, remember=True) -> dict:
        with self._guard:
            if self._running() and self._device_id:
                result = self.status()
                if remember:
                    self._remember_start(True)
                return result
            self._release_process()
            self.root.mkdir(parents=True, exist_ok=True)
            lock = QLockFile(str(self.root / "engine.lock"))
            lock.setStaleLockTime(0)
            if not lock.tryLock(0):
                raise RuntimeError("另一个工具箱窗口正在使用这个同步配置。")
            self._lock = lock
            try:
                _cancel_check(cancelled)
                executable = self.executable or _install_syncthing(self.root / "engine", progress, cancelled)
                if not executable.is_file():
                    raise ValueError("找不到同步引擎程序。")
                _cancel_check(cancelled)
                self.gui_port = self._requested_gui_port or _local_port()
                if self.local_only and self.listen_port is None:
                    self.listen_port = _local_port()
                key = self._configure(executable)
                _cancel_check(cancelled)
                self._session = requests.Session()
                self._session.trust_env = False
                self._session.headers["X-API-Key"] = key
                self._process = subprocess.Popen(
                    [str(executable), "serve", f"--home={self.home}",
                     f"--gui-address=127.0.0.1:{self.gui_port}", "--no-browser", "--no-restart",
                     "--no-upgrade", "--no-port-probing", "--log-file=-"],
                    cwd=self.home, env=self._environment(), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                deadline = monotonic() + 15
                while monotonic() < deadline and self._running():
                    _cancel_check(cancelled)
                    try:
                        status = self._api("GET", "system/status", timeout=1)
                        gui = self._api("GET", "config/gui", timeout=1)
                    except RuntimeError:
                        sleep(0.10)
                        continue
                    if gui.get("address") != f"127.0.0.1:{self.gui_port}":
                        raise RuntimeError("同步引擎没有绑定到专用本机管理端口。")
                    self._device_id = _device_id(status.get("myID", ""))
                    result = self.status()
                    if remember:
                        self._remember_start(True)
                    return result
                raise RuntimeError("同步引擎未启动或本机管理接口未响应，请检查占用端口后重试。")
            except subprocess.TimeoutExpired:
                self._release_process()
                raise RuntimeError("同步引擎初始化超时。") from None
            except BaseException:
                self._release_process()
                raise

    def _api(self, method: str, action: str, *, params=None, payload=None, timeout=4):
        if not self._running():
            raise RuntimeError("请先启动同步引擎。")
        address = f"http://127.0.0.1:{self.gui_port}{_REST_ROOT}{action}"
        try:
            with self._session.request(method, address, params=params, json=payload,
                                       allow_redirects=False, timeout=(1, timeout)) as response:
                if not 200 <= response.status_code < 300:
                    raise RuntimeError(f"同步引擎拒绝了本机请求（HTTP {response.status_code}）。")
                return response.json() if method == "GET" else None
        except (requests.RequestException, ValueError):
            raise RuntimeError("同步引擎本机接口连接或返回数据异常。") from None

    def _release_process(self):
        process = self._process
        try:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        finally:
            self._process = None
            if self._session is not None:
                self._session.close()
                self._session = None
            if self._lock is not None:
                self._lock.unlock()
                self._lock = None

    def stop(self, *, remember=False) -> None:
        with self._guard:
            try:
                if remember:
                    self._remember_start(False)
            finally:
                try:
                    if self._running() and self._device_id:
                        self._api("POST", "system/shutdown", timeout=2)
                        self._process.wait(4)
                except (RuntimeError, subprocess.TimeoutExpired):
                    pass
                finally:
                    self._release_process()

    def _pending(self) -> list[dict]:
        pending = []
        for folder_id, offer in self._api("GET", "cluster/pending/folders").items():
            for device_id, device in offer.get("offeredBy", {}).items():
                if not device.get("receiveEncrypted") and not device.get("remoteEncrypted"):
                    pending.append({
                        "folder_id": folder_id, "device_id": device_id, "label": device.get("label", ""),
                    })
        return pending

    def _folder_state(self, folder_id: str, local: dict, peer_ids: list[str], connections: dict) -> str:
        local_state = local.get("state")
        if local_state == "error" or local.get("pullErrors", 0) > 0:
            return "error"
        if not peer_ids:
            return "unshared"
        connected = [connections.get(peer, {}).get("connected") for peer in peer_ids]
        if any(state is False for state in connected):
            return "peer-offline"
        if local_state and local_state != "idle":
            return local_state
        if local_state != "idle" or not all(state is True for state in connected):
            return "unconfirmed"
        local_pending = _has_pending_work(local, _LOCAL_NEEDS)
        if local_pending:
            return "waiting-receive"
        confirmed = local_pending is False
        for peer in peer_ids:
            try:
                remote = self._api("GET", "db/completion", params={"folder": folder_id, "device": peer})
            except RuntimeError:
                confirmed = False
                continue
            if not isinstance(remote, dict) or remote.get("remoteState") != "valid":
                confirmed = False
                continue
            remote_pending = _has_pending_work(remote, _REMOTE_NEEDS)
            completion = remote.get("completion")
            if remote_pending or (type(completion) in (int, float) and 0 <= completion < 100):
                return "waiting-send"
            confirmed = confirmed and remote_pending is False and completion == 100
        return "up-to-date" if confirmed else "unconfirmed"

    def status(self) -> dict:
        with self._guard:
            result = {"running": False, "device_id": self._device_id, "folders": [],
                      "pending": [], "pending_devices": [], "devices": []}
            if not self._running():
                return result
            result["running"] = True
            config = self._api("GET", "config")
            connections = self._api("GET", "system/connections").get("connections", {})
            for device in config.get("devices", []):
                device_id = device["deviceID"]
                if device_id == self._device_id:
                    continue
                connection = connections.get(device_id, {})
                result["devices"].append({
                    "id": device_id, "name": device.get("name", ""), "connected": bool(connection.get("connected")),
                    "address": connection.get("address", ""),
                })
            for device_id, device in self._api("GET", "cluster/pending/devices").items():
                result["pending_devices"].append({
                    "device_id": device_id, "name": device.get("name", ""), "address": device.get("address", ""),
                })
            result["pending"] = self._pending()
            for folder in config.get("folders", []):
                folder_id = folder["id"]
                peer_ids = [entry["deviceID"] for entry in folder.get("devices", [])
                            if entry["deviceID"] != self._device_id]
                paused = bool(folder.get("paused"))
                error = ""
                info = {}
                if not paused:
                    try:
                        info = self._api("GET", "db/status", params={"folder": folder_id})
                    except RuntimeError:
                        error = "暂时无法读取文件夹状态。"
                    if not isinstance(info, dict):
                        info = {}
                pull_errors = int(info.get("pullErrors", 0))
                if pull_errors:
                    error = f"{pull_errors} 个项目同步出错。"
                state = "paused" if paused else self._folder_state(folder_id, info, peer_ids, connections)
                result["folders"].append({
                    "id": folder_id, "label": folder.get("label", ""), "path": folder.get("path", ""),
                    "state": state, "paused": paused, "devices": peer_ids,
                    "need_files": int(info.get("needFiles", 0)), "local_files": int(info.get("localFiles", 0)),
                    "pull_errors": pull_errors, "error": error,
                })
            return result

    def _add_to_config(self, config, device_id: str, name: str, address: str) -> None:
        if device_id == self._device_id:
            raise ValueError("请选择另一台设备的 ID。")
        address = _device_address(address)
        devices = config["devices"]
        existing = next((device for device in devices if device["deviceID"] == device_id), None)
        if existing is None:
            existing = copy.deepcopy(config["defaults"]["device"])
            existing.update(deviceID=device_id, addresses=[address], introducer=False, autoAcceptFolders=False)
            devices.append(existing)
        elif address != "dynamic":
            existing["addresses"] = [address]
        if name.strip():
            existing["name"] = name.strip()

    def add_device(self, device_id, *, name="", address="dynamic") -> None:
        with self._guard:
            config = self._api("GET", "config")
            self._add_to_config(config, _device_id(device_id), name, address)
            self._api("PUT", "config", payload=config)

    def pair(self, device_id, path, folder_id, *, label="", name="", address="dynamic") -> None:
        with self._guard:
            device_id, folder_id = _device_id(device_id), _folder_id(folder_id)
            selected = Path(path).expanduser()
            if not selected.is_absolute() or not selected.is_dir():
                raise ValueError("请选择已存在的本地文件夹。")
            selected = selected.resolve()
            if _overlap(selected, self.root):
                raise ValueError("同步文件夹不可包含或位于本机同步配置目录。")
            config = self._api("GET", "config")
            folders = config["folders"]
            folder = next((value for value in folders if value["id"] == folder_id), None)
            if folder is not None and Path(folder["path"]).expanduser().resolve() != selected:
                raise ValueError("此文件夹 ID 已用于另一个目录。")
            if any(other["id"] != folder_id and _overlap(selected, Path(other["path"]).expanduser().resolve())
                   for other in folders):
                raise ValueError("所选目录与已配对文件夹重叠。")
            self._add_to_config(config, device_id, name, address)
            if folder is None:
                folder = copy.deepcopy(config["defaults"]["folder"])
                folder.update(id=folder_id, path=str(selected), label=label.strip() or selected.name,
                              type="sendreceive", devices=[{"deviceID": self._device_id}])
                folders.append(folder)
            if not any(device["deviceID"] == device_id for device in folder["devices"]):
                folder["devices"].append({"deviceID": device_id})
            self._api("PUT", "config", payload=config)

    def accept_folder(self, device_id, folder_id, path, *, label="") -> None:
        with self._guard:
            device_id, folder_id = _device_id(device_id), _folder_id(folder_id)
            offer = next((row for row in self._pending()
                          if row["device_id"] == device_id and row["folder_id"] == folder_id), None)
            if offer is None:
                raise ValueError("此设备的文件夹邀请已不在待接收列表。")
            self.pair(device_id, path, folder_id, label=label or offer["label"])

    def set_folder_paused(self, folder_id, paused) -> None:
        with self._guard:
            self._api("PATCH", "config/folders/" + quote(_folder_id(folder_id), safe=""),
                      payload={"paused": bool(paused)})

    def scan(self, folder_id) -> None:
        with self._guard:
            self._api("POST", "db/scan", params={"folder": _folder_id(folder_id)}, timeout=20)

    def remove_folder(self, folder_id) -> None:
        with self._guard:
            self._api("DELETE", "config/folders/" + quote(_folder_id(folder_id), safe=""))
