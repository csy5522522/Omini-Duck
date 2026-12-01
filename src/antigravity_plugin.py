"""Settings store, plugin lifecycle installer, CLI launcher, and host status inspection for Antigravity."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable
from urllib.parse import urlsplit
import zipfile

import requests

from assistant_data import read_protected, write_protected


DEFAULT_PLUGIN_REPO_URL = "https://github.com/elviscjn-cjn/antigravity-context-viewer"
PLUGIN_MIN_NODE_MAJOR = 22
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


HEATMAP_PALETTES: dict[str, tuple[str, tuple[str, str, str, str, str]]] = {
    "emerald": ("经典翠绿", ("#162230", "#0E4429", "#006D32", "#26A641", "#39D353")),
    "gold": ("黑金流光", ("#18222F", "#4D3714", "#8A5E19", "#C98D2B", "#F5B655")),
    "ocean": ("深海青蓝", ("#14212D", "#123D54", "#1B6B8A", "#2BA1BD", "#53D1DE")),
    "violet": ("极光紫韵", ("#191E2D", "#3B2259", "#65389B", "#915BD6", "#C08CFF")),
}

HEATMAP_PALETTES_LIGHT: dict[str, tuple[str, str, str, str, str]] = {
    "emerald": ("#EAE5DC", "#BCE3C5", "#6BCB86", "#2CA350", "#146C31"),
    "gold": ("#EAE5DC", "#F5DFB0", "#E8BC64", "#C98A2B", "#8F5810"),
    "ocean": ("#EAE5DC", "#BCE5ED", "#6FC2D6", "#2391AD", "#105D75"),
    "violet": ("#EAE5DC", "#DFCCF5", "#B58CE8", "#834EC9", "#542794"),
}

PANEL_LANGUAGES = (
    ("zh-CN", "简体中文"),
    ("zh-TW", "繁體中文"),
    ("en", "English"),
)

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def default_plugin_settings() -> dict[str, Any]:
    return {
        "install_viewer_on_plugin_launch": True,
        "restore_clean_on_plain_launch": True,
        "plugin_repo_url": DEFAULT_PLUGIN_REPO_URL,
        "plugin_local_dir": "",
        "floating_hud": False,
        "auto_monitor": True,
        "auto_open_context_tab": False,
        "low_quota_alert": True,
        "context_warn_percent": 80,
        "poll_interval_sec": 3,
        "panel_language": "zh-CN",
        "heatmap_theme": "gold",
        "custom_heatmap_colors": list(HEATMAP_PALETTES["gold"][1]),
        "model_context_limits": {},
        "subscription": {
            "plan_name": "Pro",
            "monthly_usd": 20.0,
            "currency": "USD",
            "usd_to_cny": 7.2,
        },
        "custom_pricing": {},
    }


def _valid_hex_list(value: Any) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 5
        and all(isinstance(item, str) and _HEX_COLOR_RE.fullmatch(item) is not None for item in value)
    )


def _clean_repo_url(value: Any) -> str:
    if not isinstance(value, str):
        return DEFAULT_PLUGIN_REPO_URL
    text = value.strip().rstrip("/")
    if not text:
        return DEFAULT_PLUGIN_REPO_URL
    parsed = urlsplit(text)
    if parsed.scheme == "https" and parsed.netloc and not any(c.isspace() for c in text):
        return text
    return DEFAULT_PLUGIN_REPO_URL


def normalize_plugin_settings(raw: Any) -> dict[str, Any]:
    base = default_plugin_settings()
    if not isinstance(raw, dict):
        return base
    for key in (
        "install_viewer_on_plugin_launch",
        "restore_clean_on_plain_launch",
        "floating_hud",
        "auto_monitor",
        "auto_open_context_tab",
        "low_quota_alert",
    ):
        if isinstance(raw.get(key), bool):
            base[key] = raw[key]
    if "plugin_repo_url" in raw:
        base["plugin_repo_url"] = _clean_repo_url(raw.get("plugin_repo_url"))
    if isinstance(raw.get("plugin_local_dir"), str):
        base["plugin_local_dir"] = raw["plugin_local_dir"].strip()[:512]
    warn = raw.get("context_warn_percent")
    if isinstance(warn, int) and not isinstance(warn, bool) and 50 <= warn <= 98:
        base["context_warn_percent"] = warn
    interval = raw.get("poll_interval_sec")
    if isinstance(interval, int) and not isinstance(interval, bool) and 1 <= interval <= 30:
        base["poll_interval_sec"] = interval
    lang = raw.get("panel_language")
    if lang in {code for code, _ in PANEL_LANGUAGES}:
        base["panel_language"] = lang
    theme = raw.get("heatmap_theme")
    if theme in (*HEATMAP_PALETTES.keys(), "custom"):
        base["heatmap_theme"] = theme
    if _valid_hex_list(raw.get("custom_heatmap_colors")):
        base["custom_heatmap_colors"] = [c.upper() for c in raw["custom_heatmap_colors"]]

    limits = raw.get("model_context_limits")
    if isinstance(limits, dict):
        cleaned_limits: dict[str, int] = {}
        for model, tokens in limits.items():
            if (
                isinstance(model, str)
                and 0 < len(model.strip()) <= 160
                and isinstance(tokens, int)
                and not isinstance(tokens, bool)
                and 16_384 <= tokens <= 2_097_152
            ):
                cleaned_limits[model.strip()] = tokens
        base["model_context_limits"] = cleaned_limits

    sub = raw.get("subscription")
    if isinstance(sub, dict):
        plan_name = str(sub.get("plan_name") or "Pro").strip()[:40] or "Pro"
        try:
            monthly = max(0.0, min(10_000.0, float(sub.get("monthly_usd", 20.0))))
        except (TypeError, ValueError):
            monthly = 20.0
        currency = str(sub.get("currency") or "USD").upper()
        if currency not in ("USD", "CNY"):
            currency = "USD"
        try:
            rate = max(1.0, min(50.0, float(sub.get("usd_to_cny", 7.2))))
        except (TypeError, ValueError):
            rate = 7.2
        base["subscription"] = {
            "plan_name": plan_name,
            "monthly_usd": round(monthly, 2),
            "currency": currency,
            "usd_to_cny": round(rate, 2),
        }

    pricing = raw.get("custom_pricing")
    if isinstance(pricing, dict):
        cleaned_pricing: dict[str, dict[str, float]] = {}
        for model, rates in pricing.items():
            if not isinstance(model, str) or not model.strip() or not isinstance(rates, dict):
                continue
            try:
                inp = max(0.0, min(1000.0, float(rates.get("input", 0.0))))
                cached = max(0.0, min(1000.0, float(rates.get("cached", inp * 0.1))))
                out = max(0.0, min(1000.0, float(rates.get("output", 0.0))))
            except (TypeError, ValueError):
                continue
            cleaned_pricing[model.strip().lower()] = {
                "input": round(inp, 4),
                "cached": round(cached, 4),
                "output": round(out, 4),
            }
        base["custom_pricing"] = cleaned_pricing

    return base


def active_heatmap_colors(settings: dict[str, Any], *, dark: bool = True) -> tuple[str, str, str, str, str]:
    theme = settings.get("heatmap_theme", "gold")
    if theme == "custom" and _valid_hex_list(settings.get("custom_heatmap_colors")):
        return tuple(settings["custom_heatmap_colors"])  # type: ignore[return-value]
    if not dark:
        return HEATMAP_PALETTES_LIGHT.get(theme, HEATMAP_PALETTES_LIGHT["gold"])
    return HEATMAP_PALETTES.get(theme, HEATMAP_PALETTES["gold"])[1]


class AntigravityPluginStore:
    """Persist Antigravity plugin suite preferences using Windows DPAPI + backup."""

    def __init__(self, root: Path):
        self.path = Path(root) / "antigravity-plugin.json"
        self.error = ""
        self.writable = True
        try:
            saved, self.error = read_protected(
                self.path,
                default_plugin_settings(),
                lambda value: isinstance(value, dict),
            )
            self.data = normalize_plugin_settings(saved)
        except ValueError as error:
            self.data = default_plugin_settings()
            self.error = str(error)
            self.writable = False

    def save(self, value: dict[str, Any]) -> None:
        if not self.writable:
            raise ValueError(self.error)
        normalized = normalize_plugin_settings(value)
        if normalized != self.data or self.error or not self.path.exists():
            write_protected(self.path, normalized, recovered=bool(self.error))
        self.data = copy.deepcopy(normalized)
        self.error = ""


def detect_agy_cli() -> str:
    """Locate the installed Antigravity CLI executable (`agy`)."""
    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA", home))
    appdata = Path(os.environ.get("APPDATA", home))
    candidates = [
        home / ".gemini" / "bin" / "agy.exe",
        local / "agy" / "bin" / "agy.exe",
        appdata / "Antigravity" / "bin" / "agy.cmd",
        local / "Programs" / "Antigravity" / "resources" / "bin" / "agy.exe",
    ]
    for cmd in ("agy.exe", "agy.cmd", "agy"):
        found = shutil.which(cmd)
        if found:
            candidates.insert(0, Path(found))
    for path in candidates:
        try:
            if path.is_file():
                return str(path.resolve())
        except OSError:
            continue
    return ""


def launch_agy_cli(cli_path: str, cwd: str, profile: dict[str, Any]) -> int:
    """Launch Antigravity CLI in a dedicated terminal with the selected proxy profile."""
    from ai_assistants import proxy_environment

    executable = Path(cli_path).expanduser()
    if not executable.is_file():
        raise ValueError("未找到可用的 agy CLI 程序，请先安装 Antigravity CLI。")
    workdir = Path(cwd or Path.home()).expanduser()
    if not workdir.is_dir():
        workdir = Path.home()
    env = proxy_environment(profile)
    if sys.platform == "win32":
        if executable.suffix.lower() in (".cmd", ".bat"):
            command = ["cmd.exe", "/k", str(executable)]
        else:
            command = [str(executable)]
        flags = subprocess.CREATE_NEW_CONSOLE
    else:
        command = [str(executable)]
        flags = 0
    process = subprocess.Popen(command, cwd=str(workdir), env=env, creationflags=flags)
    return process.pid


def resolve_app_asar(program_path: str = "") -> Path | None:
    """Locate Antigravity's resources/app.asar from the configured executable or standard paths."""
    if program_path:
        cleaned = program_path.strip()
        if cleaned and not cleaned.lower().startswith("shell:"):
            exe = Path(cleaned).expanduser()
            if exe.is_file():
                candidate = exe.parent / "resources" / "app.asar"
                return candidate if candidate.is_file() else None
            if exe.is_dir():
                for candidate in (exe / "resources" / "app.asar", exe / "app.asar"):
                    if candidate.is_file():
                        return candidate
                return None
    local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    program_files = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
    for path in (
        local / "Programs" / "Antigravity" / "resources" / "app.asar",
        local / "Programs" / "antigravity" / "resources" / "app.asar",
        program_files / "Antigravity" / "resources" / "app.asar",
    ):
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def inspect_antigravity_host_integrity(program_path: str = "") -> dict[str, Any]:
    """Inspect Antigravity's app.asar header to check whether antigravity-context-viewer is installed."""
    asar = resolve_app_asar(program_path)
    if asar is None:
        return {
            "found": False,
            "clean": True,
            "installed": False,
            "asar_path": "",
            "message": "未检测到本地 Antigravity 安装目录（app.asar）。",
        }

    # Read only the ASAR JSON header (first 2MB cap) to check for injected meter files.
    try:
        with asar.open("rb") as stream:
            prefix = stream.read(16)
            if len(prefix) < 16:
                return {
                    "found": True,
                    "clean": False,
                    "installed": False,
                    "asar_path": str(asar),
                    "message": "app.asar 文件头异常。",
                }
            header_size = int.from_bytes(prefix[12:16], "little")
            header_bytes = stream.read(min(max(0, header_size), 2 * 1024 * 1024))
        has_meter = b"meter-renderer.js" in header_bytes or b"meter-main.js" in header_bytes
        helper_exists = (asar.parent / "bin" / "cli-window-helper.exe").is_file()
        installed = has_meter or helper_exists
        clean = not installed
        if clean:
            msg = "官方纯净原版（未安装插件，无 app.asar 注入）。"
        else:
            msg = "已安装 antigravity-context-viewer 插件（点击「启动应用」可自动还原纯净版）。"
        return {
            "found": True,
            "clean": clean,
            "installed": installed,
            "asar_path": str(asar),
            "has_meter_patch": has_meter,
            "has_helper": helper_exists,
            "message": msg,
        }
    except OSError as error:
        return {
            "found": True,
            "clean": False,
            "installed": False,
            "asar_path": str(asar),
            "message": f"读取 app.asar 失败：{error}",
        }


def detect_node_runtime() -> tuple[str, str]:
    """Return `(node_exe_path, version_string)` or `('', '')` if Node.js is unavailable."""
    candidates: list[Path] = []
    for name in ("node.exe", "node"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    if sys.platform == "win32":
        program_files = Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        candidates.extend([
            program_files / "nodejs" / "node.exe",
            local / "Programs" / "nodejs" / "node.exe",
        ])
    seen: set[str] = set()
    for path in candidates:
        try:
            resolved = str(path.resolve())
        except OSError:
            continue
        if resolved.lower() in seen or not Path(resolved).is_file():
            continue
        seen.add(resolved.lower())
        try:
            proc = subprocess.run(
                [resolved, "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                creationflags=_CREATE_NO_WINDOW,
            )
            if proc.returncode == 0:
                return resolved, proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
    return "", ""


def _parse_node_major(version_text: str) -> int:
    match = re.search(r"v?(\d+)\.", version_text or "")
    return int(match.group(1)) if match else 0


def plugin_cache_dir(root: Path) -> Path:
    return Path(root) / "antigravity-context-viewer"


def find_plugin_cli(root: Path, custom_dir: str = "", *, include_legacy: bool = True) -> Path | None:
    """Locate `cli.js` from custom directory, Omini Duck cache, or legacy AntigravityContextMeter."""
    candidates: list[Path] = []
    if custom_dir:
        custom = Path(custom_dir).expanduser()
        candidates.append(custom if custom.name.lower() == "cli.js" else custom / "cli.js")
    candidates.append(plugin_cache_dir(root) / "cli.js")
    if include_legacy:
        local = Path(os.environ.get("LOCALAPPDATA", Path.home()))
        candidates.append(local / "AntigravityContextMeter" / "live-runtime" / "cli.js")
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


def read_plugin_version(cli_path: Path | None) -> str:
    if cli_path is None:
        return ""
    pkg = cli_path.parent / "package.json"
    if not pkg.is_file():
        return ""
    try:
        data = json.loads(pkg.read_text(encoding="utf-8"))
        return str(data.get("version") or "")
    except (OSError, ValueError):
        return ""


def plugin_zip_url(repo_url: str = DEFAULT_PLUGIN_REPO_URL) -> str:
    """Convert a GitHub repository URL into its main branch ZIP archive URL."""
    clean = _clean_repo_url(repo_url)
    if clean.lower().endswith(".zip"):
        return clean
    parsed = urlsplit(clean)
    parts = [segment for segment in parsed.path.split("/") if segment]
    if parsed.netloc.lower() == "github.com" and len(parts) >= 2:
        owner, repo = parts[0], parts[1].removesuffix(".git")
        return f"https://github.com/{owner}/{repo}/archive/refs/heads/main.zip"
    raise ValueError("插件仓库地址仅支持 GitHub HTTPS 仓库或 .zip 压缩包地址。")


def _http_session_for_profile(profile: dict[str, Any] | None) -> requests.Session:
    session = requests.Session()
    mode = (profile or {}).get("mode", "inherit")
    proxy = str((profile or {}).get("proxy") or "").strip()
    if mode == "direct":
        session.trust_env = False
    elif mode == "custom" and proxy:
        session.trust_env = False
        session.proxies.update({"http": proxy, "https": proxy})
    else:
        session.trust_env = True
    return session


def _extract_plugin_zip(archive_path: Path, destination: Path) -> Path:
    """Safely extract the downloaded plugin ZIP archive with Zip Slip protection."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="omini-ag-plugin-", dir=str(destination.parent)) as temp_dir:
        extract_root = Path(temp_dir).resolve()
        with zipfile.ZipFile(archive_path, "r") as zf:
            names = [info.filename for info in zf.infolist() if not info.is_dir()]
            if not names:
                raise ValueError("下载的插件压缩包为空。")
            first_segments = {n.split("/", 1)[0] for n in names if "/" in n}
            strip_prefix = (next(iter(first_segments)) + "/") if len(first_segments) == 1 else ""
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel_name = info.filename
                if strip_prefix and rel_name.startswith(strip_prefix):
                    rel_name = rel_name[len(strip_prefix):]
                if not rel_name or rel_name.endswith("/"):
                    continue
                target = (extract_root / rel_name).resolve()
                if not target.is_relative_to(extract_root):
                    raise ValueError("插件压缩包包含非法路径，已中止解压。")
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)

        if not (extract_root / "cli.js").is_file():
            raise ValueError("下载的插件包中未找到 cli.js，请检查仓库地址。")

        staged = destination.parent / (destination.name + ".staging")
        backup = destination.parent / (destination.name + ".prev")
        if staged.exists():
            shutil.rmtree(staged, ignore_errors=True)
        shutil.copytree(extract_root, staged)
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
        try:
            if destination.exists():
                destination.rename(backup)
            staged.rename(destination)
            if backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
        except OSError:
            if not destination.exists() and backup.exists():
                backup.rename(destination)
            if staged.exists():
                shutil.rmtree(staged, ignore_errors=True)
            raise
    return destination / "cli.js"


def download_plugin_bundle(
    root: Path,
    *,
    repo_url: str = DEFAULT_PLUGIN_REPO_URL,
    profile: dict[str, Any] | None = None,
    progress: Callable[[str], None] | None = None,
) -> Path:
    """Download and cache antigravity-context-viewer into Omini Duck's data directory."""
    url = plugin_zip_url(repo_url)
    target_dir = plugin_cache_dir(root)
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    if progress:
        progress(f"正在下载 Antigravity 插件源码包：{url}")
    with _http_session_for_profile(profile) as session:
        try:
            resp = session.get(
                url,
                headers={"User-Agent": "OminiDuck/2.0"},
                timeout=(15, 90),
                stream=True,
                allow_redirects=True,
            )
            resp.raise_for_status()
        except requests.RequestException as error:
            raise RuntimeError(f"下载 Antigravity 插件失败，请检查代理或网络：{error}") from error

        with tempfile.NamedTemporaryFile(prefix="omini-ag-plugin-", suffix=".zip", dir=str(target_dir.parent), delete=False) as tmp:
            zip_path = Path(tmp.name)
            try:
                total = 0
                for chunk in resp.iter_content(chunk_size=65536):
                    if chunk:
                        total += len(chunk)
                        if total > 80 * 1024 * 1024:
                            raise RuntimeError("插件压缩包体积超过 80MB 限制，已中止下载。")
                        tmp.write(chunk)
            except Exception:
                tmp.close()
                zip_path.unlink(missing_ok=True)
                raise
    try:
        if progress:
            progress("插件包下载完成，正在解压到本地缓存…")
        return _extract_plugin_zip(zip_path, target_dir)
    finally:
        zip_path.unlink(missing_ok=True)


def _run_plugin_cli(
    node_path: str,
    cli_path: Path,
    args: list[str],
    *,
    timeout: int = 120,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [node_path, str(cli_path), *args]
    run_env = dict(os.environ if env is None else env)
    run_env.setdefault("NO_COLOR", "1")
    return subprocess.run(
        command,
        cwd=str(cli_path.parent),
        env=run_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_CREATE_NO_WINDOW,
    )


def _format_cli_failure(action_label: str, proc: subprocess.CompletedProcess[str]) -> str:
    combined = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
    lower = combined.lower()
    if any(token in lower for token in ("ebusy", "eperm", "resource busy", "being used by another process")):
        return f"{action_label}失败：Antigravity 正在占用 app.asar，请先完全退出 Antigravity（含系统托盘）后重试。"
    tail = "\n".join(line.strip() for line in combined.splitlines() if line.strip())[-400:]
    return f"{action_label}失败（退出码 {proc.returncode}）：{tail or '未返回详细错误信息。'}"


def install_antigravity_plugin(
    root: Path,
    program_path: str,
    *,
    settings: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    force_download: bool = False,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Download (if needed) and install antigravity-context-viewer into the configured Antigravity app."""
    cfg = normalize_plugin_settings(settings)
    node_path, node_ver = detect_node_runtime()
    if not node_path:
        raise RuntimeError("未检测到 Node.js，请先安装 Node.js 22.4+ 后再使用「带插件启动」。")
    if 0 < _parse_node_major(node_ver) < PLUGIN_MIN_NODE_MAJOR:
        raise RuntimeError(f"当前 Node.js 版本为 {node_ver}，antigravity-context-viewer 需要 Node.js >= {PLUGIN_MIN_NODE_MAJOR}.4。")

    custom_dir = cfg.get("plugin_local_dir", "")
    cli_path = None if force_download else find_plugin_cli(root, custom_dir, include_legacy=False)
    if cli_path is None:
        if custom_dir and not force_download:
            raise RuntimeError(f"指定的本地插件目录中未找到 cli.js：{custom_dir}")
        cli_path = download_plugin_bundle(
            root,
            repo_url=cfg.get("plugin_repo_url", DEFAULT_PLUGIN_REPO_URL),
            profile=profile,
            progress=progress,
        )

    asar = resolve_app_asar(program_path)
    if asar is None:
        raise RuntimeError("未检测到 Antigravity 的 resources/app.asar，请先在「程序启动」页正确选择 Antigravity.exe。")

    if progress:
        ver = read_plugin_version(cli_path)
        ver_text = f" v{ver}" if ver else ""
        progress(f"正在安装 antigravity-context-viewer{ver_text} 到 Antigravity…")

    proc = _run_plugin_cli(node_path, cli_path, ["install", "--path", str(asar)], timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(_format_cli_failure("安装 Antigravity 插件", proc))

    integrity = inspect_antigravity_host_integrity(program_path)
    return {
        "ok": True,
        "version": read_plugin_version(cli_path),
        "cli_path": str(cli_path),
        "asar_path": str(asar),
        "integrity": integrity,
        "output": (proc.stdout or "").strip(),
    }


def restore_antigravity_plugin(
    root: Path,
    program_path: str,
    *,
    settings: dict[str, Any] | None = None,
    restore_all: bool = True,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Restore Antigravity back to clean stock app.asar using antigravity-context-viewer restore."""
    integrity_before = inspect_antigravity_host_integrity(program_path)
    if not integrity_before.get("found"):
        return {"ok": True, "already_clean": True, "integrity": integrity_before, "output": ""}
    if integrity_before.get("clean"):
        return {"ok": True, "already_clean": True, "integrity": integrity_before, "output": ""}

    cfg = normalize_plugin_settings(settings)
    node_path, _ = detect_node_runtime()
    if not node_path:
        raise RuntimeError("未检测到 Node.js，无法执行插件卸载还原，请先安装 Node.js。")

    cli_path = find_plugin_cli(root, cfg.get("plugin_local_dir", ""), include_legacy=True)
    if cli_path is None:
        raise RuntimeError("未找到本地插件管理脚本 cli.js，请先在「插件与设置」中点击「安装 / 更新插件」缓存后再执行还原。")

    asar = resolve_app_asar(program_path)
    if progress:
        progress("检测到已安装插件，正在还原为官方纯净版 Antigravity…")
    args = ["restore"]
    if asar is not None:
        args.extend(["--path", str(asar)])
    if restore_all:
        args.append("--all")
    proc = _run_plugin_cli(node_path, cli_path, args, timeout=90)
    if proc.returncode != 0:
        raise RuntimeError(_format_cli_failure("卸载还原 Antigravity 插件", proc))

    integrity_after = inspect_antigravity_host_integrity(program_path)
    return {
        "ok": True,
        "already_clean": False,
        "cli_path": str(cli_path),
        "integrity": integrity_after,
        "output": (proc.stdout or "").strip(),
    }


def summarize_plugin_environment(root: Path, program_path: str, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a concise status snapshot of Node.js, cached plugin bundle, and Antigravity app.asar."""
    cfg = normalize_plugin_settings(settings)
    node_path, node_ver = detect_node_runtime()
    cli_path = find_plugin_cli(root, cfg.get("plugin_local_dir", ""), include_legacy=False)
    plugin_ver = read_plugin_version(cli_path)
    integrity = inspect_antigravity_host_integrity(program_path)
    return {
        "node_path": node_path,
        "node_version": node_ver,
        "node_ok": bool(node_path) and _parse_node_major(node_ver) >= PLUGIN_MIN_NODE_MAJOR,
        "cli_path": str(cli_path) if cli_path else "",
        "plugin_version": plugin_ver,
        "cached": cli_path is not None,
        "integrity": integrity,
    }
