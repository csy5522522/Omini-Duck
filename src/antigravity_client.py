"""Gracefully close and restore the selected Antigravity desktop client on Windows."""
from __future__ import annotations

import ctypes as ct
import os
import subprocess
import sys
from ctypes import wintypes as wt
from pathlib import Path

import psutil

from ai_assistants import _path_desktop_executables, _registered_antigravity_paths

_PRODUCTS = {"classic": "Antigravity", "ide": "Antigravity IDE"}
_NAMES = {"antigravity.exe", "antigravity ide.exe"}
_CLOSE_TIMEOUT = 20
_WM_CLOSE = 0x0010


def _local_drive(path: Path) -> bool:
    if not path.is_absolute() or len(path.drive) != 2 or not path.drive.endswith(":"):
        return False  # Includes UNC and Windows device paths.
    drive_type = ct.WinDLL("kernel32").GetDriveTypeW
    drive_type.argtypes = (wt.LPCWSTR,)
    drive_type.restype = wt.UINT
    return drive_type(path.anchor) in (2, 3, 6)  # Removable, fixed, RAM disk.


def _data_path(path: Path) -> Path:
    try:
        if _local_drive(path):
            resolved = path.resolve(strict=True)
            if _local_drive(resolved) and resolved.is_dir():
                return resolved
    except (OSError, RuntimeError, ValueError):
        pass
    raise RuntimeError("请将 --user-data-dir 设为本机已有目录的绝对路径。")


def parse_user_data_dir(args: list[str]) -> Path | None:
    """Extract the sole supported launch override. Do not retain any other arguments."""
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise RuntimeError("客户端启动参数格式有误，请检查用户数据目录。")
    selected = None
    for i, arg in enumerate(args):
        if arg == "--":
            break
        flag, sep, value = arg.partition("=")
        if flag.casefold() != "--user-data-dir":
            continue
        if selected is not None:
            raise RuntimeError("检测到多个 --user-data-dir 参数，请仅指定一个用户数据目录。")
        if not sep:
            value = args[i + 1] if i + 1 < len(args) else ""
        selected = _data_path(Path(value))
    return selected


def _client_data_dir(processes: dict[psutil.Process, Path], configured: Path | None) -> Path | None:
    selected = _data_path(configured) if configured is not None else None
    for process in processes:
        try:
            if not process.is_running():
                continue
            directory = parse_user_data_dir(process.cmdline())
        except psutil.NoSuchProcess:
            continue
        except (psutil.Error, OSError):
            raise RuntimeError("未能核实客户端用户数据目录，请手动退出后重试。") from None
        if directory is not None:
            if selected is not None and selected != directory:
                raise RuntimeError("检测到不同的客户端用户数据目录，请核对启动参数和管理器配置。")
            selected = directory
    return selected


def _kind(path: Path) -> str | None:
    if path.name.casefold() not in _NAMES:
        return None
    # Some IDE releases also use Antigravity.exe inside the IDE installation.
    folder = path.parent.name.casefold().translate(str.maketrans("", "", " -_."))
    if path.name.casefold() == "antigravity ide.exe" or folder in ("antigravityide", "googleantigravityide"):
        return "ide"
    return "classic"


def _is_desktop(path: Path) -> bool:
    resources = path.parent / "resources"
    return path.is_file() and ((resources / "app.asar").is_file() or (resources / "app/product.json").is_file())


def _file_identity(path: Path) -> tuple[int, int, int, int]:
    try:
        info = path.stat()
    except OSError:
        raise RuntimeError("未能核实客户端程序，请检查安装位置并手动启动。") from None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _installed(target: str) -> Path:
    local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    roots = {local / "Programs", local}
    roots.update(Path(os.environ[key]) for key in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)")
                 if os.environ.get(key))
    product = _PRODUCTS[target]
    files = ("Antigravity IDE.exe", "Antigravity.exe") if target == "ide" else ("Antigravity.exe",)
    candidates = [folder / name for root in roots
                  for folder in (root / product, root / "Google" / product, root / f"Google {product}")
                  for name in files]
    paths = {path.resolve() for path in candidates if _is_desktop(path)}
    if not paths:
        candidates = [*_registered_antigravity_paths(), *_path_desktop_executables("antigravity")]
        paths = {path.resolve() for path in candidates if _kind(path) == target and _is_desktop(path)}
    if not paths:
        raise RuntimeError(f"未找到 {product}，请先安装并启动一次，或检查所选客户端。")
    if len(paths) != 1 or _kind(next(iter(paths))) != target:
        raise RuntimeError(f"检测到多个或不明确的 {product} 安装位置，请只启动要切换的客户端后重试。")
    return paths.pop()


def _session(pid: int) -> int:
    query = ct.WinDLL("kernel32", use_last_error=True).ProcessIdToSessionId
    query.argtypes = (wt.DWORD, ct.POINTER(wt.DWORD))
    query.restype = wt.BOOL
    session = wt.DWORD()
    if not query(pid, ct.byref(session)):
        raise ct.WinError(ct.get_last_error())
    return session.value


def _running(target: str) -> dict[psutil.Process, Path]:
    """Use only image names and paths, never process command lines or window titles."""
    found = {}
    try:
        session = _session(os.getpid())
        for entry in psutil.process_iter(["name"]):
            if (entry.info["name"] or "").casefold() not in _NAMES:
                continue
            try:
                # A fresh Process object records creation time and guards against PID reuse.
                process = psutil.Process(entry.pid)
                try:
                    same_session = _session(process.pid) == session
                except OSError:
                    if not process.is_running():
                        continue
                    raise
                if not same_session:
                    continue
                path = Path(process.exe()).resolve()
                if _kind(path) == target:
                    if not _is_desktop(path):
                        raise RuntimeError(f"未能核实 {_PRODUCTS[target]} 的安装位置，请手动退出后重试。")
                    found[process] = path
            except psutil.NoSuchProcess:
                continue
    except (OSError, psutil.Error):
        raise RuntimeError(f"未能核实 {_PRODUCTS[target]} 的运行状态，请手动退出后重试。") from None
    return found


def _request_close(processes: set[psutil.Process]) -> None:
    """Post WM_CLOSE to visible, unowned windows of one verified main process."""
    user = ct.WinDLL("user32", use_last_error=True)
    callback_type = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    user.EnumWindows.argtypes = (callback_type, wt.LPARAM)
    user.IsWindowVisible.argtypes = (wt.HWND,)
    user.GetWindow.argtypes = (wt.HWND, wt.UINT)
    user.GetWindow.restype = wt.HWND
    user.GetWindowThreadProcessId.argtypes = (wt.HWND, ct.POINTER(wt.DWORD))
    user.PostMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    handles = []

    @callback_type
    def collect(hwnd, _):
        handles.append(hwnd)
        return True

    def owner_pid(hwnd):
        pid = wt.DWORD()
        user.GetWindowThreadProcessId(hwnd, ct.byref(pid))
        return pid.value

    if not user.EnumWindows(collect, 0):
        raise RuntimeError("未能获取客户端窗口，请手动退出后重试。")
    by_pid = {process.pid: process for process in processes}
    windows = {hwnd: pid for hwnd in handles if (pid := owner_pid(hwnd)) in by_pid
               and user.IsWindowVisible(hwnd) and not user.GetWindow(hwnd, 4)}  # GW_OWNER
    if len(set(windows.values())) != 1:
        raise RuntimeError("未找到唯一的客户端主进程，请保存工作并手动退出客户端后重试。")
    for hwnd, pid in windows.items():
        if not by_pid[pid].is_running() or owner_pid(hwnd) != pid or not user.PostMessageW(hwnd, _WM_CLOSE, 0, 0):
            raise RuntimeError("客户端窗口已变化或拒绝关闭，请保存工作并手动退出后重试。")


class DesktopClient:
    def __init__(self, target: str, user_data_dir: Path | None = None):
        if target not in _PRODUCTS or sys.platform != "win32":
            raise RuntimeError("请选择 Windows 版 Antigravity 经典版或 IDE。")
        self._target = target
        self._processes = _running(target)
        self.running = bool(self._processes)
        paths = set(self._processes.values())
        if len(paths) > 1:
            raise RuntimeError(f"多个安装位置的 {_PRODUCTS[target]} 正在运行，请手动退出后重试。")
        self._path = paths.pop() if paths else _installed(target)
        self._identity = _file_identity(self._path)
        self._user_data_dir = _client_data_dir(self._processes, user_data_dir)
        self._closed = False

    @property
    def executable(self) -> Path:
        return self._path

    @property
    def user_data_dir(self) -> Path | None:
        return self._user_data_dir

    def close(self) -> None:
        current = _running(self._target)
        if _client_data_dir(current, self._user_data_dir) != self._user_data_dir:
            raise RuntimeError("确认期间客户端用户数据目录已变化，请重新选择账号并重试。")
        if not current:
            return
        # Renderer processes may have changed during the confirmation dialog.
        original = set(current).intersection(self._processes)
        if not original or set(current.values()) != {self._path} or _file_identity(self._path) != self._identity:
            raise RuntimeError("客户端在确认期间已变化，请重新选择账号并重试。")
        try:
            _request_close(original)
            _, alive = psutil.wait_procs(list(current), timeout=_CLOSE_TIMEOUT)
        except (OSError, psutil.Error):
            raise RuntimeError("客户端未正常退出，请保存工作并手动退出后重试。") from None
        if alive or _running(self._target):
            raise RuntimeError("客户端仍在运行，已取消切换。请保存工作并手动退出后重试。")
        self._closed = True

    def reopen(self) -> None:
        if not self._closed:
            return
        self._closed = False
        if _running(self._target):
            return
        try:
            if (self._path.resolve() != self._path or not _is_desktop(self._path)
                    or _file_identity(self._path) != self._identity):
                raise RuntimeError("客户端程序已变化，请确认安装位置并手动启动。")
            command = [str(self._path)]
            if self._user_data_dir is not None:
                if _data_path(self._user_data_dir) != self._user_data_dir:
                    raise RuntimeError("客户端用户数据目录已变化，请检查后手动启动。")
                command.append(f"--user-data-dir={self._user_data_dir}")
            subprocess.Popen(command, cwd=self._path.parent)
        except OSError:
            raise RuntimeError(f"重新启动 {_PRODUCTS[self._target]} 失败，请手动启动。") from None


def desktop_client(target: str, user_data_dir: Path | None = None) -> DesktopClient:
    return DesktopClient(target, user_data_dir)
