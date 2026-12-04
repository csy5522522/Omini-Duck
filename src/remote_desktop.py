"""Windows integration with the official RustDesk client for attended sessions."""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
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
from threading import Lock
import tomllib
from urllib.parse import urlencode

import requests

from assistant_data import atomic_bytes
from codex_environments import _windows_process_images
from device_services import profile_path, read_profile
from updater import _windows_installer_metadata

_CLIENT_VERSION = "1.5.3"
_CLIENT_NAME = f"rustdesk-{_CLIENT_VERSION}-x86_64.exe"
_CLIENT_URL = f"https://github.com/rustdesk/rustdesk/releases/download/{_CLIENT_VERSION}/{_CLIENT_NAME}"
_CLIENT_SIZE = 26_233_712
_CLIENT_SHA256 = "523ba0efbf62a21739961b62c7daaffb44d3da86139c546b364fd4e1333ed249"
_RUNTIME_SHA256 = "34170d41670e8c3f8824d8c3cd7de5388cc547205fe696021bde528933b3c21d"
_MIN_VERSION = (1, 5, 3)
_PEER_ID = re.compile(r"(?:[0-9]{6,16}|[A-Za-z][A-Za-z0-9_-]{5,15})")
_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*")
_ID_PORT = 21116
_RELAY_PORT = 21117
_NATIVE_CONFIG_LIMIT = 262_144


def normalize_remote_device_id(value: str) -> str:
    """Return a valid RustDesk device ID, or an empty string for invalid input."""
    compact = "".join(value.split()) if isinstance(value, str) else ""
    return compact if _PEER_ID.fullmatch(compact) else ""


def normalize_remote_code(value: str) -> str:
    digits = "".join(value.split()) if isinstance(value, str) else ""
    return digits if re.fullmatch(r"[0-9]{6}", digits) else ""


class ReceiverConfigurationRequired(ValueError):
    """The existing receiver needs the user's consent to change settings."""


class ReceiverInUse(ValueError):
    """A running receiver must exit before its settings can be changed."""

    def __init__(self):
        super().__init__("RustDesk 正在运行。请在远程会话结束后退出 RustDesk，再点“重新获取”。"
                         "若只有后台进程，可以重启电脑后再试。")


@dataclass(frozen=True)
class RemoteDesktopRequest:
    client: Path
    images: tuple[Path, ...]
    peer_id: str
    server: str
    uri: str = field(repr=False)


def _endpoint(value: str, default_port: int) -> str:
    if not isinstance(value, str):
        raise ValueError("请输入远程服务器的域名或 IPv4 地址。")
    host, separator, port = value.strip().partition(":")
    if not 0 < len(host) <= 253 or not _HOST.fullmatch(host) or host.casefold() == "public":
        raise ValueError("请输入自己的远程服务器域名或 IPv4 地址。")
    if not separator:
        return f"{host.lower()}:{default_port}"
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 0 < int(port) <= 65535:
        raise ValueError("远程服务器端口应为 1 至 65535。")
    return f"{host.lower()}:{int(port)}"


def _server_pair(id_server: str, relay_server: str) -> tuple[str, str]:
    host = _endpoint(id_server, _ID_PORT)
    return host, _endpoint(relay_server or host.partition(":")[0], _RELAY_PORT)


@dataclass(frozen=True)
class RemoteDesktopSettings:
    id_server: str
    relay_server: str
    public_key: str
    receiver_aliases: tuple[tuple[str, str], ...] = ()

    def normalized(self) -> RemoteDesktopSettings:
        id_server, relay_server = _server_pair(self.id_server, self.relay_server)
        if not isinstance(self.public_key, str):
            raise ValueError("请填写自建远程服务器的公钥。")
        try:
            key = base64.b64decode(self.public_key.strip(), validate=True)
        except ValueError:
            key = b""
        if len(key) != 32:
            raise ValueError("请输入服务器 id_ed25519.pub 中的完整公钥。")
        aliases = tuple(_server_pair(host, relay) for host, relay in self.receiver_aliases)
        return RemoteDesktopSettings(id_server, relay_server, base64.b64encode(key).decode("ascii"), aliases)

    def to_mapping(self) -> dict:
        result = {"id_server": self.id_server, "relay_server": self.relay_server, "public_key": self.public_key}
        if self.receiver_aliases:
            result["receiver_aliases"] = [{"id_server": host, "relay_server": relay}
                                          for host, relay in self.receiver_aliases]
        return result

    @classmethod
    def from_mapping(cls, value) -> RemoteDesktopSettings:
        try:
            aliases = value.get("receiver_aliases", [])
            if not isinstance(aliases, list):
                raise TypeError
            pairs = tuple((alias["id_server"], alias["relay_server"]) for alias in aliases)
            return cls(value["id_server"], value.get("relay_server", ""), value["public_key"], pairs).normalized()
        except (TypeError, KeyError, AttributeError):
            raise ValueError("远程协助配置无法读取。") from None

    @classmethod
    def from_file(cls, path: Path) -> RemoteDesktopSettings:
        with Path(path).open("rb") as stream:
            data = stream.read(8_193)
        try:
            if len(data) > 8_192:
                raise ValueError
            value = json.loads(data.decode("utf-8-sig"))
            return cls.from_mapping(value)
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
def _verified_engine_file(path: Path, modified: int, changed: int, digest: str) -> bool:
    del modified, changed
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest() == digest
    except OSError:
        return False


def _has_verified_client(path: Path) -> bool:
    try:
        info = path.stat()
    except OSError:
        return False
    return info.st_size == _CLIENT_SIZE and _verified_engine_file(path, info.st_mtime_ns, info.st_ctime_ns, _CLIENT_SHA256)


def _portable_runtime() -> Path | None:
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "rustdesk" / "rustdesk.exe"
    return None


def _portable_runtime_is_verified(path: Path) -> bool:
    try:
        info = path.stat()
    except OSError:
        return False
    return _verified_engine_file(path, info.st_mtime_ns, info.st_ctime_ns, _RUNTIME_SHA256)


def _running_client_paths():
    return _windows_process_images({"rustdesk.exe", _CLIENT_NAME.casefold()})


def _check_running_client():
    if any(path is None or _client_version(Path(path)) < _MIN_VERSION for path in _running_client_paths()):
        raise ValueError("当前远程引擎版本无法确认支持一次性批准，请先结束现有会话并退出旧版本。")


def _native_profile() -> Path:
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "RustDesk"


def _read_native_options(profile: Path) -> dict:
    try:
        with (profile / "config" / "RustDesk2.toml").open("rb") as stream:
            data = stream.read(_NATIVE_CONFIG_LIMIT + 1)
        options = tomllib.loads(data.decode("utf-8-sig")).get("options", {}) if len(data) <= _NATIVE_CONFIG_LIMIT else {}
    except (OSError, ValueError):
        options = {}
    return options if isinstance(options, dict) else {}


def _receiver_matches(options: dict, settings: RemoteDesktopSettings) -> bool:
    if not isinstance(options, dict):
        return False
    try:
        pair = _server_pair(options.get("custom-rendezvous-server", ""), options.get("relay-server", ""))
        return ((pair == (settings.id_server, settings.relay_server) or pair in settings.receiver_aliases)
                and all(options.get(key) == value for key, value in _receiver_policy(settings).items()))
    except ValueError:
        return False


def _receiver_policy(settings: RemoteDesktopSettings) -> dict[str, str]:
    return {"key": settings.public_key, "approve-mode": "password-click",
            "verification-method": "use-temporary-password", "temporary-password-length": "6",
            "allow-numeric-one-time-password": "Y"}


def _receiver_options(settings: RemoteDesktopSettings) -> dict[str, str]:
    return {
        "custom-rendezvous-server": settings.id_server,
        "relay-server": settings.relay_server,
        **_receiver_policy(settings),
    }


def _merge_receiver_options(data: bytes, options: dict[str, str]) -> bytes:
    try:
        if len(data) > _NATIVE_CONFIG_LIMIT:
            raise ValueError
        text = data.decode("utf-8-sig")
        expected = tomllib.loads(text)
        receiver = expected.setdefault("options", {})
        if not isinstance(receiver, dict):
            raise ValueError
        receiver.update(options)
        newline = "\r\n" if "\r\n" in text else "\n"
        values = "".join(f"{key} = {json.dumps(value)}{newline}" for key, value in options.items())
        section = re.search(r"(?m)^[ \t]*\[options\][ \t]*(?:#[^\r\n]*)?\r?\n", text)
        if section:
            body_start = section.end()
            next_section = re.search(r"(?m)^[ \t]*\[", text[body_start:])
            body_end = body_start + next_section.start() if next_section else len(text)
            body = text[body_start:body_end]
            keys = "|".join(re.escape(key) for key in options)
            body = re.sub(rf"""(?m)^[ \t]*["']?(?:{keys})["']?[ \t]*=[^\r\n]*(?:\r?\n|$)""", "", body)
            text = text[:body_start] + values + body + text[body_end:]
        else:
            text += (newline if text else "") + f"[options]{newline}" + values
        if tomllib.loads(text) != expected:
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("本机远程引擎配置无法保留现有设置并更新。") from None
    return text.encode("utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "utf-8")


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
                        raise ValueError("远程引擎下载已取消。")
                    total += len(chunk)
                    if total > _CLIENT_SIZE:
                        raise ValueError("远程引擎文件大小与官方发布记录不符。")
                    output.write(chunk)
                    digest.update(chunk)
                    if progress:
                        progress(f"正在下载远程引擎（{total * 100 // _CLIENT_SIZE}%）")
        if cancelled and cancelled():
            raise ValueError("远程引擎下载已取消。")
        if total != _CLIENT_SIZE or digest.hexdigest() != _CLIENT_SHA256:
            raise ValueError("远程引擎下载文件校验失败，请重试。")
        temporary.replace(path)
    except requests.RequestException:
        raise ValueError("下载远程引擎失败，请检查到 GitHub 的网络连接。") from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class RemoteDesktop:
    def __init__(self, data_dir: Path):
        self._settings_file = Path(data_dir) / "remote-desktop.json"
        self._cached_client = Path(data_dir) / "remote-desktop" / _CLIENT_NAME
        self._receiver_lock = Lock()
        self._receiver_process: subprocess.Popen | None = None

    def load_settings(self) -> RemoteDesktopSettings | None:
        # Both clients of one pairing service must resolve IDs on the same native network.
        profile = profile_path(self._settings_file.parent)
        if profile.is_file():
            return RemoteDesktopSettings.from_mapping(read_profile(profile).get("remote_desktop"))
        try:
            return RemoteDesktopSettings.from_file(self._settings_file)
        except FileNotFoundError:
            return None

    def save_settings(self, id_server: str, relay_server: str, public_key: str) -> RemoteDesktopSettings:
        settings = RemoteDesktopSettings(id_server, relay_server, public_key).normalized()
        atomic_bytes(self._settings_file, json.dumps(settings.to_mapping(), ensure_ascii=False, indent=2).encode("utf-8"))
        return settings

    def _require_settings(self) -> RemoteDesktopSettings:
        settings = self.load_settings()
        if settings is None:
            raise ValueError("请先保存远程服务器地址和公钥。")
        return settings

    def native_settings_text(self) -> str:
        settings = self._require_settings()
        config = {"host": settings.id_server, "relay": settings.relay_server, "api": "", "key": settings.public_key}
        return base64.urlsafe_b64encode(json.dumps(config, separators=(",", ":")).encode("ascii")).decode("ascii")[::-1]

    def find_client(self) -> Path | None:
        if sys.platform != "win32":
            return None
        if _has_verified_client(self._cached_client):
            return self._cached_client.resolve()
        for candidate in _client_candidates():
            if candidate.is_file() and _client_version(candidate) >= _MIN_VERSION:
                return candidate.resolve()
        return None

    def ensure_client(self, progress=None, cancelled=None) -> Path:
        if sys.platform != "win32":
            raise ValueError("OminiDesk 远程协助适用于 Windows。")
        if path := self.find_client():
            return path
        if cancelled and cancelled():
            raise ValueError("远程引擎下载已取消。")
        _download_client(self._cached_client, progress, cancelled)
        return self._cached_client.resolve()

    def _require_client(self) -> Path:
        client = self.find_client()
        if client is None:
            raise ValueError("请先在 OminiDesk 中准备支持一次性批准的远程引擎。")
        _check_running_client()
        return client

    def _start(self, path: Path, *arguments: str) -> int:
        return subprocess.Popen([str(path), *arguments], cwd=str(path.parent), close_fds=True).pid

    def open_client(self) -> int:
        return self._start(self._require_client())

    def prepare_receiver(self, *, allow_reconfigure: bool = False) -> int:
        """Initialize the receiver for one-time codes and click approval."""
        with self._receiver_lock:
            return self._prepare_receiver(allow_reconfigure)

    def _prepare_receiver(self, allow_reconfigure: bool) -> int:
        settings = self._require_settings()
        client = self._require_client()
        profile = _native_profile()
        if _receiver_matches(_read_native_options(profile), settings):
            return self._start_receiver(client)
        existing = profile.exists()
        if existing and not allow_reconfigure:
            raise ReceiverConfigurationRequired("远程引擎已有本机设置，请确认更新服务器和本机接收方式。")
        if _running_client_paths():
            raise ReceiverInUse()
        if not existing:
            try:
                profile.mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                raise ReceiverConfigurationRequired("远程引擎已有本机设置，请确认更新本机接收配置。") from None
        target = profile / "config" / "RustDesk2.toml"
        try:
            with target.open("rb") as stream:
                data = stream.read(_NATIVE_CONFIG_LIMIT + 1)
        except FileNotFoundError:
            data = b""
        atomic_bytes(target, _merge_receiver_options(data, _receiver_options(settings)))
        return self._start_receiver(client)

    def _start_receiver(self, client: Path) -> int:
        if self._receiver_process is not None and self._receiver_process.poll() is None:
            return self._receiver_process.pid
        # RustDesk uses one per-user engine. The user retains ownership of a
        # separately started instance, and we avoid starting a second server.
        if _running_client_paths():
            return 0
        executable = client
        if client == self._cached_client.resolve():
            runtime = _portable_runtime()
            if runtime is None:
                raise ValueError("未找到远程引擎的本机运行目录。")
            if not _portable_runtime_is_verified(runtime):
                # Let the official wrapper unpack the signed runtime once.
                try:
                    self._read_client_id(client)
                except subprocess.TimeoutExpired:
                    pass
            if not _portable_runtime_is_verified(runtime):
                raise ValueError("远程引擎运行文件校验未通过，请重新准备引擎。")
            executable = runtime
        self._receiver_process = subprocess.Popen(
            [str(executable), "--server"], cwd=str(executable.parent), close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return self._receiver_process.pid

    def stop_receiver(self) -> None:
        """Stop only the background receiver this instance started."""
        with self._receiver_lock:
            process, self._receiver_process = self._receiver_process, None
            if process is not None and process.poll() is None:
                process.terminate()

    def get_local_id(self) -> str:
        settings = self._require_settings()
        client = self._require_client()
        profile = _native_profile()
        if not _receiver_matches(_read_native_options(profile), settings):
            raise ValueError("请先在 OminiDesk 中应用相同的网络设置和接收方式，再读取本机 ID。")
        try:
            result = self._read_client_id(client)
        except subprocess.TimeoutExpired:
            return ""
        if result.returncode:
            return ""
        lines = result.stdout.decode("utf-8", errors="replace").strip().splitlines()
        value = lines[-1].strip() if lines else ""
        return value if _PEER_ID.fullmatch(value) else ""

    @staticmethod
    def _read_client_id(client: Path):
        return subprocess.run([str(client), "--get-id"], cwd=str(client.parent), capture_output=True,
                              timeout=4, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def session_request(self, peer_id: str, *, code: str = "") -> RemoteDesktopRequest:
        value = normalize_remote_device_id(peer_id)
        if not value:
            raise ValueError("请输入对方在 OminiDesk 中显示的设备 ID。")
        if code and not normalize_remote_code(code):
            raise ValueError("请输入 6 位数字验证码。")
        settings = self._require_settings()
        client = self._require_client()
        images = [client]
        if client == self._cached_client.resolve() and (runtime := _portable_runtime()):
            # The signed portable executable extracts and starts this official
            # runtime. The wrapper's process can exit before the window exists.
            images.append(runtime)
        # A validated RustDesk main process can receive the new URI by IPC.
        # Its own session HWND may therefore belong to a different image.
        for running in _running_client_paths():
            if running and (image := Path(running)) not in images and _client_version(image) >= _MIN_VERSION:
                images.append(image)
        credentials = {"password": normalize_remote_code(code)} if code else {"request-approval": "true"}
        query = urlencode({"key": settings.public_key, **credentials})
        target = f"rustdesk://connect/{value}/r@{settings.id_server}?{query}"
        return RemoteDesktopRequest(client, tuple(images), value, settings.id_server, target)

    def start_session(self, request: RemoteDesktopRequest) -> int:
        return self._start(request.client, request.uri)

    def connect(self, peer_id: str, *, code: str = "") -> int:
        return self.start_session(self.session_request(peer_id, code=code))
