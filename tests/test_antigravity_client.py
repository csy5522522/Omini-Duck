"""No live process, window, registry or installed client is used in these tests."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import antigravity_client as client


class DesktopClientTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {
            "LOCALAPPDATA": str(self.root), "ProgramFiles": str(self.root / "machine"),
            "ProgramW6432": "", "ProgramFiles(x86)": "",
        }))
        self.enterContext(patch.object(client, "_registered_antigravity_paths", return_value=[]))
        self.enterContext(patch.object(client, "_path_desktop_executables", return_value=[]))
        self.enterContext(patch.object(client, "_session", side_effect=lambda pid: 2 if pid == 333 else 1))
        self.processes = {}
        self.enterContext(patch.object(client.psutil, "process_iter", side_effect=lambda _: list(self.processes.values())))
        self.enterContext(patch.object(client.psutil, "Process", side_effect=self.processes.__getitem__))
        self.wait = self.enterContext(patch.object(client.psutil, "wait_procs", side_effect=self.exit))
        self.launch = self.enterContext(patch.object(client.subprocess, "Popen"))
        self.user = self.enterContext(patch.object(client.ct, "WinDLL")).return_value
        self.user.GetDriveTypeW.return_value = 3
        self.windows = {101: 111}
        self.user.EnumWindows.side_effect = lambda cb, data: all(cb(hwnd, data) for hwnd in self.windows)
        self.user.GetWindowThreadProcessId.side_effect = self.window_pid
        self.user.GetWindow.return_value = 0
        self.user.IsWindowVisible.return_value = True
        self.user.PostMessageW.return_value = True
        self.classic = self.install("Antigravity", "Antigravity.exe")
        self.ide = self.install("Antigravity IDE", "Antigravity IDE.exe")

    def install(self, folder, name):
        path = self.root / "Programs" / folder / name
        resources = path.parent / "resources"
        resources.mkdir(parents=True, exist_ok=True)
        (resources / "app.asar").touch()
        path.touch()
        return path.resolve()

    def process(self, pid, path):
        process = Mock(pid=pid, info={"name": path.name})
        process.exe.return_value = str(path)
        process.cmdline.return_value = [str(path)]
        process.is_running.return_value = True
        self.processes[pid] = process
        return process

    def window_pid(self, hwnd, pointer):
        pointer._obj.value = self.windows[hwnd]
        return 1

    def exit(self, processes, timeout):
        for process in processes:
            self.processes.pop(process.pid)
        return processes, []

    def test_only_selected_session_and_visible_unowned_windows(self):
        main = self.process(111, self.classic)
        renderer = self.process(112, self.classic)
        other_target = self.process(222, self.ide)
        other_session = self.process(333, self.classic)
        manager = self.process(444, self.root / "antigravity-server.exe")
        self.windows.update({102: 111, 103: 111, 104: 111, 105: 222, 106: 333, 107: 444})
        self.user.IsWindowVisible.side_effect = lambda hwnd: hwnd != 103
        self.user.GetWindow.side_effect = lambda hwnd, flag: 101 if hwnd == 104 else 0
        app = client.desktop_client("classic")
        self.assertTrue(app.running)
        app.close()
        self.assertEqual(self.user.PostMessageW.call_args_list, [call(101, 0x10, 0, 0), call(102, 0x10, 0, 0)])
        self.wait.assert_called_once_with([main, renderer], timeout=20)
        other_session.exe.assert_not_called()
        manager.exe.assert_not_called()
        for unselected in (other_session, other_target, manager):
            unselected.cmdline.assert_not_called()
        app.reopen()
        app.reopen()
        self.launch.assert_called_once_with([str(self.classic)], cwd=self.classic.parent)

    def test_read_and_reopen_only_the_identity_and_profile(self):
        data = self.root / "用户 Profile"
        data.mkdir()
        main = self.process(111, self.ide)
        renderer = self.process(112, self.ide)
        main.cmdline.return_value = [str(self.ide), "--other-argument", "--user-data-dir", str(data), "workspace"]
        renderer.cmdline.return_value = [str(self.ide), "--type=renderer", f"--user-data-dir={data}"]
        app = client.desktop_client("ide", user_data_dir=data)
        self.assertEqual(app.executable, self.ide)
        self.assertEqual(app.user_data_dir, data.resolve())
        app.close()
        app.reopen()
        self.launch.assert_called_once_with([str(self.ide), f"--user-data-dir={data.resolve()}"], cwd=self.ide.parent)

    def test_discover_profile_from_running_process_or_configuration(self):
        path = self.root.resolve()
        app = client.desktop_client("classic", user_data_dir=path)
        self.assertFalse(app.running)
        self.assertEqual(app.user_data_dir, path)
        self.assertIsNone(client.desktop_client("classic").user_data_dir)
        process = self.process(111, self.classic)
        process.cmdline.return_value = [str(self.classic), f"--user-data-dir={path}"]
        self.assertEqual(client.desktop_client("classic").user_data_dir, path)

    def test_reject_invalid_ambiguous_remote_and_missing_directories(self):
        for args in (["--user-data-dir"], ["--user-data-dir="], ["--user-data-dir=relative"],
                     ["--user-data-dir", r"\\server\profile"], ["--user-data-dir", str(self.classic)],
                     ["--user-data-dir", str(self.root / "missing")],
                     ["--user-data-dir", str(self.root), f"--user-data-dir={self.root}"]):
            with self.subTest(args=args), self.assertRaises(RuntimeError):
                client.parse_user_data_dir(args)
        self.user.GetDriveTypeW.return_value = 4  # Network drive.
        with self.assertRaises(RuntimeError):
            client.desktop_client("ide", user_data_dir=self.root)

    def test_reject_mismatched_process_and_configured_profile(self):
        main = self.process(111, self.classic)
        main.cmdline.return_value = [str(self.classic), "--user-data-dir", str(self.root)]
        with self.assertRaisesRegex(RuntimeError, "不同"):
            client.desktop_client("classic", user_data_dir=self.classic.parent)
        renderer = self.process(112, self.classic)
        renderer.cmdline.return_value = [str(self.classic), f"--user-data-dir={self.classic.parent}"]
        with self.assertRaisesRegex(RuntimeError, "不同"):
            client.desktop_client("classic")
        self.user.PostMessageW.assert_not_called()

    def test_reject_profile_change_between_confirmation_and_close(self):
        main = self.process(111, self.classic)
        app = client.desktop_client("classic")
        main.cmdline.return_value = [str(self.classic), f"--user-data-dir={self.root}"]
        with self.assertRaisesRegex(RuntimeError, "目录已变化"):
            app.close()
        self.user.PostMessageW.assert_not_called()

    def test_ide_using_classic_filename(self):
        path = self.install("Antigravity IDE", "Antigravity.exe")
        self.process(111, path)
        self.assertFalse(client.desktop_client("classic").running)
        app = client.desktop_client("ide")
        app.close()
        app.reopen()
        self.launch.assert_called_once_with([str(path)], cwd=path.parent)

    def test_closed_client_stays_closed(self):
        app = client.desktop_client("ide")
        self.assertFalse(app.running)
        app.close()
        app.reopen()
        self.user.PostMessageW.assert_not_called()
        self.launch.assert_not_called()

    def test_unknown_missing_and_ambiguous_installations(self):
        with self.assertRaisesRegex(RuntimeError, "请选择"):
            client.desktop_client("agy")
        self.classic.unlink()
        with self.assertRaisesRegex(RuntimeError, "未找到"):
            client.desktop_client("classic")
        self.install("Google/Antigravity IDE", "Antigravity IDE.exe")
        with self.assertRaisesRegex(RuntimeError, "多个"):
            client.desktop_client("ide")
        self.process(111, self.classic)
        with self.assertRaisesRegex(RuntimeError, "核实"):
            client.desktop_client("classic")
        self.user.PostMessageW.assert_not_called()

    def test_client_exited_or_replaced_during_confirmation(self):
        self.process(111, self.ide)
        app = client.desktop_client("ide")
        self.process(111, self.ide)  # Same PID, new identity.
        with self.assertRaisesRegex(RuntimeError, "已变化"):
            app.close()
        self.processes.clear()
        app.close()
        app.reopen()
        self.user.PostMessageW.assert_not_called()
        self.launch.assert_not_called()

    def test_multiple_main_processes_or_no_main_window(self):
        self.process(111, self.ide)
        self.process(112, self.ide)
        app = client.desktop_client("ide")
        for windows in ({101: 111, 102: 112}, {}):
            self.windows = windows
            with self.assertRaisesRegex(RuntimeError, "主进程"):
                app.close()
        self.user.PostMessageW.assert_not_called()

    def test_changed_window_owner_is_not_sent_close(self):
        self.process(111, self.ide)
        owner = iter((111, 222))

        def changed(hwnd, pointer):
            pointer._obj.value = next(owner)

        self.user.GetWindowThreadProcessId.side_effect = changed
        with self.assertRaisesRegex(RuntimeError, "窗口已变化"):
            client.desktop_client("ide").close()
        self.user.PostMessageW.assert_not_called()

    def test_changed_executable_during_confirmation_is_not_closed(self):
        self.process(111, self.ide)
        app = client.desktop_client("ide")
        self.ide.write_bytes(b"updated")
        with self.assertRaisesRegex(RuntimeError, "已变化"):
            app.close()
        self.user.PostMessageW.assert_not_called()

    def test_replaced_executable_is_not_reopened(self):
        self.process(111, self.ide)
        app = client.desktop_client("ide")
        app.close()
        self.ide.write_bytes(b"updated")
        with self.assertRaisesRegex(RuntimeError, "已变化"):
            app.reopen()
        self.launch.assert_not_called()

    def test_refused_close_is_not_retried_by_force(self):
        process = self.process(111, self.ide)
        self.user.PostMessageW.return_value = False
        app = client.desktop_client("ide")
        with self.assertRaisesRegex(RuntimeError, "拒绝关闭"):
            app.close()
        app.reopen()
        self.wait.assert_not_called()
        process.kill.assert_not_called()
        process.terminate.assert_not_called()
        self.launch.assert_not_called()

    def test_timeout_or_save_cancel_does_not_force_exit_or_relaunch(self):
        process = self.process(111, self.classic)
        self.wait.side_effect = None
        self.wait.return_value = [], [process]
        app = client.desktop_client("classic")
        with self.assertRaisesRegex(RuntimeError, "仍在运行"):
            app.close()
        app.reopen()
        process.kill.assert_not_called()
        process.terminate.assert_not_called()
        self.launch.assert_not_called()

    def test_never_duplicate_a_manual_restart(self):
        self.process(111, self.ide)
        app = client.desktop_client("ide")
        app.close()
        self.process(222, self.ide)
        app.reopen()
        self.launch.assert_not_called()

    def test_reopen_failure_has_a_manual_recovery_message(self):
        self.process(111, self.classic)
        app = client.desktop_client("classic")
        app.close()
        self.launch.side_effect = OSError("test launch failure")
        with self.assertRaisesRegex(RuntimeError, "请手动启动"):
            app.reopen()
        self.launch.assert_called_once()
