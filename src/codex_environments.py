"""Local launch environments for the installed Codex client."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid
from urllib.parse import unquote, urlsplit
from urllib.request import proxy_bypass_environment

import requests
from urllib3.exceptions import HTTPError as TransportError, TimeoutError as TransportTimeout
from urllib3.util import Timeout

from api_members import normalize_base_url
from assistant_data import atomic_bytes, read_protected, write_protected


ENVIRONMENTS = ("official", "api", "pool")
API_ENV_KEY = "OMINI_CODEX_API_KEY"
DEFAULT_API_ID = "api-default"
DEFAULT_OFFICIAL_ID = "official-default"
_EMPTY_API = {"base_url": "", "model": "", "api_key": ""}
_LEGACY_DEFAULTS = {"selected": "official", "api": _EMPTY_API, "pool_model": ""}
_CODEX_ENV_KEYS = frozenset({
    "CODEX_HOME", "CODEX_SQLITE_HOME", "CODEX_ACCESS_TOKEN", "CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL",
    "OPENAI_API_BASE", "CHATGPT_BASE_URL", API_ENV_KEY, "OMINI_CODEX_POOL_KEY",
})
_MAX_CATALOG_BYTES = 2 * 1024 * 1024
_MAX_PROBE_BYTES = 2 * 1024 * 1024
_MAX_MODELS = 1000
_LAUNCH_LOCK = threading.Lock()


def _preview_name(value):
    if not isinstance(value, str) or not 0 < len(name := value.strip()) <= 64:
        raise ValueError("配置名称请填写 1 至 64 个字符。")
    if any(not char.isprintable() or char in "<>" for char in name):
        raise ValueError("配置名称请使用可显示的单行文本。")
    return name


def _is_profile_id(kind, value):
    return isinstance(value, str) and (
        value == f"{kind}-default" or re.fullmatch(rf"{kind}-[a-f0-9]{{32}}", value) is not None
    )


def _stored_api(api):
    if not isinstance(api, dict) or any(
        not isinstance(api.get(key), str) or len(api[key]) > limit
        for key, limit in (("base_url", 2048), ("model", 256), ("api_key", 8192))
    ):
        raise ValueError("Codex API 设置格式有误。")
    return {key: api[key] for key in _EMPTY_API}


def _has_api_settings(api):
    return any(value.strip() for value in api.values())


def _stored_profiles(kind, profiles):
    if not isinstance(profiles, dict):
        raise ValueError("Codex 配置列表格式有误。")
    result = {}
    seen = set()
    for profile_id, data in profiles.items():
        if not _is_profile_id(kind, profile_id) or not isinstance(data, dict):
            raise ValueError("Codex 配置标识有误。")
        name = _preview_name(data.get("name"))
        if name.casefold() in seen:
            raise ValueError("同类配置请使用不同名称。")
        seen.add(name.casefold())
        if kind == "api":
            api = _stored_api(data)
            if api["api_key"] and _contains_api_key(name, api["api_key"]):
                raise ValueError("请将 API Key 填在密钥栏。")
            result[profile_id] = {"name": name, **api}
        else:
            result[profile_id] = {"name": name, "native": profile_id == DEFAULT_OFFICIAL_ID}
    return result


def _routes(data):
    from ai_assistants import DESKTOP_ASSISTANTS

    result = {
        f"assistant/{assistant}": {"assistant": assistant, "environment": None, "profile_id": None, "name": title}
        for assistant, (title, _) in DESKTOP_ASSISTANTS.items() if assistant != "codex"
    }
    result["codex/pool"] = {"assistant": "codex", "environment": "pool", "profile_id": None, "name": "本地账号池"}
    for kind in ("official", "api"):
        for profile_id, profile in data[f"{kind}_profiles"].items():
            result[f"codex/{kind}/{profile_id}"] = {"assistant": "codex", "environment": kind,
                                                    "profile_id": profile_id, "name": profile["name"]}
    return result


def _normalize_store(data):
    if not isinstance(data, dict) or data.get("selected") not in ENVIRONMENTS:
        raise ValueError("Codex 环境设置格式有误。")
    pool_model = data.get("pool_model")
    if not isinstance(pool_model, str) or len(pool_model) > 256:
        raise ValueError("Codex 账号池模型格式有误。")
    if "api_profiles" in data:
        api_profiles = _stored_profiles("api", data["api_profiles"])
    else:
        legacy_api = _stored_api(data.get("api"))
        api_profiles = {DEFAULT_API_ID: {"name": "默认 API", **legacy_api}} if _has_api_settings(legacy_api) else {}
    official_profiles = _stored_profiles("official", data.get("official_profiles", {}))
    api_id = data.get("selected_api")
    if api_id != "" and (not isinstance(api_id, str) or api_id not in api_profiles):
        api_id = next(iter(api_profiles), "")
    official_id = data.get("selected_official")
    if official_id != "" and (not isinstance(official_id, str) or official_id not in official_profiles):
        official_id = DEFAULT_OFFICIAL_ID if DEFAULT_OFFICIAL_ID in official_profiles else next(iter(official_profiles), "")
    normalized = {
        "selected": data["selected"], "pool_model": pool_model,
        "api_profiles": api_profiles, "official_profiles": official_profiles,
        "selected_api": api_id, "selected_official": official_id,
        "api": _stored_api(api_profiles.get(api_id, _EMPTY_API)),
    }
    routes = _routes(normalized)
    favorites = data.get("favorites", [])
    last = data.get("last_launch", "")
    if not isinstance(favorites, list) or not all(isinstance(route, str) for route in favorites):
        raise ValueError("启动收藏格式有误。")
    normalized["favorites"] = list(dict.fromkeys(route for route in favorites if route in routes))
    normalized["last_launch"] = last if isinstance(last, str) and last in routes else ""
    return normalized


def _valid_store(data):
    try:
        _normalize_store(data)
    except ValueError:
        return False
    return True


class CodexEnvironmentStore:
    """Persist named routes and their settings with Windows DPAPI."""

    def __init__(self, root: Path):
        self.path = Path(root) / "codex-environments.json"
        self.error = ""
        self.writable = True
        try:
            data, self.error = read_protected(self.path, _LEGACY_DEFAULTS, _valid_store)
            self.data = _normalize_store(data)
            self._needs_migration = "api_profiles" not in data
        except ValueError as error:
            self.data = _normalize_store(_LEGACY_DEFAULTS)
            self.writable = False
            self._needs_migration = False
            self.error = str(error)

    def save(self, data):
        if not self.writable:
            raise ValueError(self.error)
        if not isinstance(data, dict):
            raise ValueError("Codex 环境设置格式有误。")
        updated = {**self.data, **data}
        if ("api" in data and data["api"] != self.data["api"]
                and updated["api_profiles"] == self.data["api_profiles"]
                and updated["selected_api"] == self.data["selected_api"]):
            # Legacy callers may save this single-profile view. Keep the other named profiles.
            api = _stored_api(data["api"])
            profile_id = updated["selected_api"]
            if not profile_id and updated["api_profiles"] and _has_api_settings(api):
                raise ValueError("请先选择一套 API 配置。")
            if profile_id or _has_api_settings(api):
                profile_id = profile_id or DEFAULT_API_ID
                current = self.data["api_profiles"].get(profile_id, {"name": "默认 API"})
                updated["api_profiles"] = {**updated["api_profiles"], profile_id: {**current, **api}}
                updated["selected_api"] = profile_id
        normalized = _normalize_store(updated)
        if self.data != normalized or self.error or self._needs_migration or not self.path.exists():
            persisted = {key: value for key, value in normalized.items() if key != "api"}
            write_protected(self.path, persisted, recovered=bool(self.error))
        self.data = normalized
        self._needs_migration = False
        self.error = ""

    def _add_profile(self, kind, values, *, profile_id=None):
        key = f"{kind}_profiles"
        profile_id = profile_id or f"{kind}-{uuid.uuid4().hex}"
        self.save({key: {**self.data[key], profile_id: values}, f"selected_{kind}": profile_id})
        return profile_id

    def _replace_profile(self, kind, profile_id, values):
        key = f"{kind}_profiles"
        profiles = self.data[key]
        if profile_id not in profiles:
            raise ValueError("找不到这套 Codex 配置。")
        self.save({key: {**profiles, profile_id: values}})

    def _delete_profile(self, kind, profile_id):
        key = f"{kind}_profiles"
        if profile_id not in self.data[key]:
            raise ValueError("找不到这套 Codex 配置。")
        profiles = {identifier: values for identifier, values in self.data[key].items() if identifier != profile_id}
        self.save({key: profiles})

    def _select_profile(self, kind, profile_id):
        if profile_id not in self.data[f"{kind}_profiles"]:
            raise ValueError("找不到这套 Codex 配置。")
        self.save({f"selected_{kind}": profile_id})

    def add_api_profile(self, name, api=None):
        return self._add_profile("api", {"name": name, **_stored_api(_EMPTY_API if api is None else api)})

    def update_api_profile(self, profile_id, name, api):
        self._replace_profile("api", profile_id, {"name": name, **_stored_api(api)})

    def delete_api_profile(self, profile_id):
        self._delete_profile("api", profile_id)

    def select_api_profile(self, profile_id):
        self._select_profile("api", profile_id)

    def add_official_profile(self, name, *, native=False):
        if native and DEFAULT_OFFICIAL_ID in self.data["official_profiles"]:
            raise ValueError("已有配置沿用 Codex 原有登录。")
        return self._add_profile("official", {"name": name}, profile_id=DEFAULT_OFFICIAL_ID if native else None)

    def rename_official_profile(self, profile_id, name):
        self._replace_profile("official", profile_id, {"name": name})

    def delete_official_profile(self, profile_id):
        # Codex owns its native data and sign-in. Removing a launcher entry only removes metadata.
        self._delete_profile("official", profile_id)

    def select_official_profile(self, profile_id):
        self._select_profile("official", profile_id)

    def resolve_route(self, route_id):
        return _routes(self.data).get(route_id) if isinstance(route_id, str) else None

    def set_favorite(self, route_id, enabled):
        if self.resolve_route(route_id) is None:
            raise ValueError("找不到这条启动路线。")
        favorites = [route for route in self.data["favorites"] if route != route_id]
        if enabled:
            favorites.append(route_id)
        self.save({"favorites": favorites})

    def set_last_launch(self, route_id):
        if self.resolve_route(route_id) is None:
            raise ValueError("找不到这条启动路线。")
        self.save({"last_launch": route_id})


def _valid_model_id(value):
    return (isinstance(value, str) and 0 < len(value) <= 256
            and all(c.isprintable() and not c.isspace() for c in value))


def _model_id(value):
    if not _valid_model_id(value):
        raise ValueError("请填写不含空格的模型 ID。")
    return value


def _contains_api_key(value, key):
    return value == key or (len(key) >= 8 and key in value)


def _validate_catalog_access(settings):
    if not isinstance(settings, dict):
        raise ValueError("请先填写 Codex API 配置。")
    base_url = normalize_base_url(settings.get("base_url", ""), "responses")
    endpoint = urlsplit(base_url)
    if "\\" in base_url or "%" in endpoint.netloc:
        raise ValueError("请填写有效的 API 基础地址。")
    key = settings.get("api_key", "")
    if not isinstance(key, str) or not 0 < len(key) <= 8192 or any(not 33 <= ord(c) <= 126 for c in key):
        raise ValueError("请填写有效的 API Key。")
    path = unquote(endpoint.path)
    if _contains_api_key(endpoint.hostname, key) or _contains_api_key(path, key) or key in path.split("/"):
        raise ValueError("API Key 请填写在密钥栏，地址中请勿包含密钥。")
    return base_url, key


def validate_codex_api(settings):
    base_url, key = _validate_catalog_access(settings)
    model = _model_id(settings.get("model", ""))
    if _contains_api_key(model, key):
        raise ValueError("API Key 请填写在密钥栏，地址和模型 ID 请使用各自的值。")
    return {"base_url": base_url, "model": model, "api_key": key}


class _ResponseTooLarge(Exception):
    pass


def _response_chunks(response, deadline, limit):
    read1 = getattr(response.raw, "read1", None)
    # Older urllib3 versions lack read1. Read a byte at a time there so an
    # incomplete chunk cannot hold a worker indefinitely.
    read_chunk = (lambda: read1(8192)) if read1 else (lambda: response.raw.read(1))
    size = 0
    for chunk in iter(read_chunk, b""):
        if time.monotonic() > deadline:
            raise TimeoutError
        size += len(chunk)
        if size > limit:
            raise _ResponseTooLarge
        yield chunk
    if time.monotonic() > deadline:
        raise TimeoutError


def _json_response(contents):
    try:
        return json.loads(contents)
    except (ValueError, RecursionError):
        return None


def _catalog_contents(response, key, deadline):
    encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if encoding not in ("", "identity"):
        return None, "模型目录返回了压缩内容，可手动填写模型 ID。"
    try:
        contents = b"".join(_response_chunks(response, deadline, _MAX_CATALOG_BYTES))
    except _ResponseTooLarge:
        return None, "模型目录超过读取上限，可手动填写模型 ID。"
    payload = _json_response(contents)
    if not isinstance(payload, dict) or payload.get("error") or not isinstance(payload.get("data"), list):
        return None, "线路可达，响应缺少兼容的模型目录，可手动填写模型 ID。"
    models = set()
    for entry in payload["data"]:
        model = entry.get("id") if isinstance(entry, dict) else None
        if _valid_model_id(model) and not _contains_api_key(model, key):
            models.add(model)
        if len(models) == _MAX_MODELS:
            break
    note = (f"读取到 {len(models)} 个模型。目录查询未发送推理请求。" if models
            else "目录请求成功，未返回可选模型，可手动填写模型 ID。")
    return sorted(models), note


@contextmanager
def _codex_api_response(url, key, profile, *, timeout, read_timeout, payload=None):
    from ai_assistants import proxy_environment

    mode = profile.get("mode", "inherit")
    environment = proxy_environment(profile, {})
    proxies = {}
    if mode == "custom":
        # Check explicit exemptions without changing the application's environment.
        endpoint = urlsplit(url)
        no_proxy = environment["NO_PROXY"].lower()
        bypass = no_proxy.split(",")
        if not (endpoint.hostname in bypass or "*" in bypass or
                proxy_bypass_environment(endpoint.netloc, {"no": no_proxy})):
            proxies = {"http": environment["HTTP_PROXY"], "https": environment["HTTPS_PROXY"]}

    try:
        with requests.Session() as session:
            session.trust_env = mode == "inherit"
            # Prepare directly to prevent inherited .netrc accounts from replacing the API key.
            accept = "text/event-stream, application/json" if payload is not None else "application/json"
            request = requests.Request("POST" if payload is not None else "GET", url, json=payload,
                                       headers={"Authorization": "Bearer " + key, "Accept": accept,
                                                "Accept-Encoding": "identity"}).prepare()
            options = session.merge_environment_settings(request.url, proxies, True, True, None)
            # The adapter sends once. A Session may read a redirect body to prepare response.next.
            with session.get_adapter(request.url).send(request, **options,
                                                       timeout=Timeout(total=timeout, connect=min(timeout, 5),
                                                                       read=min(timeout, read_timeout))) as response:
                yield response
    except (requests.Timeout, TransportTimeout, TimeoutError):
        raise ValueError("API 线路连接或响应超时，请检查网络和代理。") from None
    except (requests.RequestException, TransportError, OSError, ValueError):
        raise ValueError("API 线路连接失败，请检查地址、证书和代理。") from None


def discover_codex_models(settings, profile, *, timeout=10):
    """Read GET /models metadata using the selected profile's proxy policy."""
    base, key = _validate_catalog_access(settings)
    started = time.monotonic()
    models = None
    with _codex_api_response(base + "/models", key, profile, timeout=timeout, read_timeout=5) as response:
        status = response.status_code
        if 200 <= status < 300:
            models, message = _catalog_contents(response, key, started + timeout)
        elif 300 <= status < 400:
            message = "地址返回跳转，请填写最终的 API 基础地址。"
        else:
            message = {
                401: "目录鉴权失败，请检查 API Key。",
                403: "目录权限不足，请检查密钥权限或线路设置。",
                404: "线路可达，模型目录未开放时可手动填写模型 ID。",
                405: "线路可达，模型目录未开放时可手动填写模型 ID。",
                429: "请求受限，请稍后重试。",
            }.get(status, "上游返回异常状态。")
    return {"ok": models is not None, "reachable": True, "status": status, "models": models or [],
            "elapsed_ms": round((time.monotonic() - started) * 1000), "message": f"HTTP {status} · {message}"}


def _streamed_probe_response(chunks):
    pending = bytearray()
    data = []
    for chunk in chunks:
        pending.extend(chunk)
        consumed = 0
        while (newline := pending.find(b"\n", consumed)) >= 0:
            line = pending[consumed:newline].rstrip(b"\r")
            consumed = newline + 1
            if line.startswith(b"data:"):
                data.append(line[5:].lstrip(b" "))
            elif not line and data:
                event = _json_response(b"\n".join(data))
                data.clear()
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "response.completed":
                    return event.get("response")
                if event.get("type") in ("response.failed", "response.incomplete", "error"):
                    return None
        del pending[:consumed]
    return None


def _inference_result(response, deadline):
    encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if encoding not in ("", "identity"):
        return False, "模型接口返回了压缩内容，无法确认测试结果。"
    chunks = _response_chunks(response, deadline, _MAX_PROBE_BYTES)
    try:
        content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        result = (_streamed_probe_response(chunks) if content_type == "text/event-stream"
                  else _json_response(b"".join(chunks)))
    except _ResponseTooLarge:
        return False, "模型响应超过读取上限。"
    if (not isinstance(result, dict) or result.get("error") or result.get("status") not in (None, "completed")
            or not isinstance(result.get("output"), list) or not result["output"]):
        return False, "模型接口未返回完整的 Responses 推理结果。"
    return True, "已发送 Hi，模型调用成功。"


def probe_codex_api(settings, profile, *, timeout=30):
    """Send one Codex-compatible Responses inference request with the configured model."""
    api = validate_codex_api(settings)
    payload = {"model": api["model"],
               "input": [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Hi"}]}],
               "instructions": "Reply briefly.", "stream": True, "store": False}
    started = time.monotonic()
    ok = False
    with _codex_api_response(api["base_url"] + "/responses", api["api_key"], profile, timeout=timeout,
                            read_timeout=timeout, payload=payload) as response:
        status = response.status_code
        if 200 <= status < 300:
            ok, message = _inference_result(response, started + timeout)
        elif 300 <= status < 400:
            message = "地址返回跳转，请填写最终的 API 基础地址。"
        else:
            message = {
                400: "模型请求被拒绝，请检查模型 ID 和 Responses 接口。",
                401: "模型鉴权失败，请检查 API Key。",
                403: "模型权限不足，请检查密钥权限或线路设置。",
                404: "模型或 Responses 接口未找到，请检查模型 ID 和地址。",
                405: "该地址未开放 Responses 推理请求。",
                429: "模型请求受限，请检查额度或稍后重试。",
            }.get(status, "模型接口返回异常状态。")
    elapsed = round((time.monotonic() - started) * 1000)
    return {"ok": ok, "reachable": True, "status": status, "elapsed_ms": elapsed,
            "message": f"HTTP {status} · {message} · {elapsed} ms"}


def _api_codex_home(root, api, profile_id):
    # An older process still has its launch key even when the next launch changes providers.
    provider = f'{api["base_url"]}\0{api["model"]}'.encode("utf-8")
    directory = Path(root) / "codex-api"
    if profile_id != DEFAULT_API_ID:
        directory /= profile_id
    home = (directory / hashlib.sha256(provider).hexdigest()[:20]).resolve()
    contents = "\n".join((
        f'model = {json.dumps(api["model"], ensure_ascii=False)}',
        'model_provider = "omini_api"',
        'cli_auth_credentials_store = "ephemeral"',
        '',
        '[model_providers.omini_api]',
        'name = "Omini API 配置"',
        f'base_url = {json.dumps(api["base_url"], ensure_ascii=False)}',
        'wire_api = "responses"',
        f'env_key = "{API_ENV_KEY}"',
        'requires_openai_auth = false',
        '',
        '[shell_environment_policy]',
        f'exclude = ["{API_ENV_KEY}"]',
        '',
    ))
    atomic_bytes(home / "config.toml", contents.encode("utf-8"))
    return home


def _official_codex_home(root, profile_id):
    home = (Path(root) / "codex-official" / profile_id).resolve()
    config = home / "config.toml"
    if not config.exists():
        # Codex manages its own sign-in. Its keyring account is scoped to CODEX_HOME.
        atomic_bytes(config, b'model_provider = "openai"\ncli_auth_credentials_store = "keyring"\n')
    return home


def codex_child_environment(environment, mode, root, api, *, profile_id=None):
    child = {key: value for key, value in environment.items() if key.upper() not in _CODEX_ENV_KEYS}
    if mode == "api":
        api = validate_codex_api(api)
        profile_id = profile_id or DEFAULT_API_ID
        if not _is_profile_id("api", profile_id):
            raise ValueError("Codex API 配置标识有误。")
        child["CODEX_HOME"] = str(_api_codex_home(root, api, profile_id))
        child[API_ENV_KEY] = api["api_key"]
    elif mode == "official" and profile_id not in (None, DEFAULT_OFFICIAL_ID):
        if not _is_profile_id("official", profile_id):
            raise ValueError("Codex 官方配置标识有误。")
        child["CODEX_HOME"] = str(_official_codex_home(root, profile_id))
    return child


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
        ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
        ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
        ("name", wintypes.WCHAR * wintypes.MAX_PATH),
    ]


def _windows_process_images(names):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    snapshot.restype = wintypes.HANDLE
    first, advance = kernel.Process32FirstW, kernel.Process32NextW
    for enum in (first, advance):
        enum.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
        enum.restype = wintypes.BOOL
    query_session = kernel.ProcessIdToSessionId
    query_session.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    query_session.restype = wintypes.BOOL
    open_process = kernel.OpenProcess
    open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    open_process.restype = wintypes.HANDLE
    image_name = kernel.QueryFullProcessImageNameW
    image_name.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    image_name.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL

    session = wintypes.DWORD()
    if not query_session(os.getpid(), ctypes.byref(session)):
        raise ctypes.WinError(ctypes.get_last_error())
    handle = snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    entries = []
    try:
        entry = _ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        current = first(handle, ctypes.byref(entry))
        while current:
            if entry.name.casefold() in names:
                owner = wintypes.DWORD()
                if query_session(entry.pid, ctypes.byref(owner)) and owner.value == session.value:
                    process = open_process(0x1000, False, entry.pid)  # PROCESS_QUERY_LIMITED_INFORMATION
                    if process:
                        try:
                            buffer = ctypes.create_unicode_buffer(32768)
                            length = wintypes.DWORD(len(buffer))
                            if image_name(process, 0, buffer, ctypes.byref(length)):
                                entries.append(buffer.value)
                            elif ctypes.get_last_error() == 5:
                                entries.append(None)
                        finally:
                            close(process)
                    elif ctypes.get_last_error() == 5:
                        entries.append(None)
            current = advance(handle, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        close(handle)
    return entries


def _codex_desktop_running(program):
    if sys.platform != "win32":
        return False
    selected = Path(program).expanduser() if program else None
    names = {"codex.exe", "chatgpt.exe"}
    if selected and selected.suffix.lower() == ".exe":
        names.add(selected.name.casefold())
        selected = selected.absolute()
    else:
        selected = None
    local = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Programs"
    known = (local / "Codex", local / "ChatGPT")
    for process in _windows_process_images(names):
        if process is None:
            # A matching process in this session may be running elevated.
            return True
        path = Path(process)
        if path == selected or path.parent in known:
            return True
        # Match the Windows desktop host, rather than Codex's package-internal CLI.
        package = path.parent.parent.name.casefold()
        if (path.parent.name.casefold() == "app" and package.endswith("_2p2nqsd0c76g0")
                and package.startswith(("openai.codex_", "openai.chatgpt_"))):
            return True
    return False


def launch_primary_codex(profile):
    """Open the installed desktop app using its regular Windows launch entry."""
    from ai_assistants import (
        _CODEX_PACKAGE_FAMILY, _codex_store_alias, _desktop_executable,
        _is_store_executable, _registered_desktop_program, detect_program,
    )

    if sys.platform == "win32":
        store_id = _CODEX_PACKAGE_FAMILY + "!App" if _codex_store_alias() else None
        if target := _registered_desktop_program("codex", store_id):
            os.startfile(target)
            return None

    program = _desktop_executable("codex", profile.get("program", ""))
    if program is None or _is_store_executable("codex", program):
        program = _desktop_executable("codex", detect_program("codex", desktop=True))
    if program is None or _is_store_executable("codex", program):
        raise ValueError("未找到 Codex 桌面主程序，请先安装客户端或检测程序。")
    if sys.platform == "win32":
        os.startfile(str(program), cwd=str(program.parent))
        return None
    return subprocess.Popen([str(program)], cwd=str(program.parent)).pid


def launch_codex(profile, *, root, environment, api=None, pool=None, profile_id=None):
    from ai_assistants import launch_assistant

    if environment not in ENVIRONMENTS:
        raise ValueError("请选择有效的 Codex 环境。")
    if profile_id is not None and (environment == "pool" or not _is_profile_id(environment, profile_id)):
        raise ValueError("Codex 启动配置标识有误。")
    if environment == "official" and profile_id in (None, DEFAULT_OFFICIAL_ID):
        return launch_primary_codex(profile)
    if environment == "pool":
        if not isinstance(pool, dict) or not pool.get("api_key"):
            raise ValueError("请先启动本地账号池。")
        if type(pool.get("port")) is not int or not 1 <= pool["port"] <= 65535:
            raise ValueError("本地账号池端口有误。")
        _model_id(pool.get("model", ""))
    with _LAUNCH_LOCK:
        try:
            running = _codex_desktop_running(profile.get("program", ""))
        except OSError as error:
            raise ValueError("无法确认 Codex 桌面版是否已退出，请关闭客户端后重试。") from error
        if running:
            raise ValueError("请先完全退出正在运行的 Codex 或 ChatGPT 桌面版，再启动所选配置。")
        return launch_assistant("codex", {**profile, "desktop": True}, root=root,
                                pool=pool if environment == "pool" else None, codex_mode=environment,
                                codex_api=api if environment == "api" else None, codex_profile_id=profile_id)
