"""Verified local installers and GitHub Release updates."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import quote, urljoin, urlsplit

import requests

from desktop_credentials import protect_password, unprotect_password
from project_paths import PROJECT_ROOT
from public_update_feed import FEED_NAME, VERSION_PATTERN, inventory

REPOSITORY = "csy5522522/Omini-Duck"
API_ROOT = "https://api.github.com"
DOWNLOAD_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
                  "github-releases.githubusercontent.com"}


class UpdateError(ValueError):
    pass


class UpdateCancelled(UpdateError):
    pass


class _RateLimited(UpdateError):
    pass


def _anonymous(request):
    # requests may otherwise load credentials from the user's .netrc on redirects.
    request.headers.pop("Authorization", None)
    return request


def version_tuple(value):
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", value.strip())
    if not match:
        raise UpdateError("版本号格式有误，应为 v1.2.3 形式的正式版本。")
    return tuple(map(int, match.groups()))


@dataclass(frozen=True)
class Release:
    version: str
    tag: str
    notes: str
    asset_id: int | None
    asset_name: str
    size: int
    digest: str
    checksum_id: int | None
    from_version: str = ""
    full: Release | None = None


@dataclass(frozen=True)
class Installer:
    path: Path
    sha256: str
    version: str


@dataclass(frozen=True)
class Delta:
    path: Path
    sha256: str
    version: str
    from_version: str


def _local_installer_names(version):
    return (f"Omini-Duck-Pro-{version}-Setup.exe",)


def _desktop_directory():
    if sys.platform == "win32":
        buffer = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        # CSIDL_DESKTOPDIRECTORY also follows redirected Windows desktop folders.
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buffer) == 0:
            return Path(buffer.value)
    return Path.home() / "Desktop"


def find_local_installer(version):
    version = ".".join(map(str, version_tuple(version)))
    roots = [PROJECT_ROOT, _desktop_directory() / "Omini Duck"]
    folders = []
    if getattr(sys, "frozen", False):
        executable_dir = Path(sys.executable).parent
        roots.insert(0, executable_dir)
        folders.append(executable_dir)
    for root in dict.fromkeys(roots):
        artifacts = root / "artifacts"
        runs = artifacts / "windows-release" / f"v{version}"
        for manifest in sorted(runs.glob("*/release-manifest.json"), reverse=True):
            folders.append(manifest.parent / "assets")
        folders.append(artifacts / "installers" / version)
    for folder in folders:
        for name in _local_installer_names(version):
            path = folder / name
            if path.is_file() and path.with_suffix(".exe.sha256").is_file():
                return path
    return None


def _windows_installer_metadata(path):
    if sys.platform != "win32":
        raise UpdateError("请在 Windows 上核对安装包。")
    api = ctypes.windll.version
    size_attr = api.GetFileVersionInfoSizeW
    size_attr.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD))
    size_attr.restype = wintypes.DWORD
    read_attr = api.GetFileVersionInfoW
    read_attr.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
    read_attr.restype = wintypes.BOOL
    query = api.VerQueryValueW
    query.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
                      ctypes.POINTER(wintypes.UINT))
    query.restype = wintypes.BOOL
    size = size_attr(str(path), None)
    if not 0 < size <= 1024 * 1024:
        raise UpdateError("安装包缺少 Windows 产品版本信息。")
    data = ctypes.create_string_buffer(size)
    if not read_attr(str(path), 0, size, data):
        raise UpdateError("读取安装包的 Windows 产品版本信息失败。")

    address, length = ctypes.c_void_p(), wintypes.UINT()
    if not query(data, r"\VarFileInfo\Translation", ctypes.byref(address), ctypes.byref(length)):
        raise UpdateError("安装包缺少 Windows 产品版本信息。")
    translations = tuple((wintypes.WORD * (length.value // 2)).from_address(address.value))

    def value(key):
        if query(data, key, ctypes.byref(address), ctypes.byref(length)):
            return ctypes.wstring_at(address, length.value).rstrip("\0").strip()
        return ""

    for language, codepage in zip(translations[::2], translations[1::2]):
        prefix = rf"\StringFileInfo\{language:04x}{codepage:04x}"
        product, version = value(prefix + r"\ProductName"), value(prefix + r"\ProductVersion")
        if product and version:
            return product, version
    raise UpdateError("安装包缺少 Windows 产品版本信息。")


def local_installer(path, current_version):
    current = version_tuple(current_version)
    try:
        path = Path(path).resolve(strict=True)
    except OSError as error:
        raise UpdateError("找不到选中的本地安装包。") from error
    filename_version = re.search(r"-([0-9]+\.[0-9]+\.[0-9]+)-setup\.exe$", path.name.casefold())
    if not path.is_file() or not filename_version:
        raise UpdateError("请选择 Omini Duck Pro 的正式安装包。")
    target = version_tuple(filename_version[1])
    version = ".".join(map(str, target))
    if path.name.casefold() not in {name.casefold() for name in _local_installer_names(version)}:
        raise UpdateError("请选择 Omini Duck Pro 的正式安装包。")
    if target < current:
        raise UpdateError(f"安装包 v{version} 低于当前版本 v{'.'.join(map(str, current))}。请选择当前版本或更新版本。")
    sidecar = path.with_name(path.name + ".sha256")
    try:
        with sidecar.open("rb") as stream:
            checksum = stream.read(4097)
        if len(checksum) > 4096:
            raise UpdateError("安装包的 SHA-256 校验文件格式有误。")
        line = checksum.decode("utf-8-sig").strip()
    except (OSError, UnicodeError) as error:
        raise UpdateError("请将可读取的 .exe.sha256 校验文件放在安装包旁。") from error
    match = re.fullmatch(r"([A-Fa-f0-9]{64})(?:[ \t]+\*?([^\r\n]+))?", line)
    if not match or match[2] and match[2].casefold() != path.name.casefold():
        raise UpdateError("安装包的 SHA-256 校验文件有误，或对应另一个文件。")
    artifact = Installer(path, match[1].lower(), version)
    verify_installer(artifact)
    product, installed_version = _windows_installer_metadata(path)
    if product != "Omini Duck Pro" or installed_version != version:
        raise UpdateError(f"安装包的 Windows 产品与版本必须匹配 Omini Duck Pro v{version}。")
    return artifact


def select_release(data, current_version=None):
    if data.get("draft") or data.get("prerelease"):
        raise UpdateError("更新源未提供正式发布版本。")
    tag = data.get("tag_name", "")
    version_tuple(tag)
    version = tag.lstrip("v")
    accepted = {f"omini-toolbox-{version}-setup.exe", f"omini工具箱-{version}-setup.exe", f"omini.-{version}-setup.exe"}
    assets = [item for item in data.get("assets", []) if item.get("state") == "uploaded"]
    installers = [item for item in assets if str(item.get("name", "")).lower() in accepted]
    if len(installers) != 1:
        raise UpdateError("此版本尚未提供对应的 Windows 安装包，请在发布页检查附件。")
    notes = str(data.get("body") or "此版本未填写更新说明。")[:20000]
    full = _release_asset(installers[0], assets, version, tag, notes)
    if current_version is None or version_tuple(version) <= version_tuple(current_version):
        return full
    name = f"Omini-Toolbox-{current_version}-to-{version}-Delta.zip"
    patches = [item for item in assets if item.get("name") == name]
    if len(patches) == 1:
        return _release_asset(patches[0], assets, version, tag, notes, current_version, full)
    return full


def _release_asset(asset, assets, version, tag, notes, from_version="", full=None):
    size = asset.get("size", 0)
    if type(size) is not int or not 0 < size < 2 * 1024 ** 3:
        raise UpdateError("安装包大小信息有误。")
    digest = asset.get("digest") or ""
    digest = digest[7:] if re.fullmatch(r"sha256:[a-fA-F0-9]{64}", digest) else ""
    checksums = [item for item in assets if item.get("name") == asset["name"] + ".sha256"]
    checksum = checksums[0] if len(checksums) == 1 else None
    if from_version and (not digest or not checksum):
        return full
    if not digest and not checksum:
        raise UpdateError("发布版本缺少 SHA-256 校验信息，暂未启用下载安装。")
    try:
        asset_id = int(asset["id"])
        checksum_id = int(checksum["id"]) if checksum else None
        if asset_id <= 0 or checksum_id is not None and checksum_id <= 0:
            raise ValueError()
    except (KeyError, TypeError, ValueError) as error:
        raise UpdateError("安装包附件信息有误。") from error
    return Release(version, tag, notes, asset_id, asset["name"], size, digest.lower(), checksum_id,
                   from_version, full)


class TokenStore:
    def __init__(self, path):
        self.path = Path(path)
        self.error = ""
        self.token = ""
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                self.token = unprotect_password(data.get("token_protected", ""))
            except (OSError, ValueError, TypeError, RuntimeError):
                self.error = "更新凭据读取失败，请重新填写 GitHub Token。原配置已保留。"

    def save(self, token, remember):
        if not remember or not token:
            self.path.unlink(missing_ok=True)
            self.token = ""
            return
        encrypted = protect_password(token)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({"token_protected": encrypted}), encoding="utf-8")
        os.replace(temp, self.path)
        self.token = token


class GitHubUpdater:
    _anonymous_api_retry = 0.0

    def __init__(self, current_version, token="", api_root=API_ROOT):
        version_tuple(current_version)
        self.current_version = current_version
        self.token = token.strip()
        if any(char.isspace() for char in self.token):
            raise UpdateError("GitHub Token 中含有空格或换行，请重新填写。")
        self.api_root = api_root.rstrip("/")
        self.api_origin = urlsplit(self.api_root)
        self._api_retry = 0.0
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "Omini-Toolbox-Updater/" + current_version,
                                     "X-GitHub-Api-Version": "2022-11-28"})

    def close(self):
        self.session.close()

    def _valid_url(self, url):
        parsed = urlsplit(url)
        own_origin = (parsed.scheme, parsed.netloc) == (self.api_origin.scheme, self.api_origin.netloc)
        if parsed.username or parsed.password or parsed.fragment:
            return False
        if own_origin:
            return True
        return parsed.scheme == "https" and parsed.hostname in DOWNLOAD_HOSTS and parsed.port in (443, None)

    def _open(self, endpoint, accept):
        url = self.api_root + f"/repos/{REPOSITORY}/" + endpoint
        return self._open_url(url, accept)

    def _open_url(self, url, accept, *, public_file="", public_tag=""):
        observed_tag = ""
        for _ in range(6):
            if not self._valid_url(url):
                raise UpdateError("下载地址不属于 GitHub 官方分发域名，已停止下载。")
            parsed = urlsplit(url)
            own_origin = (parsed.scheme, parsed.netloc) == (self.api_origin.scheme, self.api_origin.netloc)
            if public_file:
                if parsed.hostname not in DOWNLOAD_HOSTS:
                    raise UpdateError("下载地址不属于 GitHub 官方分发域名。")
                if parsed.hostname == "github.com":
                    prefix = f"/{REPOSITORY}/releases/"
                    match = re.fullmatch(re.escape(prefix) + rf"download/(v?{VERSION_PATTERN})/" +
                                         re.escape(quote(public_file, safe="")), parsed.path)
                    if match and (not public_tag or match[1] == public_tag):
                        observed_tag = match[1]
                    elif public_tag or parsed.path != prefix + "latest/download/" + FEED_NAME:
                        raise UpdateError("更新附件跳转到了其他仓库或版本。")
            headers = {"Accept": accept}
            # Release assets redirect to signed storage URLs; never forward the token.
            api_request = own_origin and not public_file
            if self.token and api_request:
                headers["Authorization"] = "Bearer " + self.token
            try:
                response = self.session.get(url, headers=headers, stream=True,
                                            auth=None if api_request else _anonymous,
                                            allow_redirects=False, timeout=(10, 20))
            except requests.RequestException as error:
                raise UpdateError("连接 GitHub 失败，请检查网络或代理后重试。") from error
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("Location", "")
                response.close()
                if not location:
                    raise UpdateError("GitHub 下载跳转缺少目标地址。")
                url = urljoin(url, location)
                continue
            if not response.ok:
                status = response.status_code
                if api_request and self.api_root == API_ROOT and self._rate_limited(response):
                    self._remember_limit(response)
                    response.close()
                    raise _RateLimited("更新服务暂时限流。")
                response.close()
                errors = {401: "GitHub Token 已失效或填写有误，请更新凭据。",
                          403: "GitHub 拒绝访问，请检查 Token 的仓库读取权限或 API 调用限额。",
                          404: "未找到 GitHub 正式发布版本，请在发布页查看。",
                          429: "GitHub 请求过于频繁，请稍后重试。"}
                raise UpdateError(errors.get(status, f"GitHub 返回 HTTP {status}，请稍后重试。"))
            if observed_tag:
                response.omini_release_tag = observed_tag
            return response
        raise UpdateError("GitHub 下载跳转次数过多。")

    @staticmethod
    def _rate_limited(response):
        if response.status_code == 429:
            return True
        if response.status_code != 403:
            return False
        if response.headers.get("X-RateLimit-Remaining") == "0" or response.headers.get("Retry-After"):
            return True
        try:
            message = next(response.iter_content(4096), b"").lower()
        except requests.RequestException:
            return False
        return b"api rate limit exceeded" in message or b"secondary rate limit" in message

    def _remember_limit(self, response):
        delay = 60
        retry = response.headers.get("Retry-After", "")
        reset = response.headers.get("X-RateLimit-Reset", "")
        if re.fullmatch(r"[0-9]{1,12}", retry):
            delay = int(retry)
        elif re.fullmatch(r"[0-9]{1,12}", reset):
            delay = int(reset) - time.time()
        self._api_retry = time.monotonic() + min(max(delay, 1), 3600)
        if not self.token:
            GitHubUpdater._anonymous_api_retry = self._api_retry

    def _use_public(self):
        until = self._api_retry if self.token else GitHubUpdater._anonymous_api_retry
        return self.api_root == API_ROOT and time.monotonic() < until

    @staticmethod
    def _body(response, limit):
        try:
            chunks = []
            length = 0
            for chunk in response.iter_content(65536):
                length += len(chunk)
                if length > limit:
                    raise UpdateError("GitHub 响应超过预期大小。")
                chunks.append(chunk)
            return b"".join(chunks)
        except requests.RequestException as error:
            raise UpdateError("读取 GitHub 响应时连接中断，请重试。") from error
        finally:
            response.close()

    def check(self):
        try:
            release = None
            if not self._use_public():
                try:
                    response = self._open("releases/latest", "application/vnd.github+json")
                    data = json.loads(self._body(response, 2 * 1024 * 1024))
                    release = select_release(data, self.current_version)
                except _RateLimited:
                    pass
            if release is None:
                release = self._public_latest()
        except (json.JSONDecodeError, TypeError, AttributeError) as error:
            raise UpdateError("GitHub 返回的版本信息格式有误。") from error
        return release if version_tuple(release.version) > version_tuple(self.current_version) else None

    def _public_latest(self):
        url = f"https://github.com/{REPOSITORY}/releases/latest/download/{FEED_NAME}"
        response = self._open_url(url, "application/octet-stream", public_file=FEED_NAME)
        try:
            feed = json.loads(self._body(response, 128 * 1024))
            files = inventory(feed)
        except (ValueError, TypeError, UnicodeError) as error:
            raise UpdateError("公开更新清单校验失败。") from error
        version = feed["version"]
        tag = "v" + version
        if getattr(response, "omini_release_tag", tag) != tag:
            raise UpdateError("公开更新清单与发布版本不匹配。")
        name = f"Omini-Toolbox-{version}-Setup.exe"
        row = files[name]
        full = Release(version, tag, "", None, name, row["size"], row["sha256"], None)
        name = f"Omini-Toolbox-{self.current_version}-to-{version}-Delta.zip"
        if name in files:
            row = files[name]
            return Release(version, tag, "", None, name, row["size"], row["sha256"], None, self.current_version, full)
        return full

    def _asset_response(self, release, *, checksum=False):
        asset_id = release.checksum_id if checksum else release.asset_id
        if asset_id is not None and not self._use_public():
            try:
                return self._open(f"releases/assets/{asset_id}", "application/octet-stream")
            except _RateLimited:
                pass
        version, tag = release.version, release.tag
        if not re.fullmatch(VERSION_PATTERN, version) or tag not in (version, "v" + version):
            raise UpdateError("更新附件版本号无效。")
        if release.from_version:
            expected = {f"Omini-Toolbox-{self.current_version}-to-{version}-Delta.zip"}
        else:
            expected = {f"Omini-Toolbox-{version}-Setup.exe", f"Omini工具箱-{version}-Setup.exe", f"Omini.-{version}-Setup.exe"}
        if release.asset_name.casefold() not in {s.casefold() for s in expected}:
            raise UpdateError("更新附件名称与版本不匹配。")
        name = release.asset_name + (".sha256" if checksum else "")
        url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{quote(name, safe='')}"
        return self._open_url(url, "application/octet-stream", public_file=name, public_tag=tag)

    def _expected_hash(self, release):
        digest = release.digest
        if release.checksum_id or release.asset_id is None:
            response = self._asset_response(release, checksum=True)
            text = self._body(response, 65536).decode("utf-8-sig", "replace")
            checksum = ""
            for line in text.splitlines():
                match = re.fullmatch(r"([a-fA-F0-9]{64})(?:\s+\*?(.+))?", line.strip())
                if match and (not match[2] or match[2] == release.asset_name):
                    checksum = match[1].lower()
                    break
            if not checksum or digest and digest != checksum:
                raise UpdateError("发布页的 SHA-256 校验信息不一致，请等待发布者修正。")
            digest = checksum
        if not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise UpdateError("缺少有效的 SHA-256 校验值。")
        return digest

    @staticmethod
    def installer_name(version):
        return f"Omini-Toolbox-{version}-Setup.exe"

    def download(self, release, directory, cancel=None, progress=None):
        if version_tuple(release.version) <= version_tuple(self.current_version):
            raise UpdateError("此版本不高于当前版本，无需下载安装。")
        cancel = cancel or threading.Event()
        if cancel.is_set():
            raise UpdateCancelled("更新下载已取消。")
        digest = self._expected_hash(release)
        folder = Path(directory).resolve() / release.version
        folder.mkdir(parents=True, exist_ok=True)
        if release.from_version:
            if release.from_version != self.current_version:
                raise UpdateError("增量包与当前版本不匹配。")
            target = folder / f"Omini-Toolbox-{self.current_version}-to-{release.version}-Delta.zip"
            artifact = Delta(target, digest, release.version, self.current_version)
            magic = b"PK\x03\x04"
        else:
            target = folder / self.installer_name(release.version)
            artifact = Installer(target, digest, release.version)
            magic = b"MZ"
        if target.exists():
            try:
                _verify_download(artifact, magic)
                if target.stat().st_size == release.size:
                    if progress:
                        progress(release.size, release.size)
                    return artifact
            except UpdateError:
                pass
        temp = None
        response = None
        try:
            response = self._asset_response(release)
            downloaded = 0
            hasher = hashlib.sha256()
            with tempfile.NamedTemporaryFile(dir=folder, prefix=target.name + ".", suffix=".part", delete=False) as stream:
                temp = Path(stream.name)
                for chunk in response.iter_content(256 * 1024):
                    if cancel.is_set():
                        raise UpdateCancelled("更新下载已取消。")
                    if not chunk:
                        continue
                    downloaded += len(chunk)
                    if downloaded > release.size:
                        raise UpdateError("下载内容超过安装包标注大小，已停止下载。")
                    stream.write(chunk)
                    hasher.update(chunk)
                    if progress:
                        progress(downloaded, release.size)
                stream.flush()
                os.fsync(stream.fileno())
            if cancel.is_set():
                raise UpdateCancelled("更新下载已取消。")
            if downloaded != release.size or hasher.hexdigest() != digest:
                raise UpdateError("安装包大小或 SHA-256 校验未通过，请重新下载。")
            with temp.open("rb") as stream:
                if stream.read(len(magic)) != magic:
                    raise UpdateError("下载的更新文件格式有误，请重新下载。")
            os.replace(temp, target)
            return artifact
        except requests.RequestException as error:
            raise UpdateError("安装包下载中断，请重试。") from error
        except OSError as error:
            raise UpdateError("更新文件保存失败，请检查磁盘空间与目录权限。") from error
        finally:
            if response is not None:
                response.close()
            if temp is not None:
                temp.unlink(missing_ok=True)


class ProUpdater(GitHubUpdater):
    """Keep the desktop on Pro even when the newest GitHub release is main."""

    @staticmethod
    def installer_name(version):
        return _local_installer_names(version)[0]

    def check(self):
        try:
            response = self._open("releases?per_page=100", "application/vnd.github+json")
            entries = json.loads(self._body(response, 8 * 1024 * 1024))
            if not isinstance(entries, list):
                raise UpdateError("GitHub 版本列表格式有误。")
            candidates = []
            for entry in entries:
                tag = entry.get("tag_name", "")
                if not entry.get("draft") and re.fullmatch(r"pro-v" + VERSION_PATTERN, tag):
                    version = tag[5:]
                    if version_tuple(version) > version_tuple(self.current_version):
                        candidates.append((version_tuple(version), entry))
            if not candidates:
                return None
            entry = max(candidates, key=lambda item: item[0])[1]
            tag = entry["tag_name"]
            name = self.installer_name(tag[5:])
            assets = [a for a in entry["assets"] if a.get("state") == "uploaded"]
            matches = [a for a in assets if a["name"] == name]
            if len(matches) != 1:
                raise UpdateError("专业版发布中缺少对应版本的完整安装包。")
            return _release_asset(matches[0], assets, tag[5:], tag, str(entry.get("body") or "")[:20000])
        except (TypeError, AttributeError, KeyError, json.JSONDecodeError) as exc:
            raise UpdateError("GitHub 专业版发布信息格式有误。") from exc

    def _asset_response(self, release, *, checksum=False):
        if release.tag != "pro-v" + release.version or release.asset_name != self.installer_name(release.version):
            raise UpdateError("更新文件不属于专业版。")
        asset_id = release.checksum_id if checksum else release.asset_id
        return self._open(f"releases/assets/{asset_id}", "application/octet-stream")


def verify_installer(artifact):
    if not isinstance(artifact, Installer):
        raise UpdateError("请选择 Windows 安装包。")
    _verify_download(artifact, b"MZ")


def _verify_download(artifact, magic):
    try:
        with artifact.path.open("rb") as stream:
            if stream.read(len(magic)) != magic:
                raise UpdateError("更新安装包格式有误，请重新下载。")
            stream.seek(0)
            if hashlib.file_digest(stream, "sha256").hexdigest() != artifact.sha256:
                raise UpdateError("更新安装包已变化，校验未通过，请重新下载。")
    except OSError as error:
        raise UpdateError("更新安装包读取失败，请重新下载。") from error


def launch_installer(artifact):
    verify_installer(artifact)
    environment = os.environ.copy()
    # A frozen app restarting through Setup must not pass its PyInstaller
    # child-process state to the newly installed application.
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return subprocess.Popen([str(artifact.path), "/SP-", "/NORESTART"], close_fds=True, env=environment)
