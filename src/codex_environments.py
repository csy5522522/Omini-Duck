"""Local launch environments for the installed Codex client."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import time
from urllib.parse import unquote, urlsplit
from urllib.request import proxy_bypass_environment

import requests
from urllib3.exceptions import HTTPError as TransportError, TimeoutError as TransportTimeout
from urllib3.util import Timeout

from api_members import normalize_base_url
from assistant_data import atomic_bytes, read_protected, write_protected


ENVIRONMENTS = ("official", "api", "pool")
API_ENV_KEY = "OMINI_CODEX_API_KEY"
_DEFAULTS = {"selected": "official", "api": {"base_url": "", "model": "", "api_key": ""}, "pool_model": ""}
_CODEX_ENV_KEYS = frozenset({
    "CODEX_HOME", "CODEX_ACCESS_TOKEN", "CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL",
    "OPENAI_API_BASE", "CHATGPT_BASE_URL", API_ENV_KEY, "OMINI_CODEX_POOL_KEY",
})
_MAX_CATALOG_BYTES = 2 * 1024 * 1024
_MAX_MODELS = 1000


def _valid_store(data):
    api = data.get("api")
    return (
        data.get("selected") in ENVIRONMENTS and isinstance(api, dict)
        and all(isinstance(api.get(key), str) and len(api[key]) <= limit
                for key, limit in (("base_url", 2048), ("model", 256), ("api_key", 8192)))
        and isinstance(data.get("pool_model"), str) and len(data["pool_model"]) <= 256
    )


class CodexEnvironmentStore:
    """Persist the selected mode, gateway key, and pool model with Windows DPAPI."""

    def __init__(self, root: Path):
        self.path = Path(root) / "codex-environments.json"
        self.error = ""
        self.writable = True
        try:
            self.data, self.error = read_protected(self.path, _DEFAULTS, _valid_store)
        except ValueError as error:
            self.data = {**_DEFAULTS, "api": dict(_DEFAULTS["api"])}
            self.writable = False
            self.error = str(error)

    def save(self, data):
        if not self.writable:
            raise ValueError(self.error)
        if not isinstance(data, dict) or not _valid_store(data):
            raise ValueError("Codex 环境设置格式有误。")
        normalized = {"selected": data["selected"], "api": {key: data["api"][key] for key in _DEFAULTS["api"]},
                      "pool_model": data["pool_model"]}
        if self.data != normalized or self.error or not self.path.exists():
            write_protected(self.path, normalized, recovered=bool(self.error))
        self.data = normalized
        self.error = ""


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


def _catalog_contents(response, key, deadline):
    encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if encoding not in ("", "identity"):
        return None, "模型目录返回了压缩内容，可手动填写模型 ID。"

    contents = bytearray()
    read1 = getattr(response.raw, "read1", None)
    # Older urllib3 versions lack read1. Read a byte at a time there so an
    # incomplete chunk cannot hold a worker indefinitely.
    read_chunk = (lambda: read1(8192)) if read1 else (lambda: response.raw.read(1))
    for chunk in iter(read_chunk, b""):
        if time.monotonic() > deadline:
            raise TimeoutError
        if len(contents) + len(chunk) > _MAX_CATALOG_BYTES:
            return None, "模型目录超过读取上限，可手动填写模型 ID。"
        contents.extend(chunk)
    if time.monotonic() > deadline:
        raise TimeoutError
    try:
        payload = json.loads(contents)
    except (ValueError, RecursionError):
        payload = None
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


def discover_codex_models(settings, profile, *, timeout=10):
    """Read GET /models metadata using the selected profile's proxy policy."""
    from ai_assistants import proxy_environment

    base, key = _validate_catalog_access(settings)
    mode = profile.get("mode", "inherit")
    environment = proxy_environment(profile, {})
    url = base + "/models"
    proxies = {}
    if mode == "custom":
        # Check explicit exemptions without changing the application's environment.
        endpoint = urlsplit(url)
        no_proxy = environment["NO_PROXY"].lower()
        bypass = no_proxy.split(",")
        if not (endpoint.hostname in bypass or "*" in bypass or
                proxy_bypass_environment(endpoint.netloc, {"no": no_proxy})):
            proxies = {"http": environment["HTTP_PROXY"], "https": environment["HTTPS_PROXY"]}

    started = time.monotonic()
    models = None
    try:
        with requests.Session() as session:
            session.trust_env = mode == "inherit"
            # Prepare directly to prevent inherited .netrc accounts from replacing the API key.
            request = requests.Request("GET", url, headers={
                "Authorization": "Bearer " + key, "Accept": "application/json", "Accept-Encoding": "identity",
            }).prepare()
            options = session.merge_environment_settings(request.url, proxies, True, True, None)
            # The adapter sends once. A Session may read a redirect body to prepare response.next.
            with session.get_adapter(request.url).send(request, **options,
                                                       timeout=Timeout(total=timeout, connect=min(timeout, 5),
                                                                       read=min(timeout, 5))) as response:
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
    except (requests.Timeout, TransportTimeout, TimeoutError):
        raise ValueError("API 线路连接或响应超时，请检查网络和代理。") from None
    except (requests.RequestException, TransportError, OSError, ValueError):
        raise ValueError("API 线路连接失败，请检查地址、证书和代理。") from None
    return {"ok": models is not None, "reachable": True, "status": status, "models": models or [],
            "elapsed_ms": round((time.monotonic() - started) * 1000), "message": f"HTTP {status} · {message}"}


def probe_codex_api(settings, profile, *, timeout=10):
    """Test a line with the same metadata request as model discovery."""
    return discover_codex_models(settings, profile, timeout=timeout)


def _api_codex_home(root, api):
    # An older process still has its launch key even when the next launch changes providers.
    provider = f'{api["base_url"]}\0{api["model"]}'.encode("utf-8")
    home = (Path(root) / "codex-api" / hashlib.sha256(provider).hexdigest()[:20]).resolve()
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


def codex_child_environment(environment, mode, root, api):
    child = {key: value for key, value in environment.items() if key.upper() not in _CODEX_ENV_KEYS}
    if mode == "api":
        api = validate_codex_api(api)
        child["CODEX_HOME"] = str(_api_codex_home(root, api))
        child[API_ENV_KEY] = api["api_key"]
    return child


def launch_codex(profile, *, root, environment, api=None, pool=None):
    from ai_assistants import launch_assistant

    if environment not in ENVIRONMENTS:
        raise ValueError("请选择有效的 Codex 环境。")
    if environment == "pool":
        if not isinstance(pool, dict) or not pool.get("api_key"):
            raise ValueError("请先启动本地账号池。")
        if type(pool.get("port")) is not int or not 1 <= pool["port"] <= 65535:
            raise ValueError("本地账号池端口有误。")
        _model_id(pool.get("model", ""))
    return launch_assistant("codex", {**profile, "desktop": True}, root=root,
                            pool=pool if environment == "pool" else None,
                            codex_mode=environment, codex_api=api if environment == "api" else None)
