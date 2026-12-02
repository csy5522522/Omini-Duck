"""Discover and atomically install official CLIProxyAPI Windows releases."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import struct
import tempfile
from urllib.parse import urljoin, urlsplit
import zipfile
import zlib

import requests
from PySide6.QtCore import QLockFile


ENGINE_REPOSITORY = "https://github.com/router-for-me/CLIProxyAPI"
_LATEST_API = "https://api.github.com/repos/router-for-me/CLIProxyAPI/releases/latest"
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}")
_DIGEST = re.compile(r"[0-9a-fA-F]{64}")
_EXECUTABLE = "cli-proxy-api.exe"
_EXECUTABLE_NAMES = (_EXECUTABLE, "CLIProxyAPI.exe", "cliproxyapi.exe")
_RECEIPT = "CLIProxyAPI-release.txt"
_VERSIONS = "engine-versions"
_METADATA_LIMIT = 512 * 1024
_ARCHIVE_LIMIT = 100 * 1024 * 1024
_EXECUTABLE_LIMIT = 192 * 1024 * 1024
_CHUNK_SIZE = 256 * 1024
_DOWNLOAD_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
_REDIRECTS = {301, 302, 303, 307, 308}


def version_key(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split("."))) if isinstance(version, str) and _VERSION.fullmatch(version) else ()


@dataclass(frozen=True)
class EngineRelease:
    version: str
    size: int
    sha256: str

    @property
    def archive_name(self) -> str:
        return f"CLIProxyAPI_{self.version}_windows_amd64.zip"

    @property
    def archive_url(self) -> str:
        return f"{ENGINE_REPOSITORY}/releases/download/v{self.version}/{self.archive_name}"


@dataclass(frozen=True)
class EngineInstallation:
    path: Path
    version: str


def _receipt_version(directory: Path) -> str:
    path = directory / _RECEIPT
    try:
        stat = path.stat()
    except OSError:
        return ""
    return _read_receipt_version(path, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size)


@lru_cache(maxsize=128)
def _read_receipt_version(path: Path, _modified: int, _changed: int, _size: int) -> str:
    try:
        with path.open("rb") as stream:
            title = stream.readline(128).decode("utf-8-sig").strip()
    except (OSError, UnicodeError):
        return ""
    prefix = "CLIProxyAPI v"
    version = title.removeprefix(prefix)
    return version if title.startswith(prefix) and version_key(version) else ""


def _engine_candidates(directory: Path) -> Iterator[EngineInstallation]:
    for name in _EXECUTABLE_NAMES:
        executable = directory / name
        if executable.is_file():
            yield EngineInstallation(executable, _receipt_version(directory))
            break
    versions = directory / _VERSIONS
    try:
        entries = list(versions.iterdir())
    except OSError:
        return
    for entry in entries:
        if not version_key(entry.name):
            continue
        executable = entry / _EXECUTABLE
        if executable.is_file() and _receipt_version(entry) == entry.name:
            yield EngineInstallation(executable, entry.name)


def find_engine(directories: Iterable[Path]) -> EngineInstallation | None:
    # Preserve the old directory preference when two candidates report the same version.
    candidates = (candidate for directory in directories for candidate in _engine_candidates(directory))
    return max(candidates, key=lambda item: version_key(item.version), default=None)


def _cancel_check(cancelled) -> None:
    if cancelled is not None and cancelled():
        raise ValueError("引擎操作已取消。")


def _github_session(proxy: str) -> requests.Session:
    session = requests.Session()
    session.trust_env = False
    if proxy:
        session.proxies.update({"http": proxy, "https": proxy})
    session.headers.update({"User-Agent": "Omini-Duck-CLIProxyAPI", "Accept": "application/vnd.github+json"})
    return session


def _release_from_metadata(data) -> EngineRelease:
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        raise ValueError("未找到 CLIProxyAPI 正式发行版本。")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v") or not version_key(tag[1:]):
        raise ValueError("GitHub 返回的引擎版本号无效。")
    version = tag[1:]
    assets = data.get("assets")
    name = f"CLIProxyAPI_{version}_windows_amd64.zip"
    matches = [asset for asset in assets if isinstance(asset, dict) and asset.get("name") == name] if isinstance(assets, list) else []
    if len(matches) != 1:
        raise ValueError("正式发行版缺少唯一的 Windows x64 引擎包。")
    asset = matches[0]
    size, digest = asset.get("size"), asset.get("digest")
    if not isinstance(digest, str) or not digest.startswith("sha256:") or not _DIGEST.fullmatch(digest[7:]):
        raise ValueError("官方 Windows x64 引擎包缺少有效的 SHA-256 摘要。")
    if type(size) is not int or not 0 < size <= _ARCHIVE_LIMIT:
        raise ValueError("官方 Windows x64 引擎包大小无效。")
    release = EngineRelease(version, size, digest[7:].lower())
    if asset.get("browser_download_url") != release.archive_url:
        raise ValueError("GitHub 提供的引擎下载地址与正式发行版不匹配。")
    return release


def fetch_latest_engine(proxy: str, *, cancelled=None) -> EngineRelease:
    _cancel_check(cancelled)
    try:
        with _github_session(proxy) as session, session.get(
            _LATEST_API, timeout=(10, 12), allow_redirects=False, stream=True,
        ) as response:
            if response.status_code != 200:
                raise ValueError(f"GitHub 引擎版本检查失败（HTTP {response.status_code}）。")
            raw = bytearray()
            for chunk in response.iter_content(_CHUNK_SIZE):
                _cancel_check(cancelled)
                raw.extend(chunk)
                if len(raw) > _METADATA_LIMIT:
                    raise ValueError("GitHub 引擎版本信息过大。")
    except requests.RequestException:
        raise ValueError("连接 GitHub 检查引擎版本失败，请检查网络或代理。") from None
    try:
        data = json.loads(raw)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("GitHub 返回的引擎版本信息格式无效。") from None
    return _release_from_metadata(data)


def _download_archive(release: EngineRelease, archive_path: Path, proxy: str, progress, cancelled) -> None:
    url = release.archive_url
    downloaded = 0
    digest = hashlib.sha256()
    last_mib = -1
    try:
        with _github_session(proxy) as session:
            for _ in range(5):
                _cancel_check(cancelled)
                with session.get(url, timeout=(10, 12), allow_redirects=False, stream=True) as response:
                    if response.status_code in _REDIRECTS:
                        location = response.headers.get("Location")
                        url = urljoin(url, location or "")
                        target = urlsplit(url)
                        if (not location or target.scheme != "https" or target.hostname not in _DOWNLOAD_HOSTS
                                or target.username is not None or target.password is not None
                                or target.port not in (None, 443)):
                            raise ValueError("引擎下载跳转到了不可验证的地址。")
                        continue
                    if response.status_code != 200:
                        raise ValueError(f"GitHub 引擎下载失败（HTTP {response.status_code}）。")
                    with archive_path.open("wb") as stream:
                        for chunk in response.iter_content(_CHUNK_SIZE):
                            _cancel_check(cancelled)
                            downloaded += len(chunk)
                            if downloaded > release.size:
                                raise ValueError("下载的引擎包超过官方公布的大小。")
                            stream.write(chunk)
                            digest.update(chunk)
                            mib = downloaded // (1024 * 1024)
                            if progress is not None and mib != last_mib:
                                last_mib = mib
                                progress(f"下载引擎 v{release.version}：{downloaded:,} / {release.size:,} 字节")
                    break
            else:
                raise ValueError("GitHub 引擎下载跳转次数过多。")
    except requests.RequestException:
        raise ValueError("连接 GitHub 下载引擎失败，请检查网络或代理。") from None
    if downloaded != release.size or digest.hexdigest() != release.sha256.lower():
        raise ValueError("引擎包大小或 SHA-256 校验失败，请重新下载。")


def _member_name(member: zipfile.ZipInfo) -> str:
    return PurePosixPath(member.filename.replace("\\", "/")).name.casefold()


def _copy_member(archive: zipfile.ZipFile, member: zipfile.ZipInfo, output: Path, maximum: int, cancelled) -> None:
    if not 0 < member.file_size <= maximum:
        raise ValueError("引擎包中的文件大小无效。")
    with archive.open(member) as source, output.open("wb") as destination:
        while chunk := source.read(_CHUNK_SIZE):
            _cancel_check(cancelled)
            destination.write(chunk)


def _verify_windows_x64(executable: Path) -> None:
    size = executable.stat().st_size
    with executable.open("rb") as stream:
        dos_header = stream.read(64)
        if len(dos_header) == 64 and dos_header[:2] == b"MZ":
            pe_offset = struct.unpack_from("<I", dos_header, 60)[0]
            if pe_offset >= len(dos_header):
                stream.seek(pe_offset)
                pe_header = stream.read(26)
                if len(pe_header) == 26 and pe_header[:4] == b"PE\x00\x00":
                    machine, section_count = struct.unpack_from("<HH", pe_header, 4)
                    optional_size, characteristics, magic = struct.unpack_from("<HHH", pe_header, 20)
                    if (machine == 0x8664 and section_count and optional_size >= 0x70
                            and characteristics & 2 and not characteristics & 0x2000 and magic == 0x20B
                            and pe_offset + 24 + optional_size + section_count * 40 <= size):
                        return
    raise ValueError("发行包中没有有效的 Windows x64 代理引擎。")


def _extract_engine(archive_path: Path, staging: Path, cancelled) -> None:
    try:
        with zipfile.ZipFile(archive_path) as archive:
            files = [(member, _member_name(member)) for member in archive.infolist() if not member.is_dir()]
            executables = [member for member, name in files if name in (_EXECUTABLE, "cliproxyapi.exe")]
            if len(executables) != 1:
                raise ValueError("发行包没有唯一的 Windows 代理引擎。")
            executable = staging / _EXECUTABLE
            _copy_member(archive, executables[0], executable, _EXECUTABLE_LIMIT, cancelled)
            _verify_windows_x64(executable)
            license_file = next((member for member, name in files if name in ("license", "license.txt", "license.md")), None)
            if license_file is not None:
                _copy_member(archive, license_file, staging / "CLIProxyAPI-LICENSE.txt", 1024 * 1024, cancelled)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, zlib.error):
        raise ValueError("正式发行版引擎压缩包有误。") from None


def _installed_at_least(installed: EngineInstallation | None, release: EngineRelease) -> Path | None:
    if installed is None:
        return None
    current, requested = version_key(installed.version), version_key(release.version)
    if current > requested:
        raise ValueError("当前可用引擎比所选发行版更新，请重新检查。")
    return installed.path if current == requested else None


def install_verified_engine(
    destination: Path, release: EngineRelease, proxy: str, installed: Callable[[], EngineInstallation | None],
    progress=None, cancelled=None,
) -> Path:
    if (not isinstance(release, EngineRelease) or not version_key(release.version) or type(release.size) is not int
            or not 0 < release.size <= _ARCHIVE_LIMIT or not isinstance(release.sha256, str)
            or not _DIGEST.fullmatch(release.sha256)):
        raise ValueError("引擎发行信息无效，请重新检查。")
    _cancel_check(cancelled)
    if current := _installed_at_least(installed(), release):
        return current
    versions = Path(destination) / _VERSIONS
    versions.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".install-", dir=versions) as directory:
        temporary = Path(directory)
        archive_path = temporary / "engine.zip"
        _download_archive(release, archive_path, proxy, progress, cancelled)
        _cancel_check(cancelled)
        if progress is not None:
            progress(f"正在校验并解压引擎 v{release.version}…")
        staging = temporary / "ready"
        staging.mkdir()
        _extract_engine(archive_path, staging, cancelled)
        (staging / _RECEIPT).write_text(
            f"CLIProxyAPI v{release.version}\n{release.archive_url}\nSHA256: {release.sha256.lower()}\n"
            f"Source: {ENGINE_REPOSITORY}\nLicense: MIT\n",
            encoding="utf-8",
        )
        lock = QLockFile(str(versions / ".install.lock"))
        if not lock.tryLock(0):
            raise ValueError("另一个工具箱窗口正在安装引擎，请重试。")
        try:
            _cancel_check(cancelled)
            if current := _installed_at_least(installed(), release):
                return current
            published = versions / release.version
            # A complete version becomes selectable in one same-volume rename.
            staging.rename(published)
            return published / _EXECUTABLE
        finally:
            lock.unlock()
