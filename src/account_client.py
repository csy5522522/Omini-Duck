"""Read the local identity needed to reopen a legacy desktop workspace."""
from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from desktop_credentials import protect_password, unprotect_password

DEFAULT_SERVICE = "https://omini.xin"


def service_url(value):
    if not isinstance(value, str):
        raise ValueError("请输入完整的工具箱网页服务地址。")
    value = value.strip().rstrip("/")
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.path or parsed.query or parsed.fragment):
        raise ValueError("服务地址格式：http://127.0.0.1:18765 或你的 HTTPS 服务地址。")
    try:
        parsed.port
    except ValueError:
        raise ValueError("服务端口应为 1 至 65535。") from None
    if parsed.port == 0:
        raise ValueError("服务端口应为 1 至 65535。")
    return value


def account_key(url: str, user_id: str) -> str:
    return hashlib.sha256((url + "\n" + user_id).encode()).hexdigest()[:32]


class DesktopSession:
    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self, url):
        try:
            data = json.loads(unprotect_password(self.path.read_text(encoding="utf-8")))
            if data.get("url") == service_url(url) and isinstance(data.get("token"), str):
                return data["token"]
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError):
            pass
        return ""

    def user(self, url):
        try:
            data = json.loads(unprotect_password(self.path.read_text(encoding="utf-8")))
            user = data.get("user")
            if data.get("url") == service_url(url) and isinstance(user, dict) and isinstance(user.get("id"), str) and isinstance(user.get("email"), str):
                return user
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError):
            pass
        return None

    def save(self, url, token, user=None):
        if not token and user is None:
            self.path.unlink(missing_ok=True)
            return
        protected = protect_password(json.dumps({"url": service_url(url), "token": token, "user": user}))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + "." + secrets.token_hex(6) + ".tmp")
        try:
            temporary.write_text(protected, encoding="utf-8")
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
