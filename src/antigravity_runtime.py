"""Verify the self-contained Antigravity bundle before loading executable code."""
from __future__ import annotations

import hashlib
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from project_paths import PROJECT_ROOT

VERSION = "5.0.7"
_SERVER_SHA256 = "d368a1ae3b943fe77adffa3e5bde282bf74a9739ead4da29e033aabb14aaa368"
_LOADER_SHA256 = "c66e4a92fdc7a216118e43b7a5024ea2200e8c43f9310bf20d96a0084f82c5bc"
_WEB_SHA256 = "97eba0148e092ab11dfafdac2888b722c1f622990c1c06a0815f2d912018cd4d"


@dataclass(frozen=True)
class ManagerBundle:
    executable: Path
    loader: Path
    dist: Path


def application_root() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else PROJECT_ROOT


def _check_entry(path: Path, *, directory: bool = False) -> None:
    info = path.lstat()
    check = stat.S_ISDIR if directory else stat.S_ISREG
    if not check(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("组件路径异常。")


def _digest(path: Path) -> bytes:
    _check_entry(path)
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def web_digest(dist: Path) -> str:
    """Bind the asset names and bytes, including chunks not referenced directly by index.html."""
    digest = hashlib.sha256()
    _check_entry(dist, directory=True)
    _check_entry(dist / "index.html")
    for path in sorted(dist.rglob("*"), key=lambda p: p.relative_to(dist).as_posix()):
        if path.is_dir():
            _check_entry(path, directory=True)
            continue
        digest.update(path.relative_to(dist).as_posix().encode("utf-8") + b"\0")
        digest.update(_digest(path))
    return digest.hexdigest()


def verify_bundle(root: Path | None = None) -> ManagerBundle:
    folder = (root or application_root()) / "tools" / "antigravity"
    bundle = ManagerBundle(folder / "antigravity-server.exe", folder / "WebView2Loader.dll", folder / "dist")
    try:
        _check_entry(folder.parent, directory=True)
        _check_entry(folder, directory=True)
        if (_digest(bundle.executable).hex() != _SERVER_SHA256
                or _digest(bundle.loader).hex() != _LOADER_SHA256
                or web_digest(bundle.dist) != _WEB_SHA256):
            raise ValueError("校验失败。")
    except (OSError, ValueError) as exc:
        raise RuntimeError("内置组件缺失或校验失败，请用完整安装包修复 Omini Duck。") from exc
    return bundle


if __name__ == "__main__":
    verify_bundle(Path(sys.argv[1]).resolve())
    print(f"Verified embedded Antigravity Tools {VERSION} (server, loader, Web UI)")
