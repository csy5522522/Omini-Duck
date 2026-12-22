"""Manage a single local Antigravity web server owned by this Windows desktop."""
from __future__ import annotations

import ctypes as ct
import json
import os
import secrets
import socket
import struct
import subprocess
import threading
import time
from collections.abc import Callable
from ctypes import wintypes as wt
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from PySide6.QtCore import QLockFile

from codex_environments import _windows_process_images

_HOST = "127.0.0.1"
_DEFAULT_PORT = 8045
_EXTERNAL = {"antigravity-tools.exe", "antigravity tools.exe", "antigravity-server.exe"}


@dataclass(frozen=True)
class ServerSession:
    url: str
    password: str = field(repr=False)


def _path(value: str) -> Path:
    return Path(value.strip().strip("\"'\ufeff")).expanduser().resolve()


def _data_directory() -> Path:
    override = os.environ.get("ABV_DATA_DIR", "").strip()
    if override:
        return _path(override)
    location = os.environ.get("ABV_DATA_DIR_POINTER_FILE", "").strip()
    pointer = _path(location) if location else Path.home() / ".antigravity_tools_location"
    try:
        value = pointer.read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError:
        value = ""
    return _path(value) if value else Path.home() / ".antigravity_tools"


def _settings(directory: Path) -> tuple[int, str, str]:
    try:
        settings = json.loads((directory / "gui_config.json").read_text(encoding="utf-8"))
        proxy = settings["proxy"]
        # A broken snapshot would make the headless binary fall back to its
        # defaults, potentially replacing the existing settings on first save.
        required = {"language": str, "theme": str, "auto_refresh": bool, "refresh_interval": int,
                    "auto_sync": bool, "sync_interval": int}
        if not all(type(settings.get(k)) is kind for k, kind in required.items()):
            raise ValueError
        if not isinstance(proxy, dict) or not all(type(proxy.get(k)) is bool for k in ("enabled", "auto_start")):
            raise ValueError
        port = proxy["port"]
        key = proxy["api_key"]
        password = proxy.get("admin_password")
        if type(port) is not int or not 1 <= port <= 65535 or not isinstance(key, str):
            raise ValueError
        if password is not None and not isinstance(password, str):
            raise ValueError
        return port, key, password or ""
    except FileNotFoundError:
        return _DEFAULT_PORT, "", ""
    except (KeyError, ValueError, TypeError):
        raise RuntimeError("反重力配置有误，请检查 gui_config.json。") from None


def _environment(directory: Path, dist: Path, key: str, password: str) -> dict[str, str]:
    # Upstream persists these overrides to gui_config.json. Never import unrelated
    # shell credentials, bind settings or platform overrides into the user's profile.
    blocked = {"PORT", "API_KEY", "WEB_PASSWORD", "AUTH_MODE", "HUB_VERSION", "HUB_CL", "HUB_PLATFORM"}
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in blocked and not k.upper().startswith("ABV_")}
    env.update(ABV_DATA_DIR=str(directory), ABV_DIST_PATH=str(dist), ABV_BIND_LOCAL_ONLY="1")
    if pointer := os.environ.get("ABV_DATA_DIR_POINTER_FILE", "").strip():
        env["ABV_DATA_DIR_POINTER_FILE"] = str(_path(pointer))
    if not key:
        env["ABV_API_KEY"] = "sk-" + secrets.token_hex(24)
    if not password:
        env["ABV_WEB_PASSWORD"] = secrets.token_urlsafe(32)
    return env


def _owns_listener(pid: int, port: int) -> bool:
    # TCP_TABLE_OWNER_PID_LISTENER, IPv4. Refuse a wildcard, a second owner
    # sharing the port, or a listener that disappeared during startup.
    table = ct.WinDLL("iphlpapi").GetExtendedTcpTable
    size = wt.DWORD(4096)
    for _ in range(4):
        buf = ct.create_string_buffer(size.value)
        result = table(buf, ct.byref(size), False, socket.AF_INET, 3, 0)
        if result == 122:  # ERROR_INSUFFICIENT_BUFFER
            continue
        if result:
            raise ct.WinError(result)
        count, = struct.unpack_from("<I", buf)
        # MIB_TCPROW_OWNER_PID stores the address and port in network order.
        rows = struct.iter_unpack("<I4s2s2xIII", buf[4:4 + count * 24])
        expected = struct.pack("!H", port)
        listeners = [(ip, owner) for _, ip, local, _, _, owner in rows if local == expected]
        return listeners == [(socket.inet_aton(_HOST), pid)]
    return False


def _serves_page(port: int, html: bytes) -> bool:
    # No system proxy, redirects, netrc or Authorization headers during discovery.
    conn = HTTPConnection(_HOST, port, timeout=0.5)
    try:
        conn.request("GET", "/")
        response = conn.getresponse()
        return response.status == 200 and response.read(len(html) + 1) == html
    except (OSError, HTTPException):
        return False
    finally:
        conn.close()


class _JobLimits(ct.Structure):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [
        ("time_limits", ct.c_longlong * 2), ("flags", wt.DWORD),
        ("working_set", ct.c_size_t * 2), ("process_limit", wt.DWORD),
        ("affinity", ct.c_size_t), ("priority", wt.DWORD), ("scheduling", wt.DWORD),
        ("io_counters", ct.c_ulonglong * 6), ("memory_limits", ct.c_size_t * 4),
    ]


def _create_job() -> wt.HANDLE:
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wt.HANDLE
    job = wt.HANDLE(kernel.CreateJobObjectW(None, None))
    if not job:
        raise ct.WinError(ct.get_last_error())
    limits = _JobLimits()
    limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, 9, ct.byref(limits), ct.sizeof(limits)):
        error = ct.WinError(ct.get_last_error())
        kernel.CloseHandle(job)
        raise error
    return job


def _interrupt(process: subprocess.Popen) -> None:
    # The Rust headless entry point handles Ctrl+C. The desktop normally has
    # no console. Never detach a developer's terminal or signal other sessions.
    kernel = ct.WinDLL("kernel32")
    if not kernel.AttachConsole(process.pid):
        return
    try:
        pids = (wt.DWORD * 3)()
        if (kernel.GetConsoleProcessList(pids, len(pids)) == 2
                and set(pids[:2]) == {os.getpid(), process.pid}
                and process.poll() is None and kernel.SetConsoleCtrlHandler(None, True)
                and kernel.GenerateConsoleCtrlEvent(0, 0)):
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
    finally:
        kernel.FreeConsole()


class ManagerServer:
    def __init__(self, executable: Path, dist: Path):
        self.executable = Path(executable).resolve()
        self.dist = Path(dist).resolve()
        self._process = None
        self._job = None
        self._lock = None
        self._port = 0
        self.directory: Path | None = None
        self._guard = threading.Lock()
        self._stopping = threading.Event()

    def running(self) -> bool:
        process = self._process
        try:
            return bool(process and process.poll() is None and self._port
                        and _owns_listener(process.pid, self._port)
                        and len(_windows_process_images(_EXTERNAL)) == 1 and process.poll() is None)
        except OSError:
            return False

    def start(self, cancelled: Callable[[], bool]) -> ServerSession:
        with self._guard:
            if self._process:
                raise RuntimeError("反重力服务已启动。")
            self._stopping.clear()
            try:
                return self._start(cancelled)
            except BaseException:
                self._close()
                raise

    def _start(self, cancelled) -> ServerSession:
        def check_cancelled():
            if self._stopping.is_set() or cancelled():
                raise RuntimeError("已取消启动反重力服务。")

        check_cancelled()
        if os.name != "nt" or not self.executable.is_file() or not (self.dist / "index.html").is_file():
            raise RuntimeError("反重力组件不完整，请重新安装工具箱。")
        html = (self.dist / "index.html").read_bytes()
        if not html:
            raise RuntimeError("反重力页面为空，请重新安装工具箱。")
        directory = _data_directory()
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self._lock = QLockFile(str(directory / ".omini-server.lock"))
        self._lock.setStaleLockTime(0)
        if not self._lock.tryLock(0) or _windows_process_images(_EXTERNAL):
            raise RuntimeError("请先退出其他窗口或托盘中的 Antigravity Tools，再重试。")
        port, key, password = _settings(directory)
        try:
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                probe.bind((_HOST, port))
        except OSError:
            raise RuntimeError(f"反重力端口 {port} 已被占用或不可用，请释放端口后重试。") from None

        env = _environment(directory, self.dist, key, password)
        startup = subprocess.STARTUPINFO()
        startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        check_cancelled()
        self._job = _create_job()
        self._process = process = subprocess.Popen(
            [str(self.executable), "--host", _HOST, "--port", str(port)],
            cwd=self.executable.parent, env=env, startupinfo=startup,
            creationflags=subprocess.CREATE_NEW_CONSOLE,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        kernel = ct.WinDLL("kernel32", use_last_error=True)
        if not kernel.AssignProcessToJobObject(self._job, wt.HANDLE(process._handle)):
            raise ct.WinError(ct.get_last_error())
        self._port = port
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            check_cancelled()
            if process.poll() is not None:
                raise RuntimeError(f"反重力服务启动失败，请检查端口 {port} 和本地配置。")
            if _owns_listener(process.pid, port) and _serves_page(port, html):
                check_cancelled()
                _, active_key, secret = _settings(directory)
                if (active_key != (key or env["ABV_API_KEY"])
                        or secret != (password or env["ABV_WEB_PASSWORD"]) or not self.running()):
                    raise RuntimeError("反重力服务未就绪，请重试。")
                return ServerSession(f"http://{_HOST}:{port}/", secret)
            self._stopping.wait(0.08)
        raise RuntimeError("反重力服务启动超时，请重试。")

    def sync_account(self, session: ServerSession, account_id: str, target: str) -> None:
        """Update the owned manager's index and invalidate its proxy sessions."""
        if target not in ("classic", "ide", "acp") or not self.running():
            raise RuntimeError("本地服务已断开，请重新启动账号与代理。")
        connection = HTTPConnection(_HOST, self._port, timeout=25)
        try:
            connection.connect()
            if not self.running():
                raise RuntimeError("本地服务已断开，请重新启动账号与代理。")
            connection.request(
                "POST", "/api/accounts/switch",
                body=json.dumps({"accountId": account_id, "targetIde": target}),
                headers={"Authorization": "Bearer " + session.password, "Content-Type": "application/json"},
            )
            if connection.getresponse().status == 200:
                return
        except (HTTPException, OSError):
            pass
        finally:
            connection.close()
        raise RuntimeError("管理页同步失败。请刷新账号并核对客户端的登录状态。")

    def stop(self) -> None:
        self._stopping.set()
        with self._guard:
            self._close()

    def _close(self) -> None:
        process = self._process
        self._port = 0
        try:
            if process and process.poll() is None:
                _interrupt(process)
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=3)
        finally:
            if self._job:
                ct.WinDLL("kernel32").CloseHandle(self._job)
                self._job = None
            if self._lock:
                self._lock.unlock()
                self._lock = None
            self._process = None
