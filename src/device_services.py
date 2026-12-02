"""Deployment settings shared by the two device pages."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit

from project_paths import RESOURCE_ROOT


def read_profile(path: Path) -> dict:
    with path.open("rb") as stream:
        raw = stream.read(16_385)
    try:
        if len(raw) > 16_384:
            raise ValueError
        profile = json.loads(raw.decode("utf-8-sig"))
        if not isinstance(profile, dict):
            raise ValueError
        origin = urlsplit(profile["pairing_url"])
        if (origin.scheme != "https" or not origin.hostname or origin.username is not None
                or origin.password is not None or origin.query or origin.fragment or origin.port == 0
                or any(c.isspace() or c == "\\" for c in profile["pairing_url"])):
            raise ValueError
        if profile.get("pairing_ca") not in (None, "pairing-ca.pem"):
            raise ValueError
    except (TypeError, AttributeError, UnicodeError, ValueError, KeyError):
        raise ValueError("配对服务配置有误，请联系提供安装包的人员。") from None
    return profile


def profile_path(data_dir: Path) -> Path:
    override = data_dir / "device-services.json"
    return override if override.is_file() else RESOURCE_ROOT / "device-services.json"
