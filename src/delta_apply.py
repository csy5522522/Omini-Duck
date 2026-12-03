"""Apply a verified update from an independent Windows process, with crash recovery."""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time

from delta_package import DeltaError, read_delta, safe_path, stage_delta, verify_tree

APP_NAME = "Omini工具箱.exe"
HELPER_NAME = "OminiUpdate.exe"
STATE_DIR = ".omini-update"
_OWNER = "Omini Duck update state v1"
_BOOT = "OMINI_UPDATE_BOOT"
_KEYS = tuple(
    rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{appid}_is1"
    for appid in ("{87C65C31-3F6B-4D75-A698-ED691D22FA37}", "{7E2C2E2F-5237-43BE-B64A-AC0A193146B8}")
)
_RUN_ONCE = r"Software\Microsoft\Windows\CurrentVersion\RunOnce"
_VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)", re.ASCII)


class UpdateBusy(DeltaError):
    pass


def _plain(path):
    """Reject junctions and symbolic links, including dangling links in parent components."""
    path = Path(path).absolute()
    for node in (*reversed(path.parents), path):
        try:
            attrs = node.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(attrs.st_mode) or getattr(attrs, "st_file_attributes", 0) & 0x400:
            raise DeltaError("更新路径经过链接或重解析点。")
    return path


def _registration(root):
    if sys.platform != "win32":
        return None
    import winreg
    for name in _KEYS:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, name) as key:
                location, _ = winreg.QueryValueEx(key, "InstallLocation")
                if Path(location).is_absolute() and Path(location) == root:
                    return name
        except FileNotFoundError:
            continue
    return None


def installed_update_root():
    if not getattr(sys, "frozen", False):
        return None
    try:
        exe = _plain(Path(sys.executable))
        runner = _plain(exe.parent / HELPER_NAME)
    except (OSError, DeltaError):
        return None  # A portable or junction-based installation can still use Setup.
    if exe.name != APP_NAME or not _registration(exe.parent):
        return None
    if not runner.is_file():
        return None
    if os.path.lexists(exe.parent / STATE_DIR) and _home(exe.parent) is None:
        return None
    return exe.parent


def _write_json(path, value):
    path = _plain(path)
    tmp = path.with_name("." + path.name + "." + secrets.token_hex(8))
    try:
        with tmp.open("x", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        _atomic_move(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _json(path):
    with _plain(path).open(encoding="utf-8") as f:
        return json.load(f)


def _home(root, create=False):
    try:
        home = _plain(root / STATE_DIR)
    except DeltaError:
        if create:
            raise
        return None
    if not home.exists():
        if not create:
            return None
        home.mkdir(exist_ok=True)
    if not home.is_dir():
        if create:
            raise DeltaError("更新工作目录已被占用。")
        return None
    try:
        marker = _plain(home / ".owner")
    except DeltaError:
        if create:
            raise
        return None
    if create and not marker.exists() and not any(home.iterdir()):
        try:
            with marker.open("x", encoding="ascii") as f:
                f.write(_OWNER)
                f.flush()
                os.fsync(f.fileno())
        except FileExistsError:
            pass
    if not marker.is_file() or marker.stat().st_size != len(_OWNER) or marker.read_bytes() != _OWNER.encode():
        if create:
            raise DeltaError("更新工作目录已被占用，请使用完整安装包。")
        return None
    return home


def _atomic_move(source, dest):
    if sys.platform != "win32":
        os.replace(source, dest)
        return
    from ctypes import wintypes as wt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.MoveFileExW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.DWORD]
    # Same-volume replace with write-through also orders journal publication and backups.
    if not kernel.MoveFileExW(str(source), str(dest), 0x1 | 0x8):
        raise ctypes.WinError(ctypes.get_last_error())


@contextmanager
def _exclusive(home):
    import msvcrt
    with _plain(home / "lock").open("a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise UpdateBusy("另一个更新正在进行。") from exc
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


def _hash(path):
    try:
        with _plain(path).open("rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest()
    except FileNotFoundError:
        return None


def _copy(source, dest):
    """Create a complete, durable file before replacing any existing destination."""
    dest = _plain(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(".omini-copy-" + secrets.token_hex(12))
    try:
        with _plain(source).open("rb") as src, tmp.open("xb") as out:
            shutil.copyfileobj(src, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        _atomic_move(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)


def _remove_owned_tree(home, path):
    home = _plain(home)
    path = _plain(path)
    if home.name != STATE_DIR or home not in path.parents or not re.fullmatch(
            r"work-[0-9a-f]{32}", path.relative_to(home).parts[0]):
        raise DeltaError("更新清理目录不属于本次事务。")
    if path.exists():
        for child in path.rglob("*"):
            _plain(child)
        shutil.rmtree(path)


def _read_state(home):
    path = _plain(home / "transaction.json")
    if not path.exists():
        return None
    state = _json(path)
    if (not isinstance(state, dict) or not re.fullmatch("[a-f0-9]{32}", str(state.get("id")))
            or not re.fullmatch("[a-f0-9]{64}", str(state.get("sha256")))
            or any(not _VERSION.fullmatch(str(state.get(k))) for k in ("old", "new"))
            or state.get("phase") not in ("preparing", "prepared", "applying", "starting", "committed", "reverted")):
        raise DeltaError("更新记录无效，已保留现场。")
    return state


def _phase(home, state, name):
    state["phase"] = name
    _write_json(home / "transaction.json", state)


def _work(home, state):
    return _plain(home / ("work-" + state["id"]))


def _clean_env():
    env = os.environ.copy()
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    env.pop(_BOOT, None)
    env.pop("OMINI_UPDATE_NOTICE", None)
    return env


def _spawn(exe, args=(), **environment):
    env = _clean_env()
    env.update(environment)
    # A one-file PyInstaller helper must not load DLLs from the parent bundle.
    return subprocess.Popen([str(exe), *args], env=env, cwd=exe.parent, close_fds=True)


def _registered_version(root, version=None):
    import winreg
    name = _registration(root)
    if not name:
        raise DeltaError("当前用户的安装位置与更新目标不一致。")
    access = winreg.KEY_QUERY_VALUE if version is None else winreg.KEY_SET_VALUE
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, name, 0, access) as key:
        if version is None:
            return winreg.QueryValueEx(key, "DisplayVersion")[0]
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, version)


def _recovery_at_logon(root, home, enable):
    import winreg
    name = "!OminiUpdate-" + hashlib.sha256(str(root).casefold().encode()).hexdigest()[:16]
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_ONCE) as key:
        if enable:
            cmd = subprocess.list2cmdline([str(home / HELPER_NAME), "--recover"])
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass


def prefer_full_update(root, from_version, to_version):
    try:
        home = _home(root)
        return bool(home and _json(home / "failed.json") == [from_version, to_version])
    except FileNotFoundError:
        return False


def _prepare(root, home, archive, digest, old, new, owner=None):
    if _read_state(home):
        raise UpdateBusy("上次更新正在恢复，请重新打开工具箱。")
    if not _VERSION.fullmatch(old) or not _VERSION.fullmatch(new) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise DeltaError("更新版本或摘要无效。")
    state = {"id": secrets.token_hex(16), "sha256": digest, "old": old, "new": new}
    if owner:
        state["owner"] = owner
    work = _work(home, state)
    work.mkdir()
    try:
        _phase(home, state, "preparing")
        package = work / "update.zip"
        _copy(archive, package)
        if _hash(package) != digest:
            raise DeltaError("增量包校验失败。")
        read_delta(package, old, new)
        copy = _plain(home / HELPER_NAME)
        local = _plain(root / HELPER_NAME)
        if _hash(local) != _hash(copy):
            _copy(local, copy)
        _phase(home, state, "prepared")
        return state
    except Exception:
        _remove_owned_tree(home, work)
        _plain(home / "transaction.json").unlink(missing_ok=True)
        raise


def launch_delta(archive, sha256, from_version, to_version):
    root = installed_update_root()
    if not root or _registered_version(root) != from_version:
        raise DeltaError("当前安装尚不适用这个增量包。")
    home = _home(root, create=True)
    with _exclusive(home):
        if _other_instance(root, exclude=os.getpid()):
            raise UpdateBusy("另一个工具箱窗口仍在运行，请退出其他窗口后再更新。")
        with _observed_process(os.getpid(), root / APP_NAME) as process:
            if not process:
                raise DeltaError("更新进程与已注册的工具箱不匹配。")
            owner = [os.getpid(), process[2]]
        state = _prepare(root, home, Path(archive), sha256, from_version, to_version, owner)
        try:
            _recovery_at_logon(root, home, True)
            return _spawn(home / HELPER_NAME, ["--apply", str(os.getpid())])
        except Exception:
            _discard(root, home, state)
            raise


def _discard(root, home, state):
    _recovery_at_logon(root, home, False)
    # Remove the authoritative pointer last. Terminal states need no payload to recover.
    _remove_owned_tree(home, _work(home, state))
    _plain(home / "transaction.json").unlink(missing_ok=True)


def _package_manifest(work, state):
    package = _plain(work / "update.zip")
    if _hash(package) != state["sha256"]:
        raise DeltaError("恢复所需的增量包已变化，已保留原文件。")
    return read_delta(package, state["old"], state["new"])


def _changes(manifest):
    return [entry for entry in manifest["files"] if entry["before"] != entry["after"]]


def _replace(source, dest):
    # Windows file handles held briefly by a shutting-down service or scanner may delay replacement.
    for attempt in range(11):
        try:
            if source is None:
                dest.unlink()
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                _atomic_move(source, dest)
            return
        except PermissionError:
            if attempt == 10:
                raise
            time.sleep(0.15)


def _apply_files(root, home, state):
    work = _work(home, state)
    stage = work / "stage"
    # A power loss in "prepared" can leave incomplete staging, never changed live files.
    _remove_owned_tree(home, stage)
    _remove_owned_tree(home, work / "before")
    stage.mkdir()
    package = _plain(work / "update.zip")
    if _hash(package) != state["sha256"]:
        raise DeltaError("增量包的校验值已改变。")
    manifest = stage_delta(package, state["old"], state["new"], stage)
    verify_tree(root, manifest, "before")
    changes = _changes(manifest)
    backup = work / "before"
    backup.mkdir()
    for e in changes:
        if e["before"]:
            saved = safe_path(backup, e["path"])
            _copy(safe_path(root, e["path"]), saved)
            if _hash(saved) != e["before"]:
                raise DeltaError("文件在备份期间发生变化。")
    _phase(home, state, "applying")
    for e in changes:
        dest = safe_path(root, e["path"])
        if _hash(dest) != e["before"]:
            raise DeltaError("程序文件在更新过程中发生变化。")
        source = safe_path(stage, e["path"]) if e["after"] else None
        _replace(source, dest)
    verify_tree(root, manifest, "after")
    return manifest


def _rollback(root, home, state, manifest):
    backup = _work(home, state) / "before"
    for e in reversed(_changes(manifest)):
        dest = safe_path(root, e["path"])
        present = _hash(dest)
        if present == e["before"]:
            continue
        if present != e["after"]:
            raise DeltaError("有文件在更新后被其他程序修改，已保留文件和备份。")
        saved = safe_path(backup, e["path"]) if e["before"] else None
        if saved and _hash(saved) != e["before"]:
            raise DeltaError("旧文件备份校验失败，已保留恢复记录。")
        _replace(saved, dest)
    verify_tree(root, manifest, "before")


def _update_extra(home, manifest):
    path = _plain(home / "extra.json")
    extra = _json(path) if path.exists() else {}
    for e in _changes(manifest):
        name = e["path"]
        if e["after"] is None:
            extra.pop(name, None)
        elif e["before"] is None or name in extra:
            extra[name] = e["after"]
    _write_json(path, extra)


def _healthy(home, state):
    try:
        return _json(_work(home, state) / "ready.json") == [state["id"], state["new"]]
    except FileNotFoundError:
        return False


def acknowledge_startup(version):
    token = os.environ.pop(_BOOT, "")
    if not token:
        return False
    root = installed_update_root()
    home = _home(root) if root else None
    state = _read_state(home) if home else None
    if not state or state["phase"] != "starting" or token != state["id"] or version != state["new"]:
        return False
    _write_json(_work(home, state) / "ready.json", [token, version])
    return True


def _commit(root, home, state, manifest):
    _update_extra(home, manifest)
    _registered_version(root, state["new"])
    _phase(home, state, "committed")
    _discard(root, home, state)


def _restore(root, home, state, run=True):
    if state["phase"] in ("applying", "starting"):
        _rollback(root, home, state, _package_manifest(_work(home, state), state))
    _write_json(home / "failed.json", [state["old"], state["new"]])
    _registered_version(root, state["old"])
    _phase(home, state, "reverted")
    _discard(root, home, state)
    if run:
        _spawn(root / APP_NAME, OMINI_UPDATE_NOTICE="增量更新未完成，已恢复原版本。再次检查更新可使用完整安装包。")


def _start_and_confirm(root, home, state, timeout=75):
    _phase(home, state, "starting")
    child = _spawn(root / APP_NAME, **{_BOOT: state["id"]})
    try:
        with _observed_process(child.pid, root / APP_NAME) as observed:
            if observed:
                state["child"] = [child.pid, observed[2]]
                _phase(home, state, "starting")
    except Exception:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=10)
        raise
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if child.poll() is not None:
            return False
        if _healthy(home, state):
            return True
        time.sleep(0.2)
    child.terminate()
    child.wait(timeout=10)
    return False


def _run(root, home):
    state = _read_state(home)
    if not state:
        return
    if state["phase"] in ("committed", "reverted"):
        _discard(root, home, state)
        if not _other_instance(root):
            _spawn(root / APP_NAME)
        return
    if state["phase"] == "starting":
        # If the helper crashed while the new UI was starting, give that exact process
        # a chance to acknowledge. Reused PIDs and unrelated apps are never terminated.
        live = False
        child = state.get("child")
        if isinstance(child, list) and len(child) == 2 and all(type(v) is int and v > 0 for v in child):
            with _observed_process(child[0], root / APP_NAME, can_stop=True) as observed:
                if observed and observed[2] == child[1]:
                    kernel, handle, _ = observed
                    deadline = time.monotonic() + 75
                    while not _healthy(home, state) and time.monotonic() < deadline:
                        if kernel.WaitForSingleObject(handle, 200) == 0:
                            break
                    live = kernel.WaitForSingleObject(handle, 0) == 258
                    if live and not _healthy(home, state):
                        if not kernel.TerminateProcess(handle, 1) or kernel.WaitForSingleObject(handle, 10000) != 0:
                            raise DeltaError("新版仍在运行，已保留恢复记录。")
        if not live and _other_instance(root):
            # The OS might have started the process just before its PID was journaled.
            # Never stop an untracked process. A ready signal still confirms the boot.
            deadline = time.monotonic() + 75
            while time.monotonic() < deadline and not _healthy(home, state) and _other_instance(root):
                time.sleep(0.25)
            live = _other_instance(root)
            if live and not _healthy(home, state):
                raise DeltaError("工具箱仍在启动，请关闭窗口后重试，原文件备份已保留。")
        if _healthy(home, state):
            _commit(root, home, state, _package_manifest(_work(home, state), state))
            if not live:
                _spawn(root / APP_NAME)
            return
    if state["phase"] != "prepared":
        if _other_instance(root):
            raise DeltaError("请先退出仍在运行的工具箱，再打开快捷方式恢复更新。")
        _restore(root, home, state)
        return
    if _registered_version(root) != state["old"]:
        # A complete installer already superseded this queued patch.
        _discard(root, home, state)
        _spawn(root / APP_NAME)
        return
    owner = state.get("owner")
    if isinstance(owner, list) and len(owner) == 2 and all(type(v) is int and v > 0 for v in owner):
        _wait_for_exit(owner[0], root / APP_NAME, creation=owner[1])
    if _other_instance(root):
        raise DeltaError("仍有工具箱窗口未退出。退出后重新打开工具箱，将继续本次更新。")
    try:
        manifest = _apply_files(root, home, state)
        ok = _start_and_confirm(root, home, state)
    except (OSError, DeltaError, subprocess.SubprocessError):
        _restore(root, home, state)
        return
    if ok:
        _commit(root, home, state, manifest)
    else:
        _restore(root, home, state)


def recover_interrupted_update():
    if not getattr(sys, "frozen", False):
        return False
    exe = Path(sys.executable)
    if exe.name != APP_NAME:
        return False
    # The common path adds zero registry calls and no new files at launch.
    if not (exe.parent / STATE_DIR / "transaction.json").exists():
        return False
    try:
        root = _plain(exe).parent
    except DeltaError:
        return False  # Deltas are never applied through reparse points.
    home = _home(root) if _registration(root) else None
    state = _read_state(home) if home else None
    if not state or (state["phase"] == "starting" and os.environ.get(_BOOT) == state["id"]):
        return False
    _spawn(_plain(home / HELPER_NAME), ["--recover", str(os.getpid())])
    return True


def _live_process_identity(kernel, handle, expected):
    from ctypes import wintypes as wt
    status = kernel.WaitForSingleObject(handle, 0)
    if status == 0:  # An exited process can still have outstanding handles.
        return None
    if status == 0xFFFFFFFF:  # WAIT_FAILED
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        name = ctypes.create_unicode_buffer(32768)
        length = wt.DWORD(len(name))
        if not kernel.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(length)):
            raise ctypes.WinError(ctypes.get_last_error())
        if Path(name.value) != expected:
            return None
        timestamps = [wt.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in timestamps)):
            raise ctypes.WinError(ctypes.get_last_error())
        creation = (timestamps[0].dwHighDateTime << 32) | timestamps[0].dwLowDateTime
        return kernel, handle, creation
    except OSError:
        # The process may have exited after our first wait and before the query.
        if kernel.WaitForSingleObject(handle, 0) == 0:
            return None
        raise


@contextmanager
def _observed_process(pid, expected, can_stop=False):
    from ctypes import wintypes as wt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    kernel.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel.WaitForSingleObject.restype = wt.DWORD
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.GetProcessTimes.argtypes = [wt.HANDLE] + [ctypes.POINTER(wt.FILETIME)] * 4
    kernel.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
    handle = kernel.OpenProcess(0x100000 | 0x1000 | int(can_stop), False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:  # Process already exited.
            yield None
            return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield _live_process_identity(kernel, handle, expected)
    finally:
        kernel.CloseHandle(handle)


def _wait_for_exit(pid, expected, creation=None):
    if pid:
        with _observed_process(pid, expected) as observed:
            if (observed and (creation is None or creation == observed[2])
                    and observed[0].WaitForSingleObject(observed[1], 45000) != 0):
                raise DeltaError("原程序尚未退出，已保留本次更新。")


def _other_instance(root, exclude=None):
    """Match the executable path as well as the name; other installations can keep running."""
    from ctypes import wintypes as wt
    class Entry(ctypes.Structure):
        _fields_ = [
            ("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("pid", wt.DWORD),
            ("heap", ctypes.c_size_t), ("module", wt.DWORD), ("threads", wt.DWORD),
            ("parent", wt.DWORD), ("priority", wt.LONG), ("flags", wt.DWORD),
            ("name", wt.WCHAR * wt.MAX_PATH),
        ]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.Process32FirstW.argtypes = kernel.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(Entry)]
    snap = kernel.CreateToolhelp32Snapshot(2, 0)
    if snap == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(entry)
        ok = kernel.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.pid != exclude and entry.name.casefold() == APP_NAME.casefold():
                with _observed_process(entry.pid, root / APP_NAME) as observed:
                    if observed and observed[0].WaitForSingleObject(observed[1], 0) == 258:
                        return True
            ok = kernel.Process32NextW(snap, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(snap)
    return False


def _uninstall(root, home):
    with _exclusive(home):
        if _read_state(home):
            raise UpdateBusy("请先完成正在进行的更新。")
        extra = _plain(home / "extra.json")
        if extra.exists():
            for name, digest in _json(extra).items():
                if not re.fullmatch("[a-f0-9]{64}", str(digest)):
                    raise DeltaError("更新文件清单无效。")
                dest = safe_path(root, name)
                if _hash(dest) == digest:
                    dest.unlink()
        _recovery_at_logon(root, home, False)
    for name in ("failed.json", "extra.json", HELPER_NAME, "lock"):
        _plain(home / name).unlink(missing_ok=True)
    # Keep any user-created files that happen to reside alongside our work files.
    if set(home.iterdir()) == {home / ".owner"}:
        (home / ".owner").unlink()
        home.rmdir()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not getattr(sys, "frozen", False) or not argv:
        return 2
    exe = Path(sys.executable)
    root = exe.parent.parent if exe.parent.name == STATE_DIR else exe.parent
    if exe.name != HELPER_NAME or not _registration(root):
        return 2
    cmd = argv[0]
    try:
        try:
            _plain(exe)
        except DeltaError:
            if cmd == "--open" and exe.parent == root and argv[1:] in ([], ["--startup"]):
                _spawn(root / APP_NAME, argv[1:])
                return 0
            return 2
        home = _home(root)
        if cmd == "--open" and exe.parent == root and argv[1:] in ([], ["--startup"]):
            if home and _read_state(home):
                _spawn(_plain(home / HELPER_NAME), ["--recover"])
            else:
                _spawn(_plain(root / APP_NAME), argv[1:])
        elif cmd == "--uninstall-delta" and exe.parent == root and len(argv) == 1:
            if home:
                _uninstall(root, home)
        elif home and exe.parent == home and cmd in ("--recover", "--apply") and len(argv) <= 2:
            with _exclusive(home):
                _wait_for_exit(int(argv[1]) if len(argv) == 2 else 0, root / APP_NAME)
                _run(root, home)
        else:
            return 2
        return 0
    except UpdateBusy:
        return 0 if cmd != "--uninstall-delta" else 1
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        ctypes.windll.user32.MessageBoxW(None, "更新未完成，请重新打开工具箱。\n" + str(exc), "Omini 工具箱", 0x30)
        return 1


if __name__ == "__main__":
    sys.exit(main())
