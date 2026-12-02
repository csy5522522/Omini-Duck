"""Isolated Syncthing engine and explicitly paired local folders."""
from __future__ import annotations

import copy
from datetime import datetime
import hashlib
from itertools import count
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import socket
import subprocess
import tempfile
from threading import Event, RLock, Thread
from time import monotonic, sleep
from urllib.parse import urlsplit
from xml.etree import ElementTree
import zipfile

from PySide6.QtCore import QLockFile
import psutil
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
_SYNC_DEFAULTS = {"mode": "automatic", "scan_interval_seconds": 3600, "interval_minutes": 30, "daily_time": "02:00"}
_SYNC_WINDOW_SECONDS = 300
_DAILY_CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")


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


def receive_folder_name(label: str, folder_id: str) -> str:
    for value in (label, folder_id):
        if not isinstance(value, str):
            continue
        name = value.strip(" ").rstrip(". ")
        if (name and not name.startswith(".") and name.isprintable()
                and not any(char in '<>:"/\\|?*' for char in name)
                and not PureWindowsPath(name).is_reserved() and len(name.encode("utf-8")) <= 180):
            return name
    return "共享文件夹"


def preview_receive_folder(parent: Path, folder_id: str, label: str) -> Path:
    """Return an available direct child without creating anything until confirmation."""
    if not parent.is_absolute() or not parent.is_dir():
        raise ValueError("请选择已存在的接收父目录。")
    parent = parent.resolve(strict=True)
    name = receive_folder_name(label, _folder_id(folder_id))
    for number in count(1):
        candidate = parent / (name if number == 1 else f"{name} ({number})")
        try:
            candidate.lstat()
        except FileNotFoundError:
            return candidate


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


def _validate_preferences(values: dict) -> dict:
    if values["mode"] not in ("automatic", "interval", "daily"):
        raise ValueError("请选择自动、按间隔或每日定时同步。")
    for key, limit, title in (("scan_interval_seconds", 86400, "检测间隔秒数"),
                              ("interval_minutes", 1440, "定时间隔分钟数")):
        value = values[key]
        if type(value) is not int or not 1 <= value <= limit:
            raise ValueError(f"{title}应在 1–{limit} 之间。")
    clock = values["daily_time"]
    if not isinstance(clock, str) or not _DAILY_CLOCK.fullmatch(clock):
        raise ValueError("每日时间应为 HH:mm（24 小时制）。")
    return values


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
        self._sync_settings = None
        self._windows: dict[str, float] = {}
        self._next_interval = 0.0
        self._scheduler_stop = Event()
        self._scheduler_thread = None
        self._scheduler_error = ""

    def _running(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None and self._session is not None

    def runtime_health(self) -> tuple[bool, str]:
        return self._running(), self._scheduler_error

    def auto_start_requested(self) -> bool:
        try:
            with (self.root / "auto-start").open("rb") as stream:
                return stream.read(3) == b"1\n"
        except FileNotFoundError:
            return False

    def _remember_start(self, enabled: bool) -> None:
        if self.auto_start_requested() != enabled:
            atomic_bytes(self.root / "auto-start", b"1\n" if enabled else b"0\n")

    def _read_sync_settings(self) -> dict:
        try:
            saved = json.loads((self.root / "sync-preferences.json").read_bytes())
        except FileNotFoundError:
            saved = {}
        except (UnicodeError, ValueError):
            raise ValueError("同步设置文件已损坏，原文件已保留。") from None
        if not isinstance(saved, dict):
            raise ValueError("同步设置文件结构无效，原文件已保留。")
        settings = _validate_preferences({**_SYNC_DEFAULTS, **saved})
        paused = settings.setdefault("manually_paused", None)
        if paused is not None and (not isinstance(paused, list)
                                   or any(not isinstance(item, str) for item in paused)):
            raise ValueError("同步暂停设置无效，原文件已保留。")
        return settings

    def _write_sync_settings(self, settings: dict) -> None:
        atomic_bytes(self.root / "sync-preferences.json", json.dumps(settings, ensure_ascii=False).encode("utf-8"))

    def sync_preferences(self) -> dict:
        with self._guard:
            settings = self._sync_settings if self._running() else self._read_sync_settings()
            return {name: settings[name] for name in _SYNC_DEFAULTS}

    @staticmethod
    def _folder_policy(settings: dict, identifier: str, *, window=False) -> dict:
        automatic = settings["mode"] == "automatic"
        return {
            "paused": identifier in (settings["manually_paused"] or ()) or (not automatic and not window),
            "fsWatcherEnabled": automatic,
            "rescanIntervalS": settings["scan_interval_seconds"] if automatic else 0,
        }

    def _save_live_policy(self, before: dict, after: dict, settings: dict) -> None:
        self._api("PUT", "config", payload=after)
        try:
            self._write_sync_settings(settings)
        except OSError:
            self._api("PUT", "config", payload=before)
            raise
        self._sync_settings = settings

    def _acquire_engine_lock(self) -> QLockFile:
        self.root.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.root / "engine.lock"))
        lock.setStaleLockTime(0)
        if not lock.tryLock(0):
            raise RuntimeError("另一个工具箱窗口正在使用这个同步配置。")
        return lock

    def configure_sync(self, mode, *, scan_interval_seconds=None, interval_minutes=None, daily_time=None) -> dict:
        with self._guard:
            running = self._running()
            settings = self._sync_settings if running else self._read_sync_settings()
            changes = {"mode": mode, "scan_interval_seconds": scan_interval_seconds,
                       "interval_minutes": interval_minutes, "daily_time": daily_time}
            changes = {key: value for key, value in changes.items() if value is not None}
            updated = _validate_preferences({**settings, **changes})
            if updated == settings:
                return self.sync_preferences()
            if running:
                before = self._api("GET", "config")
                after = copy.deepcopy(before)
                for folder in after["folders"]:
                    folder.update(self._folder_policy(updated, folder["id"]))
                self._save_live_policy(before, after, updated)
                self._windows.clear()
                self._next_interval = monotonic() + updated["interval_minutes"] * 60
                self._scheduler_error = ""
            else:
                self._release_process()
                lock = self._acquire_engine_lock()
                try:
                    # A different instance could save settings between the first read and acquiring the lock.
                    updated = _validate_preferences({**self._read_sync_settings(), **changes})
                    self._write_sync_settings(updated)
                finally:
                    lock.unlock()
            return self.sync_preferences()

    def _environment(self):
        # Keep ambient user Syncthing locations, GUI credentials and debug listeners outside this instance.
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith("ST")}
        env.update(STNODEFAULTFOLDER="1", STMONITORED="1")
        return env

    @staticmethod
    def _parse_config_xml(original: bytes):
        try:
            configuration = ElementTree.fromstring(original)
        except ElementTree.ParseError:
            raise ValueError("同步配置文件已损坏，原文件已保留。") from None
        if (configuration.tag != "configuration" or configuration.find("gui") is None
                or configuration.find("options") is None):
            raise ValueError("同步配置结构无效，原文件已保留。")
        return configuration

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
        configuration = self._parse_config_xml(original)
        gui = configuration.find("gui")
        options = configuration.find("options")
        if created:
            for folder in configuration.findall("folder"):
                configuration.remove(folder)
        if self._sync_settings["manually_paused"] is None:
            self._sync_settings["manually_paused"] = [
                folder.attrib["id"] for folder in configuration.findall("folder")
                if folder.findtext("paused") == "true" and "id" in folder.attrib
            ]
            self._write_sync_settings(self._sync_settings)
        for folder in configuration.findall("folder"):
            if identifier := folder.get("id"):
                policy = self._folder_policy(self._sync_settings, identifier)
                _element_value(folder, "paused", str(policy.pop("paused")).lower())
                for name, value in policy.items():
                    folder.set(name, str(value).lower())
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

    def _serve_arguments(self, port: int) -> list[str]:
        return ["serve", f"--home={self.home}", f"--gui-address=127.0.0.1:{port}", "--no-browser",
                "--no-restart", "--no-upgrade", "--no-port-probing", "--log-file=-"]

    def _release_orphaned_engine(self, executable: Path) -> None:
        # A previous toolbox can exit without its child. Failed starts in older releases
        # may already have replaced the on-disk GUI port, so use the child's actual arguments.
        config_path = self.home / "config.xml"
        if not config_path.is_file():
            return
        for process in psutil.process_iter(["name"]):
            if (process.info["name"] or "").casefold() != executable.name.casefold():
                continue
            try:
                if Path(process.exe()) != executable:
                    continue
                args = process.cmdline()[1:]
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            if (len(args) < 3 or args[0] != "serve" or not args[1].startswith("--home=")
                    or Path(args[1].removeprefix("--home=")) != self.home):
                continue
            match = re.fullmatch(r"--gui-address=127\.0\.0\.1:([0-9]{1,5})", args[2])
            if not match or args[2:] != self._serve_arguments(int(match[1]))[2:]:
                raise RuntimeError("另一个同步程序正在使用此配置，请先退出该程序。")
            port = int(match[1])
            try:
                # parent() accounts for PID reuse by comparing creation times.
                if process.parent() is not None:
                    raise RuntimeError("另一个程序仍在管理此同步引擎，请先退出该程序。")
                listeners = process.net_connections(kind="tcp4")
                if not any(c.status == psutil.CONN_LISTEN and c.laddr == ("127.0.0.1", port) for c in listeners):
                    raise RuntimeError("旧同步引擎仍在运行，但它的本机管理端口未监听。请退出旧引擎后重试。")
                if not process.is_running():
                    continue
                key = self._parse_config_xml(config_path.read_bytes()).findtext("gui/apikey")
                if not key:
                    raise RuntimeError("旧同步引擎的配置缺少管理密钥，请退出旧引擎后重试。")
                endpoint = f"http://127.0.0.1:{port}/rest/system"
                with requests.Session() as session:
                    session.trust_env = False
                    session.headers["X-API-Key"] = key
                    with session.get(endpoint + "/paths", timeout=2, allow_redirects=False) as response:
                        paths = response.json() if response.status_code == 200 else {}
                    if (not isinstance(paths, dict) or not isinstance(paths.get("config"), str)
                            or Path(paths["config"]) != config_path):
                        raise RuntimeError("旧同步引擎的本机接口未确认此配置，请退出旧引擎后重试。")
                    if not process.is_running():
                        continue
                    with session.post(endpoint + "/shutdown", timeout=3, allow_redirects=False) as response:
                        if response.status_code != 200:
                            raise RuntimeError(f"旧同步引擎拒绝退出（HTTP {response.status_code}）。")
                process.wait(timeout=8)
            except psutil.NoSuchProcess:
                continue
            except (psutil.AccessDenied, psutil.TimeoutExpired, requests.RequestException, ValueError) as error:
                if not process.is_running():
                    continue
                raise RuntimeError("旧同步引擎仍占用此配置，请退出旧引擎后重试。") from error

    def start(self, progress=None, cancelled=None, *, remember=True) -> dict:
        with self._guard:
            if self._running() and self._device_id:
                result = self.status()
                if remember:
                    self._remember_start(True)
                return result
            self._release_process()
            self._lock = self._acquire_engine_lock()
            try:
                _cancel_check(cancelled)
                executable = self.executable or _install_syncthing(self.root / "engine", progress, cancelled)
                if not executable.is_file():
                    raise ValueError("找不到同步引擎程序。")
                _cancel_check(cancelled)
                self._release_orphaned_engine(executable)
                _cancel_check(cancelled)
                self._sync_settings = self._read_sync_settings()
                self.gui_port = self._requested_gui_port or _local_port()
                if self.local_only and self.listen_port is None:
                    self.listen_port = _local_port()
                key = self._configure(executable)
                _cancel_check(cancelled)
                self._session = requests.Session()
                self._session.trust_env = False
                self._session.headers["X-API-Key"] = key
                self._process = subprocess.Popen(
                    [str(executable), *self._serve_arguments(self.gui_port)],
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
                    self._start_scheduler()
                    return result
                exit_code = self._process.poll()
                if exit_code is not None:
                    raise RuntimeError(f"同步引擎在启动时退出（退出码 {exit_code}）。")
                raise RuntimeError("同步引擎已启动，但在 15 秒内没有响应。请重试。")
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
        self._scheduler_stop.set()
        self._windows.clear()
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
        self._scheduler_stop.set()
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
        if self._scheduler_thread is not None:
            self._scheduler_thread.join(timeout=2)

    def _start_scheduler(self) -> None:
        self._next_interval = monotonic() + self._sync_settings["interval_minutes"] * 60
        self._scheduler_error = ""
        self._scheduler_stop = Event()
        self._scheduler_thread = Thread(target=self._run_scheduler, args=(self._scheduler_stop,),
                                        name="OminiFolderSchedule", daemon=True)
        self._scheduler_thread.start()

    def _run_scheduler(self, stop: Event) -> None:
        while not stop.wait(0.5):
            with self._guard:
                if stop.is_set() or not self._running():
                    return
                try:
                    self._schedule_tick(monotonic(), datetime.now().astimezone())
                except (OSError, RuntimeError, ValueError) as error:
                    self._scheduler_error = str(error)
                    if any(monotonic() >= deadline for deadline in self._windows.values()):
                        # Do not leave a scheduled transfer running beyond a window we failed to close.
                        self._release_process()
                        return

    def _schedule_tick(self, tick: float, local_now: datetime) -> None:
        settings = self._sync_settings
        if settings["mode"] == "automatic":
            return
        expired = [identifier for identifier, deadline in self._windows.items() if tick >= deadline]
        if expired:
            config = self._api("GET", "config")
            for folder in config["folders"]:
                if folder["id"] in expired:
                    folder["paused"] = True
            self._api("PUT", "config", payload=config)
            for identifier in expired:
                self._windows.pop(identifier, None)
        if settings["mode"] == "interval":
            if tick < self._next_interval:
                return
            self._next_interval = tick + settings["interval_minutes"] * 60
        else:
            day = local_now.date().isoformat()
            if local_now.strftime("%H:%M") != settings["daily_time"] or settings.get("last_daily_run") == day:
                return
            settings = {**settings, "last_daily_run": day}
            self._write_sync_settings(settings)
            self._sync_settings = settings
        self._open_sync_window(None, tick)
        self._scheduler_error = ""

    def _open_sync_window(self, folder_id: str | None, tick: float) -> None:
        if self._scheduler_stop.is_set():
            raise RuntimeError("同步服务正在停止。")
        settings = self._sync_settings
        config = self._api("GET", "config")
        targets = [folder for folder in config["folders"] if folder_id is None or folder["id"] == folder_id]
        if folder_id is not None and not targets:
            raise ValueError("找不到要同步的文件夹。")
        eligible = [folder for folder in targets if folder["id"] not in (settings["manually_paused"] or ())]
        if folder_id is not None and not eligible:
            raise ValueError("请先继续已手动暂停的文件夹。")
        if not eligible:
            return
        if settings["mode"] == "automatic":
            for folder in eligible:
                self._api("POST", "db/scan", params={"folder": folder["id"]}, timeout=20)
            return
        length = _SYNC_WINDOW_SECONDS
        if settings["mode"] == "interval":
            length = min(length, settings["interval_minutes"] * 45)
        already_open = [folder["id"] for folder in eligible if not folder.get("paused")]
        for folder in eligible:
            folder["paused"] = False
        if self._scheduler_stop.is_set():
            raise RuntimeError("同步服务正在停止。")
        # Syncthing performs an initial scan when unpaused, even when periodic scans and the watcher are disabled.
        try:
            self._api("PUT", "config", payload=config)
        except RuntimeError as error:
            # A lost response may follow a successful unpause. Stop the process to close any untracked window.
            self._scheduler_error = str(error)
            self._release_process()
            raise
        for folder in eligible:
            self._windows[folder["id"]] = tick + length
        for identifier in already_open:
            self._api("POST", "db/scan", params={"folder": identifier}, timeout=20)

    def sync_now(self, folder_id=None) -> None:
        with self._guard:
            self._open_sync_window(_folder_id(folder_id) if folder_id is not None else None, monotonic())
            self._scheduler_error = ""

    def has_shared_folders(self) -> bool:
        with self._guard:
            if self._running():
                return any(entry["deviceID"] != self._device_id
                           for folder in self._api("GET", "config").get("folders", [])
                           for entry in folder.get("devices", []))
            try:
                config = self._parse_config_xml((self.home / "config.xml").read_bytes())
            except FileNotFoundError:
                return False
            # Syncthing always includes the local device in each stored folder, even if it is unshared.
            return any(len({entry.get("id") for entry in folder.findall("device") if entry.get("id")}) > 1
                       for folder in config.findall("folder"))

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
                      "pending": [], "pending_devices": [], "devices": [], "schedule_error": self._scheduler_error,
                      "has_shared_folders": False}
            if not self._running():
                result["has_shared_folders"] = self.has_shared_folders()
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
                if peer_ids:
                    result["has_shared_folders"] = True
                paused = folder_id in self._sync_settings["manually_paused"]
                waiting = self._sync_settings["mode"] != "automatic" and folder_id not in self._windows
                error = ""
                info = {}
                if not paused and not waiting:
                    try:
                        info = self._api("GET", "db/status", params={"folder": folder_id})
                    except RuntimeError:
                        error = "暂时无法读取文件夹状态。"
                    if not isinstance(info, dict):
                        info = {}
                pull_errors = int(info.get("pullErrors", 0))
                if pull_errors:
                    error = f"{pull_errors} 个项目同步出错。"
                if paused:
                    state = "paused"
                elif waiting:
                    state = "scheduled-waiting"
                else:
                    state = self._folder_state(folder_id, info, peer_ids, connections)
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

    def _pairing_config(self, device_id, selected, folder_id, *, label, name="", address="dynamic", fresh=False):
        if _overlap(selected, self.root):
            raise ValueError("同步文件夹不可包含或位于本机同步配置目录。")
        config = self._api("GET", "config")
        folders = config["folders"]
        folder = next((value for value in folders if value["id"] == folder_id), None)
        if folder is not None and (fresh or Path(folder["path"]).expanduser().resolve() != selected):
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
        folder.update(self._folder_policy(self._sync_settings, folder_id, window=folder_id in self._windows))
        if not any(device["deviceID"] == device_id for device in folder["devices"]):
            folder["devices"].append({"deviceID": device_id})
        return config

    def pair(self, device_id, path, folder_id, *, label="", name="", address="dynamic") -> None:
        with self._guard:
            device_id, folder_id = _device_id(device_id), _folder_id(folder_id)
            selected = Path(path).expanduser()
            if not selected.is_absolute() or not selected.is_dir():
                raise ValueError("请选择已存在的本地文件夹。")
            config = self._pairing_config(device_id, selected.resolve(), folder_id, label=label, name=name, address=address)
            self._api("PUT", "config", payload=config)

    def share_new_folder(self, device_id, path, *, label="", name="", address="dynamic") -> str:
        with self._guard:
            selected = Path(path).expanduser().resolve()
            folders = self._api("GET", "config")["folders"]
            identifier = next((folder["id"] for folder in folders
                               if Path(folder["path"]).expanduser().resolve() == selected), None)
            if identifier is None:
                used = {folder["id"] for folder in folders}
                identifier = "omini-" + secrets.token_hex(8)
                while identifier in used:
                    identifier = "omini-" + secrets.token_hex(8)
            self.pair(device_id, path, identifier, label=label, name=name, address=address)
            return identifier

    def accept_folder(self, device_id, folder_id, path, *, label="", create=False) -> None:
        """Accept at the confirmed path. With create=True the path must still be unused."""
        with self._guard:
            device_id, folder_id = _device_id(device_id), _folder_id(folder_id)
            offer = next((row for row in self._pending()
                          if row["device_id"] == device_id and row["folder_id"] == folder_id), None)
            if offer is None:
                raise ValueError("此设备的文件夹邀请已不在待接收列表。")
            label = label or offer["label"]
            if not create:
                self.pair(device_id, path, folder_id, label=label)
                return
            selected = Path(path)
            if not selected.is_absolute() or selected.parent.resolve(strict=True) != selected.parent:
                raise ValueError("接收位置已变更，请重新选择父目录。")
            config = self._pairing_config(device_id, selected, folder_id, label=receive_folder_name(label, folder_id),
                                          fresh=True)
            try:
                selected.mkdir(mode=0o700)
            except FileExistsError:
                raise ValueError("预览的接收路径已被占用，请重新选择父目录并确认新路径。") from None
            except PermissionError:
                raise ValueError(f"没有权限在 {selected.parent} 新建文件夹，请选择其他接收位置。") from None
            if selected.resolve(strict=True) != selected or any(selected.iterdir()):
                raise ValueError("新建的接收目录发生了变化，请重新选择接收位置。")
            # A lost REST reply can mean Syncthing already uses this directory. Keep it even on failure.
            try:
                self._api("PUT", "config", payload=config)
            except RuntimeError as error:
                raise RuntimeError(f"{error} 已创建接收目录 {selected}，请刷新共享状态。") from error

    def set_folder_paused(self, folder_id, paused) -> None:
        with self._guard:
            identifier = _folder_id(folder_id)
            before = self._api("GET", "config")
            after = copy.deepcopy(before)
            target = next((folder for folder in after["folders"] if folder["id"] == identifier), None)
            if target is None:
                raise ValueError("找不到要暂停的文件夹。")
            manual = set(self._sync_settings["manually_paused"])
            if paused:
                manual.add(identifier)
            else:
                manual.discard(identifier)
            settings = {**self._sync_settings, "manually_paused": sorted(manual)}
            target.update(self._folder_policy(settings, identifier, window=not paused and identifier in self._windows))
            self._save_live_policy(before, after, settings)
            if paused:
                self._windows.pop(identifier, None)

    def scan(self, folder_id) -> None:
        self.sync_now(folder_id)

    def remove_folder(self, folder_id) -> None:
        with self._guard:
            identifier = _folder_id(folder_id)
            before = self._api("GET", "config")
            remaining = [folder for folder in before["folders"] if folder["id"] != identifier]
            if len(remaining) == len(before["folders"]):
                raise ValueError("找不到要解除的文件夹。")
            after = {**before, "folders": remaining}
            manual = [folder for folder in self._sync_settings["manually_paused"] if folder != identifier]
            self._save_live_policy(before, after, {**self._sync_settings, "manually_paused": manual})
            self._windows.pop(identifier, None)
