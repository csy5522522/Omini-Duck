"""Short-lived pairing credentials. Requests contain no file contents or desktop traffic."""
from __future__ import annotations

import json
from pathlib import Path
import re

import requests

from device_services import profile_path, read_profile


_SHORT = re.compile(r"[0-9]{6}")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_DEVICE = {
    "folder": re.compile(r"(?:[A-Z2-7]{7}-){7}[A-Z2-7]{7}"),
    "remote": re.compile(r"(?:[0-9]{6,16}|[A-Za-z][A-Za-z0-9_-]{5,15})"),
}
_INVALID = "配对服务响应异常，请稍后重试。"


def _device(kind, value):
    if kind not in _DEVICE or not isinstance(value, str) or not _DEVICE[kind].fullmatch(value):
        raise ValueError(_INVALID)
    return value


class DeviceInvites:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)

    def _post(self, suffix, payload):
        path = profile_path(self.data_dir)
        try:
            profile = read_profile(path)
        except FileNotFoundError:
            raise ValueError("此版本尚未接入配对服务，请联系提供安装包的人员。") from None
        except OSError:
            raise ValueError("配对服务暂不可用，请稍后重试。") from None
        url = profile["pairing_url"].rstrip("/") + "/v1/invites" + suffix
        ca = str(path.with_name("pairing-ca.pem")) if profile.get("pairing_ca") else True
        try:
            with requests.Session() as session:
                session.trust_env = False
                with session.post(url, json=payload, timeout=(4, 5), verify=ca, allow_redirects=False,
                                  stream=True) as res:
                    if res.status_code == 404 and suffix == "/redeem":
                        raise ValueError("ID 或验证码不正确，或已失效。请向对方获取新码。")
                    if res.status_code == 429:
                        raise ValueError("操作过于频繁，请稍后再试。")
                    if res.status_code != (200 if suffix else 201):
                        raise ValueError("配对服务暂不可用，请稍后重试。")
                    body = bytearray()
                    for chunk in res.iter_content(1024):
                        body.extend(chunk)
                        if len(body) > 4096:
                            raise ValueError(_INVALID)
        except (requests.RequestException, OSError):
            raise ValueError("连接配对服务失败，请检查网络后重试。") from None
        try:
            value = json.loads(body)
            if not isinstance(value, dict):
                raise ValueError
        except (UnicodeError, ValueError, RecursionError):
            raise ValueError(_INVALID) from None
        return value

    def issue(self, kind: str, device_id: str) -> dict:
        value = self._post("", {"kind": kind, "device_id": _device(kind, device_id)})
        for key, pattern in (("id", _SHORT), ("code", _SHORT), ("revoke_token", _TOKEN)):
            if not isinstance(value.get(key), str) or not pattern.fullmatch(value[key]):
                raise ValueError(_INVALID)
        if type(value.get("expires_in")) is not int or not 0 < value["expires_in"] <= 300:
            raise ValueError(_INVALID)
        return {key: value[key] for key in ("id", "code", "expires_in", "revoke_token")}

    def redeem(self, kind: str, short_id: str, code: str, *, requester_device_id=None) -> str:
        if not all(isinstance(v, str) and _SHORT.fullmatch(v) for v in (short_id, code)):
            raise ValueError("请输入 6 位数字 ID 和 6 位验证码。")
        payload = {"kind": kind, "id": short_id, "code": code}
        if kind == "folder":
            payload["requester_device_id"] = _device(kind, requester_device_id)
        elif kind != "remote":
            raise ValueError(_INVALID)
        return _device(kind, self._post("/redeem", payload).get("device_id"))

    def revoke(self, kind: str, invite: dict) -> None:
        reply = self._post("/revoke", {"kind": kind, "id": invite["id"], "revoke_token": invite["revoke_token"]})
        if reply.get("ok") is not True:
            raise ValueError(_INVALID)

    def claim(self, invite: dict) -> str | None:
        reply = self._post("/claim", {"kind": "folder", "id": invite["id"], "revoke_token": invite["revoke_token"]})
        if "device_id" not in reply:
            raise ValueError(_INVALID)
        return None if reply["device_id"] is None else _device("folder", reply["device_id"])
