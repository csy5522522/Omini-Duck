"""Windows RustDesk handoff for attended sessions on an Omini-configured server."""
from __future__ import annotations

import base64
from dataclasses import asdict, dataclass
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from urllib.parse import urlencode

import requests

from assistant_data import atomic_bytes
from codex_environments import _windows_process_images
from updater import _windows_installer_metadata

_CLIENT_VERSION = "1.5.3"
_CLIENT_NAME = f"rustdesk-{_CLIENT_VERSION}-x86_64.exe"
_CLIENT_URL = f"https://github.com/rustdesk/rustdesk/releases/download/{_CLIENT_VERSION}/{_CLIENT_NAME}"
_CLIENT_SIZE = 26_233_712
_CLIENT_SHA256 = "523ba0efbf62a21739961b62c7daaffb44d3da86139c546b364fd4e1333ed249"
_MIN_VERSION = (1, 5, 3)
_PEER_ID = re.compile(r"(?:[0-9]{6,16}|[A-Za-z][A-Za-z0-9_-]{5,15})")
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*")
_ID_PORT = 21116
_RELAY_PORT = 21117


def _endpoint(value: str, default_port: int) -> str:
    if not isinstance(value, str):
        raise ValueError("请输入 RustDesk 服务器的域名或 IPv4 地址。")
    host, separator, port = value.strip().partition(":")
    if not 0 < len(host) <= 253 or not _HOST.fullmatch(host) or host.casefold() == "public":
        raise ValueError("请输入自己的 RustDesk 服务器域名或 IPv4 地址。")
    if not separator:
        return f"{host.lower()}:{default_port}"
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 0 < int(port) <= 65535:
        raise ValueError("RustDesk 服务器端口应为 1 至 65535。")
    return f"{host.lower()}:{int(port)}"


@dataclass(frozen=True)
class RemoteDesktopSettings:
    id_server: str
    relay_server: str
    public_key: str

    def normalized(self) -> RemoteDesktopSettings:
        id_server = _endpoint(self.id_server, _ID_PORT)
        relay_server = _endpoint(self.relay_server or id_server.partition(":")[0], _RELAY_PORT)
        if not isinstance(self.public_key, str):
            raise ValueError("请填写自建 RustDesk 服务器的公钥。")
        try:
            key = base64.b64decode(self.public_key.strip(), validate=True)
        except ValueError:
            key = b""
        if len(key) != 32:
            raise ValueError("请输入服务器 id_ed25519.pub 中的完整公钥。")
        return RemoteDesktopSettings(id_server, relay_server, base64.b64encode(key).decode("ascii"))

    @classmethod
    def from_file(cls, path: Path) -> RemoteDesktopSettings:
        with Path(path).open("rb") as stream:
            data = stream.read(8_193)
        try:
            if len(data) > 8_192:
                raise ValueError
            value = json.loads(data.decode("utf-8-sig"))
            return cls(value["id_server"], value.get("relay_server", ""), value["public_key"]).normalized()
        except (ValueError, TypeError, KeyError, AttributeError):
            raise ValueError("远程协助服务器配置无法读取，请重新填写并保存。") from None


def _client_candidates():
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if directory := os.environ.get(variable):
            base = Path(directory)
            if variable == "LOCALAPPDATA":
                yield base / "Programs" / "RustDesk" / "RustDesk.exe"
            else:
                yield base / "RustDesk" / "RustDesk.exe"
    if sys.platform == "win32":
        import winreg

        uninstall = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\RustDesk"
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, uninstall, 0, winreg.KEY_READ | view) as key:
                        directory = winreg.QueryValueEx(key, "InstallLocation")[0]
                except OSError:
                    continue
                if isinstance(directory, str) and Path(directory).is_absolute():
                    yield Path(directory) / "RustDesk.exe"
    if executable := shutil.which("rustdesk.exe"):
        yield Path(executable)


@lru_cache(maxsize=32)
def _version_info(path: Path, modified: int, changed: int, size: int) -> tuple[int, ...]:
    del modified, changed, size
    try:
        product, version = _windows_installer_metadata(path)
    except (OSError, ValueError):
        return ()
    match = re.fullmatch(r"([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})(?:\.0)?(?:\+[0-9A-Za-z.-]+)?", version)
    return tuple(map(int, match.groups())) if match and product.casefold() == "rustdesk" else ()


def _client_version(path: Path) -> tuple[int, ...]:
    try:
        info = path.stat()
    except OSError:
        return ()
    return _version_info(path, info.st_mtime_ns, info.st_ctime_ns, info.st_size)


@lru_cache(maxsize=8)
def _verified_client(path: Path, modified: int, changed: int) -> bool:
    del modified, changed
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == _CLIENT_SHA256
    except OSError:
        return False


def _has_verified_client(path: Path) -> bool:
    try:
        info = path.stat()
    except OSError:
        return False
    return info.st_size == _CLIENT_SIZE and _verified_client(path, info.st_mtime_ns, info.st_ctime_ns)


def _running_client_paths():
    return _windows_process_images({"rustdesk.exe", _CLIENT_NAME.casefold()})


def _check_running_client():
    if any(path is None or _client_version(Path(path)) < _MIN_VERSION for path in _running_client_paths()):
        raise ValueError("当前 RustDesk 窗口版本无法确认支持一次性批准，请先结束现有会话并退出旧客户端。")


def _native_profile() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "RustDesk"


def _read_native_options(profile: Path) -> dict:
    try:
        with (profile / "config" / "RustDesk2.toml").open("rb") as stream:
            data = stream.read(262_145)
        options = tomllib.loads(data.decode("utf-8-sig")).get("options", {}) if len(data) <= 262_144 else {}
    except (OSError, ValueError):
        options = {}
    return options if isinstance(options, dict) else {}


def _native_matches(profile: Path, settings: RemoteDesktopSettings) -> bool:
    options = _read_native_options(profile)
    try:
        id_server = options.get("custom-rendezvous-server", "")
        relay_server = options.get("relay-server", "") or settings.id_server.partition(":")[0]
        return (
            _endpoint(id_server, _ID_PORT) == settings.id_server
            and _endpoint(relay_server, _RELAY_PORT) == settings.relay_server
            and options.get("key") == settings.public_key
        )
    except ValueError:
        return False


def _download_client(path: Path, progress, cancelled):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False) as output:
            temporary = Path(output.name)
            with requests.get(_CLIENT_URL, timeout=(10, 20), stream=True) as response:
                response.raise_for_status()
                digest = hashlib.sha256()
                total = 0
                for chunk in response.iter_content(256 * 1024):
                    if cancelled and cancelled():
                        raise ValueError("RustDesk 下载已取消。")
                    total += len(chunk)
                    if total > _CLIENT_SIZE:
                        raise ValueError("RustDesk 下载文件大小与官方发布记录不符。")
                    output.write(chunk)
                    digest.update(chunk)
                    if progress:
                        progress(f"正在下载官方 RustDesk（{total * 100 // _CLIENT_SIZE}%）")
        if cancelled and cancelled():
            raise ValueError("RustDesk 下载已取消。")
        if total != _CLIENT_SIZE or digest.hexdigest() != _CLIENT_SHA256:
            raise ValueError("RustDesk 下载文件校验失败，请重试。")
        temporary.replace(path)
    except requests.RequestException:
        raise ValueError("下载官方 RustDesk 失败，请检查到 GitHub 的网络连接。") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class RemoteDesktop:
    def __init__(self, data_dir: Path):
        self._settings_file = Path(data_dir) / "remote-desktop.json"
        self._cached_client = Path(data_dir) / "remote-desktop" / _CLIENT_NAME

    def load_settings(self) -> RemoteDesktopSettings | None:
        try:
            return RemoteDesktopSettings.from_file(self._settings_file)
        except FileNotFoundError:
            return None

    def save_settings(self, id_server: str, relay_server: str, public_key: str) -> RemoteDesktopSettings:
        settings = RemoteDesktopSettings(id_server, relay_server, public_key).normalized()
        atomic_bytes(self._settings_file, json.dumps(asdict(settings), ensure_ascii=False, indent=2).encode("utf-8"))
        return settings

    def _require_settings(self) -> RemoteDesktopSettings:
        settings = self.load_settings()
        if settings is None:
            raise ValueError("请先保存自己的 RustDesk 服务器地址和公钥。")
        return settings

    def native_settings_text(self) -> str:
        settings = self._require_settings()
        config = {"host": settings.id_server, "relay": settings.relay_server, "api": "", "key": settings.public_key}
        return base64.urlsafe_b64encode(json.dumps(config, separators=(",", ":")).encode("ascii")).decode("ascii")[::-1]

    def find_client(self) -> Path | None:
        if sys.platform != "win32":
            return None
        for candidate in _client_candidates():
            if candidate.is_file() and _client_version(candidate) >= _MIN_VERSION:
                return candidate.resolve()
        if _has_verified_client(self._cached_client):
            return self._cached_client.resolve()
        return None

    def ensure_client(self, progress=None, cancelled=None) -> Path:
        if sys.platform != "win32":
            raise ValueError("此工具箱的 RustDesk 接入适用于 Windows。")
        if path := self.find_client():
            return path
        if cancelled and cancelled():
            raise ValueError("RustDesk 下载已取消。")
        _download_client(self._cached_client, progress, cancelled)
        return self._cached_client.resolve()

    def _require_client(self) -> Path:
        client = self.find_client()
        if client is None:
            raise ValueError(f"请先准备支持一次性批准的 RustDesk {_CLIENT_VERSION} 或更新版本。")
        _check_running_client()
        return client

    def _start(self, path: Path, *arguments: str) -> int:
        return subprocess.Popen([str(path), *arguments], cwd=str(path.parent), close_fds=True).pid

    def open_client(self) -> int:
        return self._start(self._require_client())

    def prepare_receiver(self) -> int:
        """One-click initialization for a new portable client after the user confirms."""
        settings = self._require_settings()
        client = self._require_client()
        profile = _native_profile()
        if _native_matches(profile, settings):
            return self._start(client)
        if client != self._cached_client.resolve() or any(path.is_file() for path in _client_candidates()):
            raise ValueError("请在 RustDesk 原生窗口备份旧设置，再导入此处复制的服务器配置。")
        if _running_client_paths():
            raise ValueError("RustDesk 正在运行，请在原生窗口导入服务器配置。")
        try:
            profile.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            raise ValueError("RustDesk 已有本机设置，请先在原生窗口导出旧设置，再导入服务器配置。") from None
        options = {
            "custom-rendezvous-server": settings.id_server,
            "relay-server": settings.relay_server,
            "key": settings.public_key,
            "approve-mode": "click",
        }
        payload = "[options]\n" + "".join(f"{name} = {json.dumps(value)}\n" for name, value in options.items())
        target = profile / "config" / "RustDesk2.toml"
        target.parent.mkdir(exist_ok=True)
        with target.open("x", encoding="utf-8") as stream:
            stream.write(payload)
        return self._start(client)

    def get_local_id(self) -> str:
        settings = self._require_settings()
        client = self._require_client()
        profile = _native_profile()
        if not _native_matches(profile, settings):
            raise ValueError("请先在 RustDesk 原生网络设置中导入同一服务器配置，再读取本机 ID。")
        if _read_native_options(profile).get("approve-mode") == "password":
            raise ValueError("请在 RustDesk 的安全设置中允许通过点击批准远程连接。")
        try:
            result = subprocess.run([str(client), "--get-id"], cwd=str(client.parent), capture_output=True,
                                    timeout=4, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            return ""
        if result.returncode:
            return ""
        lines = result.stdout.decode("utf-8", errors="replace").strip().splitlines()
        value = lines[-1].strip() if lines else ""
        return value if _PEER_ID.fullmatch(value) else ""

    def connect(self, peer_id: str) -> int:
        value = "".join(peer_id.split())
        if not _PEER_ID.fullmatch(value):
            raise ValueError("请输入对方在 RustDesk 原生窗口里显示的设备 ID。")
        settings = self._require_settings()
        # One URI keeps public key and native approval in the same query even when
        # RustDesk forwards this request to an already-running Windows GUI.
        query = urlencode({"key": settings.public_key, "request-approval": "true"})
        target = f"rustdesk://connect/{value}/r@{settings.id_server}?{query}"
        return self._start(self._require_client(), target)
