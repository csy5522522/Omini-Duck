"""Build and validate file-level updates for the Windows desktop distribution."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tempfile
import zipfile
import zlib


class DeltaError(ValueError):
    """A delta is malformed, unsafe or corrupt."""


class BaselineMismatch(DeltaError):
    """The installation differs from the exact build required by the delta."""


APP_EXE = "Omini工具箱.exe"
ROOT_FILES = {APP_EXE, "OminiUpdate.exe", "README.md", "安装版使用说明.txt"}
PROGRAM_DIRS = {"tools", "_internal"}
MAX_FILES = 4096
MAX_MANIFEST = 2 * 1024 * 1024
MAX_PAYLOAD = 1024 * 1024 * 1024
_HASH = re.compile(r"[0-9a-f]{64}")
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")


def _versions(before, after):
    if not all(isinstance(v, str) and _VERSION.fullmatch(v) for v in (before, after)):
        raise DeltaError("增量包版本号格式有误。")
    if tuple(map(int, before.split("."))) >= tuple(map(int, after.split("."))):
        raise DeltaError("增量包目标版本必须高于原版本。")


def _parts(name):
    if not isinstance(name, str) or len(name) > 500:
        raise DeltaError("增量包文件名格式有误。")
    parts = name.split("/")
    if name not in ROOT_FILES and not (len(parts) > 1 and parts[0] in PROGRAM_DIRS):
        raise DeltaError("增量包涉及程序目录以外的文件。")
    for part in parts:
        if (not part or len(part) > 255 or part.endswith((".", " ")) or PureWindowsPath(part).is_reserved()
                or any(ord(c) < 32 or c in '<>:"\\|?*~' for c in part)):
            raise DeltaError("增量包包含 Windows 不安全的路径。")
    return parts


def _lstat(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise DeltaError("更新路径中包含链接或重解析点。")
    return info


def _root(root):
    root = Path(root).absolute()
    for part in (*reversed(root.parents), root):
        info = _lstat(part)
        if not info or not stat.S_ISDIR(info.st_mode):
            raise DeltaError("更新目录不存在或不是普通目录。")
    return root


def _inside(root, parts):
    path = root
    for i, part in enumerate(parts):
        path = path / part
        info = _lstat(path)
        if info and i < len(parts) - 1 and not stat.S_ISDIR(info.st_mode):
            raise BaselineMismatch("更新路径被已有文件占用。")
    return path


def safe_path(root, relative):
    """Resolve a managed relative path without following links or reparse points."""
    return _inside(_root(root), _parts(relative))


def _digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _check_manifest(m, before, after):
    _versions(before, after)
    if (not isinstance(m, dict) or set(m) != {"schema", "from_version", "to_version", "files"}
            or type(m["schema"]) is not int or m["schema"] != 1
            or m["from_version"] != before or m["to_version"] != after):
        raise DeltaError("增量清单与该版本不匹配。")
    files = m["files"]
    if not isinstance(files, list) or not 0 < len(files) <= MAX_FILES:
        raise DeltaError("增量清单文件数量有误。")
    paths = {}
    directories = {}
    app_present = False
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "before", "after"}:
            raise DeltaError("增量清单文件项格式有误。")
        name = item["path"]
        parts = _parts(name)
        a, b = item["before"], item["after"]
        if a is None and b is None or any(v is not None and not (isinstance(v, str) and _HASH.fullmatch(v))
                                          for v in (a, b)):
            raise DeltaError("增量清单文件摘要有误。")
        app_present |= name == APP_EXE and a is not None and b is not None
        key = name.casefold()
        if key in paths or key in directories:
            raise DeltaError("增量包包含重复或冲突的路径。")
        paths[key] = name
        for i in range(1, len(parts)):
            prefix = "/".join(parts[:i])
            key = prefix.casefold()
            if key in paths or directories.setdefault(key, prefix) != prefix:
                raise DeltaError("增量包包含互相冲突的目录。")
    if not app_present:
        raise DeltaError("增量清单缺少工具箱主程序。")


def _distinct(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise DeltaError("增量清单存在重复字段。")
    return obj


def _read_manifest(z, before, after):
    infos = z.infolist()
    if len(infos) > MAX_FILES + 1 or sum(i.file_size for i in infos) > MAX_PAYLOAD + MAX_MANIFEST:
        raise DeltaError("增量包解压后超过大小限制。")
    names = set()
    for i in infos:
        mode = stat.S_IFMT(i.external_attr >> 16)
        if (i.filename in names or i.orig_filename != i.filename or i.is_dir()
                or i.flag_bits & 1 or i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or i.external_attr & (stat.FILE_ATTRIBUTE_DIRECTORY | stat.FILE_ATTRIBUTE_REPARSE_POINT)
                or mode not in (0, stat.S_IFREG)):
            raise DeltaError("增量包包含重复、链接或非普通文件。")
        names.add(i.filename)
    if "manifest.json" not in names or z.getinfo("manifest.json").file_size > MAX_MANIFEST:
        raise DeltaError("增量清单缺失或超过大小限制。")
    m = json.loads(z.read("manifest.json").decode("utf-8"), object_pairs_hook=_distinct)
    _check_manifest(m, before, after)
    expected = {"manifest.json"}
    expected.update("payload/" + row["path"] for row in m["files"]
                    if row["before"] != row["after"] and row["after"] is not None)
    if expected != names:
        raise DeltaError("增量包实际文件与清单不一致。")
    return m


def _load(archive, before, after, verify_payload, stage=None):
    try:
        with zipfile.ZipFile(archive) as z:
            manifest = _read_manifest(z, before, after)
            if verify_payload:
                for row in manifest["files"]:
                    if row["before"] == row["after"] or row["after"] is None:
                        continue
                    with z.open("payload/" + row["path"]) as src:
                        if stage is None:
                            digest = hashlib.file_digest(src, "sha256")
                        else:
                            dest = _inside(stage, _parts(row["path"]))
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            with dest.open("xb") as out:
                                digest = hashlib.sha256()
                                while chunk := src.read(1024 * 1024):
                                    digest.update(chunk)
                                    out.write(chunk)
                        if digest.hexdigest() != row["after"]:
                            raise DeltaError("增量文件 SHA-256 校验失败。")
            return manifest
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError, OSError,
            UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise DeltaError("读取或校验增量包失败。") from exc


def read_delta(archive, from_version, to_version, *, verify_payload=False):
    return _load(archive, from_version, to_version, verify_payload)


def stage_delta(archive, from_version, to_version, empty_stage_dir):
    """Extract into a caller-owned, empty staging directory, never the live installation."""
    stage = _root(empty_stage_dir)
    if any(stage.iterdir()):
        raise DeltaError("增量更新暂存目录应为空。")
    return _load(archive, from_version, to_version, True, stage)


def verify_tree(root, manifest, field):
    """Verify the full managed baseline/target while leaving unrelated files alone."""
    if field not in ("before", "after"):
        raise ValueError("invalid tree field")
    _check_manifest(manifest, manifest["from_version"], manifest["to_version"])
    root = _root(root)
    for row in manifest["files"]:
        p = _inside(root, _parts(row["path"]))
        info = _lstat(p)
        expected = row[field]
        if expected is None and info is None:
            continue
        if expected is None or not info or not stat.S_ISREG(info.st_mode) or _digest(p) != expected:
            raise BaselineMismatch("程序文件与增量版本不匹配：" + row["path"])


def release_inventory(directory):
    """Hash publisher-built program files. Exclude installer bookkeeping and user folders."""
    root = _root(directory)
    result = {}
    def collect(path):
        info = _lstat(path)
        if not info:
            raise DeltaError("发行目录在生成增量清单时发生变化。")
        if stat.S_ISDIR(info.st_mode):
            for child in path.iterdir():
                collect(child)
        elif stat.S_ISREG(info.st_mode):
            name = path.relative_to(root).as_posix()
            _parts(name)
            result[name] = _digest(path)
        else:
            raise DeltaError("发行目录含有非普通文件。")
    for name in (*ROOT_FILES, *PROGRAM_DIRS):
        path = root / name
        if _lstat(path):
            collect(path)
    if APP_EXE not in result:
        raise DeltaError("未找到发行目录的工具箱主程序。")
    return result


def build_from_inventory(old, new_dir, from_version, to_version, output_zip):
    """Build from a measured clean installation of the previous official installer."""
    new = release_inventory(new_dir)
    manifest = {"schema": 1, "from_version": from_version, "to_version": to_version,
                "files": [{"path": name, "before": old.get(name), "after": new.get(name)}
                          for name in sorted(old.keys() | new.keys())]}
    _check_manifest(manifest, from_version, to_version)
    output_zip = Path(output_zip)
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_zip.parent, prefix=".delta-build-") as directory:
        work = Path(directory) / "package.zip"
        with zipfile.ZipFile(work, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            z.writestr("manifest.json", json.dumps(manifest, separators=(",", ":"), ensure_ascii=False).encode())
            for row in manifest["files"]:
                if row["before"] != row["after"] and row["after"] is not None:
                    z.write(safe_path(new_dir, row["path"]), "payload/" + row["path"])
        read_delta(work, from_version, to_version, verify_payload=True)
        checksum = Path(directory) / "checksum"
        checksum.write_bytes(f"{_digest(work)}  {output_zip.name}\n".encode("ascii"))
        os.replace(work, output_zip)
        os.replace(checksum, output_zip.with_suffix(output_zip.suffix + ".sha256"))
    return manifest


def build_delta(old_dir, new_dir, from_version, to_version, output_zip):
    return build_from_inventory(release_inventory(old_dir), new_dir, from_version, to_version, output_zip)
