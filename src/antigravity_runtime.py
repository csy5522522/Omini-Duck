"""Prepare the unmodified Antigravity Tools desktop release in a private cache."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from PySide6.QtCore import QLockFile

VERSION = "5.0.7"
DOWNLOAD_SIZE = 43_999_232
_URL = (f"https://github.com/lbjlaq/Antigravity-Manager/releases/download/v{VERSION}/"
        f"Antigravity.Tools_{VERSION}_x64_en-US.msi")
_MSI_SHA256 = "102236cf17610e6459814687acabdd7850f1c414853e7f53bffe8a5533197109"
_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
_EXE = "antigravity-tools.exe"
# Pin the extracted files too. Always check both executables and the loader before use.
_FILES = {
    _EXE: "009b8378043594fc5bc2ef9948e90ed42b3948e3ca5f1124bdb2eed0a24f7cc7",
    "antigravity-server.exe": "d368a1ae3b943fe77adffa3e5bde282bf74a9739ead4da29e033aabb14aaa368",
    "WebView2Loader.dll": "8427b1fc58ec707813e5c0a51eb5d69397bb333250a7b891be4d3b123f1e0f1c",
}


def runtime_path(root: Path) -> Path:
    return Path(root) / "antigravity-tools" / VERSION / _EXE


def _verified(directory: Path) -> bool:
    if not directory.is_dir() or directory.is_symlink():
        return False
    if {entry.name for entry in directory.iterdir()} != _FILES.keys():
        return False
    for name, digest in _FILES.items():
        path = directory / name
        if not path.is_file() or path.is_symlink():
            return False
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                return False
    return True


def _check_cancelled(cancelled: Callable[[], bool]) -> None:
    if cancelled():
        raise RuntimeError("已取消准备 Antigravity Tools。")


def _download(package: Path, progress, cancelled) -> None:
    url = _URL
    size = 0
    percent = -1
    digest = hashlib.sha256()
    progress(f"正在从 GitHub 下载 Antigravity Tools v{VERSION}…")
    try:
        with requests.Session() as session:
            # Respect Windows proxy settings but do not send .netrc credentials.
            session.auth = lambda request: request
            for _ in range(5):
                _check_cancelled(cancelled)
                with session.get(url, stream=True, timeout=(10, 20), allow_redirects=False) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers["Location"])
                        target = urlsplit(url)
                        if target.scheme != "https" or target.netloc not in _HOSTS:
                            raise RuntimeError("下载地址跳转到了 GitHub 以外的站点。")
                        continue
                    if response.status_code != 200:
                        raise RuntimeError(f"GitHub 下载失败（HTTP {response.status_code}）。")
                    with package.open("xb") as stream:
                        for chunk in response.iter_content(256 * 1024):
                            _check_cancelled(cancelled)
                            size += len(chunk)
                            if size > DOWNLOAD_SIZE:
                                raise RuntimeError("Antigravity Tools 安装包超过预期大小。")
                            stream.write(chunk)
                            digest.update(chunk)
                            current = size * 100 // DOWNLOAD_SIZE
                            if current != percent:
                                percent = current
                                progress(f"正在下载 Antigravity Tools · {percent}%")
                    break
            else:
                raise RuntimeError("GitHub 下载跳转次数过多。")
    except (requests.RequestException, ValueError) as error:
        raise RuntimeError("下载 Antigravity Tools 失败，请检查网络后重试。") from error
    if size != DOWNLOAD_SIZE or digest.hexdigest() != _MSI_SHA256:
        raise RuntimeError("Antigravity Tools 安装包大小或 SHA-256 校验失败。")


def _extract(package: Path, destination: Path) -> Path:
    if sys.platform != "win32" or not os.environ.get("SystemRoot"):
        raise RuntimeError("Antigravity Tools 桌面组件需要 Windows x64。")
    msiexec = Path(os.environ["SystemRoot"]) / "System32" / "msiexec.exe"
    # Administrative extraction only. MSI requires quotes around the value,
    # not the complete TARGETDIR=... argument when the path contains spaces.
    command = f'"{msiexec}" /a "{package}" /qn /norestart TARGETDIR="{destination}"'
    try:
        result = subprocess.run(
            command, executable=msiexec, timeout=90, check=False, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("解包 Antigravity Tools 超时，请重试。") from error
    if result.returncode:
        raise RuntimeError(f"Windows Installer 解包失败（错误码 {result.returncode}）。")
    return destination / "PFiles" / "Antigravity Tools"


def ensure_runtime(root: Path, progress: Callable[[str], None], cancelled: Callable[[], bool]) -> Path:
    """Verify or provision the pinned release. Call from a worker thread."""
    _check_cancelled(cancelled)
    executable = runtime_path(root)
    target = executable.parent
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(target.parent / ".prepare.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise RuntimeError("另一个窗口正在准备 Antigravity Tools，请稍后重试。")
    try:
        progress("正在检查 Antigravity Tools 本地缓存…")
        if _verified(target):
            _check_cancelled(cancelled)
            return executable
        with tempfile.TemporaryDirectory(prefix=".prepare-", dir=target.parent) as name:
            work = Path(name).resolve()
            package = work / "package.msi"
            _download(package, progress, cancelled)
            _check_cancelled(cancelled)
            progress("正在解包并校验 Antigravity Tools…")
            ready = _extract(package, work / "image")
            if not _verified(ready):
                raise RuntimeError("Antigravity Tools 解包后的文件校验失败。")
            _check_cancelled(cancelled)
            # Publish the complete directory on the same volume and roll back a failed swap.
            backup = work.with_suffix(".previous")
            if target.exists():
                target.rename(backup)
            try:
                ready.rename(target)
            except OSError:
                if backup.exists():
                    backup.rename(target)
                raise
            # Preserve unexpected files and a backup if restoring it ever fails.
            if backup.is_dir() and not backup.is_symlink() and all(
                item.is_file() and item.name in _FILES for item in backup.iterdir()
            ):
                backup.rename(work / "discard")
        return executable
    finally:
        lock.unlock()
