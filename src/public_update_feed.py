"""Metadata for the public, version-pinned Windows Release downloads."""
import re

FEED_NAME = "Omini-Update.json"
VERSION_PATTERN = r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}"


def inventory(feed):
    """Return a verified index of official asset names. URLs are always built locally."""
    if not isinstance(feed, dict) or set(feed) != {"schema", "version", "assets"}:
        raise ValueError("更新清单格式有误。")
    if type(feed["schema"]) is not int or feed["schema"] != 1:
        raise ValueError("更新清单版本无效。")
    version, rows = feed["version"], feed["assets"]
    if not isinstance(version, str) or not re.fullmatch(VERSION_PATTERN, version):
        raise ValueError("更新清单版本号有误。")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
        raise ValueError("更新清单附件数量有误。")
    full = f"Omini-Toolbox-{version}-Setup.exe"
    patch = re.compile(rf"Omini-Toolbox-({VERSION_PATTERN})-to-{re.escape(version)}-Delta\.zip")
    files = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"name", "size", "sha256"}:
            raise ValueError("更新清单附件信息有误。")
        name, size, digest = row["name"], row["size"], row["sha256"]
        if not isinstance(name, str) or name in files:
            raise ValueError("更新附件名称重复或无效。")
        if name != full:
            match = patch.fullmatch(name)
            if not match or tuple(map(int, match[1].split("."))) >= tuple(map(int, version.split("."))):
                raise ValueError("更新附件名称与版本不匹配。")
        if type(size) is not int or not 0 < size < 2 * 1024 ** 3:
            raise ValueError("更新附件大小无效。")
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("更新附件校验值无效。")
        files[name] = row
    if full not in files:
        raise ValueError("更新清单缺少完整安装包。")
    return files
