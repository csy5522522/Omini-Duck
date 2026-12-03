"""Run a packaged Windows incremental update and its rollback in a disposable Inno installation."""
import argparse
from contextlib import contextmanager
import ctypes
from ctypes import wintypes as wt
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid

import psutil

from verify_installer import VERIFICATION_KEY, installer_version, run, uninstall_entry

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from delta_apply import APP_NAME, HELPER_NAME, STATE_DIR, prefer_full_update
from delta_package import build_delta, verify_tree


def wait_for(test, message, timeout=80):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = test()
        if result:
            return result
        time.sleep(0.18)
    raise RuntimeError(message)


class Startup(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("reserved", wt.LPWSTR), ("desktop", wt.LPWSTR), ("title", wt.LPWSTR),
                *[(name, wt.DWORD) for name in ("x", "y", "width", "height", "cols", "rows", "fill", "flags")],
                ("show", wt.WORD), ("reserved_size", wt.WORD), ("reserved_bytes", wt.LPVOID),
                ("stdin", wt.HANDLE), ("stdout", wt.HANDLE), ("stderr", wt.HANDLE)]


class ProcessInfo(ctypes.Structure):
    _fields_ = [("process", wt.HANDLE), ("thread", wt.HANDLE), ("pid", wt.DWORD), ("tid", wt.DWORD)]


@contextmanager
def test_desktop():
    user = ctypes.WinDLL("user32", use_last_error=True)
    name = "OminiDeltaTest-" + uuid.uuid4().hex
    user.CreateDesktopW.argtypes = [wt.LPCWSTR, wt.LPCWSTR, wt.LPVOID, wt.DWORD, wt.DWORD, wt.LPVOID]
    user.CreateDesktopW.restype = wt.HANDLE
    desktop = user.CreateDesktopW(name, None, None, 0, 0x01FF, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield name, desktop
    finally:
        user.CloseDesktop.argtypes = [wt.HANDLE]
        user.CloseDesktop(desktop)


def launch_test_app(exe, port, env, desktop_name):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateProcessW.argtypes = [wt.LPCWSTR, wt.LPWSTR, wt.LPVOID, wt.LPVOID, wt.BOOL, wt.DWORD,
                                      wt.LPVOID, wt.LPCWSTR, ctypes.POINTER(Startup), ctypes.POINTER(ProcessInfo)]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    command = subprocess.list2cmdline([str(exe), "--self-test-update", "--delta-test-port", str(port)])
    block = "\0".join(f"{k}={v}" for k, v in sorted(env.items(), key=lambda pair: pair[0].upper())) + "\0"
    startup = Startup()
    startup.cb = ctypes.sizeof(startup)
    startup.desktop = desktop_name
    process = ProcessInfo()
    if not kernel.CreateProcessW(str(exe), ctypes.create_unicode_buffer(command), None, None, False, 0x400,
                                 ctypes.create_unicode_buffer(block), str(exe.parent), ctypes.byref(startup),
                                 ctypes.byref(process)):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel.CloseHandle(process.thread)
    kernel.CloseHandle(process.process)
    return psutil.Process(process.pid)


def installed_processes(root):
    expected = {root / APP_NAME, root / HELPER_NAME, root / STATE_DIR / HELPER_NAME}
    return [p for p in psutil.process_iter(["exe", "name"]) if p.info["name"] in (APP_NAME, HELPER_NAME)
            and p.info["exe"] and Path(p.info["exe"]) in expected]


def native_window(root, desktop):
    user = ctypes.WinDLL("user32", use_last_error=True)
    pids = {p.pid for p in installed_processes(root) if Path(p.info["exe"]) == root / APP_NAME}
    found = []
    window_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    user.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user.IsWindowVisible.argtypes = [wt.HWND]
    user.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user.EnumDesktopWindows.argtypes = [wt.HANDLE, window_proc, wt.LPARAM]

    @window_proc
    def visit(hwnd, unused):
        pid = wt.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(128)
            user.GetWindowTextW(hwnd, title, len(title))
            if title.value == "Omini Duck":
                found.append(pid.value)
        return True

    user.EnumDesktopWindows(desktop, visit, 0)
    return found


def stop_test_processes(root):
    # Only the isolated native windows are being closed, after the helper's transaction has finished.
    for p in installed_processes(root):
        try:
            p.terminate()
            p.wait(timeout=10)
        except psutil.NoSuchProcess:
            pass


@contextmanager
def feed(archive, new):
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    full = f"Omini-Toolbox-{new}-Setup.exe"
    body = json.dumps({"tag_name": "v" + new, "assets": [
        {"name": full, "id": 1, "state": "uploaded", "size": 10, "digest": "sha256:" + "0" * 64},
        {"name": archive.name, "id": 3, "state": "uploaded", "size": archive.stat().st_size,
         "digest": "sha256:" + digest},
        {"name": archive.name + ".sha256", "id": 4, "state": "uploaded", "size": 100}]}).encode()
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            calls.append(self.path)
            if self.path.endswith("/releases/latest"):
                data = body
            elif self.path.endswith("/assets/3"):
                data = archive.read_bytes()
            elif self.path.endswith("/assets/4"):
                data = archive.with_suffix(".zip.sha256").read_bytes()
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            yield server.server_port, calls
        finally:
            server.shutdown()


def exercise(root, image, old, new, env, desktop, scratch, *, broken=False):
    archive = scratch / f"Omini-Toolbox-{old}-to-{new}-Delta.zip"
    manifest = build_delta(root, image, old, new, archive)
    with feed(archive, new) as (port, calls):
        previous = launch_test_app(root / APP_NAME, port, env, desktop[0])
        try:
            if previous.wait(timeout=90) != 0:
                raise RuntimeError(f"The original GUI did not hand off the update. Requests: {calls}")
        except psutil.TimeoutExpired as error:
            raise RuntimeError(f"The original GUI did not exit for the update. Requests: {calls}") from error
        wait_for(lambda: not (root / STATE_DIR / "transaction.json").exists()
                 and (prefer_full_update(root, old, new) if broken else
                      uninstall_entry(VERIFICATION_KEY)["DisplayVersion"] == new),
                 "The frozen helper did not complete the transaction", 125)
        restarted = wait_for(lambda: native_window(root, desktop[1]), "The restarted native main window is missing")
    assert previous.pid not in restarted
    assert any(s.endswith("/assets/3") for s in calls) and any(s.endswith("/assets/4") for s in calls)
    assert not any(s.endswith("/assets/1") for s in calls)
    assert uninstall_entry(VERIFICATION_KEY)["DisplayVersion"] == (old if broken else new)
    verify_tree(root, manifest, "before" if broken else "after")
    wait_for(lambda: all(p.info["name"] != HELPER_NAME for p in installed_processes(root)),
             "Update helper has not finished cleanup")
    stop_test_processes(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", type=Path, required=True)
    parser.add_argument("--target-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--target-version", required=True)
    args = parser.parse_args()
    setup, future = args.setup.resolve(strict=True), args.target_dir.resolve(strict=True)
    old, new = installer_version(setup), args.target_version
    assert (future / HELPER_NAME).is_file() and (future / APP_NAME).is_file()
    actual = uninstall_entry()
    if uninstall_entry(VERIFICATION_KEY):
        raise RuntimeError("The isolated Inno registration is already in use.")
    report = {}
    with tempfile.TemporaryDirectory(prefix="omini-delta-install-") as tmp, test_desktop() as desktop:
        scratch = Path(tmp).resolve()
        root = scratch / "program"
        assert root.parent.parent == Path(tempfile.gettempdir()).resolve()
        env = {**os.environ, "APPDATA": str(scratch / "profile/roaming"),
               "LOCALAPPDATA": str(scratch / "profile/local"), "USERPROFILE": str(scratch / "profile"),
               "HTTPS_PROXY": "http://127.0.0.1:1", "HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": "127.0.0.1,localhost"}
        env.pop("QT_QPA_PLATFORM", None)
        appdata = Path(env["APPDATA"]) / "Omini工具箱"
        appdata.mkdir(parents=True)
        Path(env["LOCALAPPDATA"]).mkdir(parents=True)
        note = appdata / "personal-sentinel.txt"
        note.write_text("preserve verification profile", encoding="utf8")
        extra = "tools/verification-new-file.txt"
        image = scratch / "image"
        shutil.copytree(future, image)
        (image / extra).write_text("installed by delta", encoding="utf8")
        setup_args = [str(setup), "/OMINIVERIFY=1", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-",
                      "/NOCLOSEAPPLICATIONS", "/TASKS=", f"/DIR={root}", f"/GROUP=Omini-Delta-{uuid.uuid4().hex}"]
        user_file = root / "keep-my-file.txt"
        try:
            run(setup_args, env)
            entry = uninstall_entry(VERIFICATION_KEY)
            assert entry and Path(entry["InstallLocation"]).resolve() == root and entry["DisplayVersion"] == old
            user_file.write_text("user owned", encoding="utf8")
            # First install the real new program. Then offer a deliberately unbootable later test version.
            # Its recovery must restart the just-updated version rather than a partially restored directory.
            exercise(root, image, old, new, env, desktop, scratch)
            report["delta_download_auto_exit_native_restart_and_health_ack"] = True
            report["target_tree_and_registry_confirmed"] = True
            assert (root / extra).is_file() and user_file.read_text(encoding="utf8") == "user owned"
            report["new_managed_file_and_unmanaged_user_file"] = True
            parts = [int(i) for i in new.split(".")]
            later = ".".join(map(str, [parts[0], parts[1], parts[2] + 1]))
            (image / APP_NAME).write_bytes(b"deliberate unbootable Windows test program")
            exercise(root, image, new, later, env, desktop, scratch, broken=True)
            report["bad_start_restores_all_files_registry_and_native_window"] = True
            report["failed_pair_requests_full_installer_on_retry"] = prefer_full_update(root, new, later)
        finally:
            stop_test_processes(root)
            entry = uninstall_entry(VERIFICATION_KEY)
            if entry and Path(entry["InstallLocation"]).resolve() == root:
                run([str(root / "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], env)
        report["uninstall_removes_incremental_file_and_journal"] = not (root / extra).exists() and not (root / STATE_DIR).exists()
        report["preserves_user_files_after_restart_rollback_uninstall"] = (
            user_file.read_text(encoding="utf8") == "user owned" and note.read_text(encoding="utf8") == "preserve verification profile")
    report["test_registration_removed_real_installation_preserved"] = uninstall_entry(VERIFICATION_KEY) is None and uninstall_entry() == actual
    assert all(report.values()), report
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2), encoding="utf8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
