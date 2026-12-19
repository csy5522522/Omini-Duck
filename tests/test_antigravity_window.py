"""Exercise native embedding against a disposable process, without starting Tools."""

from __future__ import annotations

import ctypes
import subprocess
import sys
import unittest
from ctypes import wintypes as wt
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStackedWidget, QWidget

import antigravity_window as native

# Two hidden, off-screen Win32 windows in their own process. WM_CLOSE on the
# main one exits the fixture. Nothing is installed or fetched for these tests.
_FIXTURE = """
import ctypes
from ctypes import wintypes as wt
user = ctypes.WinDLL("user32")
create = user.CreateWindowExW
create.restype = wt.HWND
create.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                   ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
user.IsWindow.argtypes = [wt.HWND]
main, mini = [create(0x80, "STATIC", "Antigravity " + name, 0x00CF0000,
                     -20000, -20000, 900, 640, None, None, None, None)
              for name in ("Tools", "Mini")]
print(main, mini, flush=True)
msg = wt.MSG()
while user.IsWindow(main) and user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
    user.DispatchMessageW(ctypes.byref(msg))
"""


@unittest.skipUnless(sys.platform == "win32", "requires a Windows desktop")
class ManagerWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        if cls.app.platformName() != "windows":
            raise unittest.SkipTest("requires the native Windows Qt platform")

    def setUp(self):
        self.proc = subprocess.Popen(
            [sys.executable, "-c", _FIXTURE], stdout=subprocess.PIPE, text=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.addCleanup(self.cleanup_fixture)
        self.pid = self.proc.pid
        self.hwnd, self.mini = map(int, self.proc.stdout.readline().split())
        self.stack = QStackedWidget()
        self.stack.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.stack.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.stack.setGeometry(-21000, -21000, 620, 380)
        self.host = native.ManagerWindowHost()
        self.stack.addWidget(self.host)
        self.stack.addWidget(QWidget())
        self.addCleanup(self.stack.deleteLater)
        self.addCleanup(self.stack.close)
        self.addCleanup(self.host.detach)

    def cleanup_fixture(self):
        if self.proc.poll() is None:
            self.proc.terminate()
        self.proc.wait(timeout=3)
        self.proc.stdout.close()

    def bounds(self, hwnd):
        rect = wt.RECT()
        self.assertTrue(native._user.GetWindowRect(hwnd, ctypes.byref(rect)))
        return rect.left, rect.top, rect.right, rect.bottom

    def test_only_matching_process_and_main_window_can_be_used(self):
        self.assertEqual(native.find_main_window(self.pid), self.hwnd)
        self.assertEqual(native.find_main_window(self.pid, visible_only=True), 0)
        self.assertEqual(native.find_main_window(0), 0)
        for hwnd, pid in ((self.mini, self.pid), (self.hwnd, self.pid + 1), (0, self.pid)):
            with self.assertRaises(OSError):
                self.host.attach(hwnd, pid)
            self.assertFalse(native.request_close(hwnd, pid))
        self.assertIsNone(self.proc.poll())
        self.assertFalse(self.host.is_attached())

    def test_tray_reuse_requires_verified_absolute_executable_and_unclaimed_window(self):
        executable = Path(sys.executable)
        self.assertIsNone(native.find_runtime_window(Path(executable.name)))
        self.assertIsNone(native.find_runtime_window(executable.parent / "other" / executable.name))
        self.assertEqual(native.find_runtime_window(executable), (self.hwnd, self.pid))
        self.assertTrue(native._user.SetPropW(self.hwnd, native._HOST_PROPERTY, 1))
        self.assertIsNone(native.find_runtime_window(executable))
        self.assertFalse(native.request_close(self.hwnd, self.pid))
        native._user.RemovePropW(self.hwnd, native._HOST_PROPERTY)
        self.host.attach(self.hwnd, self.pid)
        self.assertIsNone(native.find_runtime_window(executable))
        self.host.detach()
        self.assertEqual(native.find_runtime_window(executable), (self.hwnd, self.pid))

    def test_attach_resize_hide_restore_and_close(self):
        before = self.bounds(self.hwnd)
        visible = ctypes.WinDLL("user32").IsWindowVisible
        visible.argtypes = [wt.HWND]
        self.stack.show()
        self.host.attach(self.hwnd, self.pid)
        self.assertTrue(self.host.is_attached())
        self.assertEqual(native.find_main_window(self.pid), 0)
        self.assertFalse(native.request_close(self.hwnd, self.pid))
        self.stack.resize(710, 410)
        QTest.qWait(40)
        self.assertTrue(visible(self.hwnd))
        self.assertEqual(self.bounds(self.hwnd), self.bounds(int(self.host.winId())))
        self.stack.setCurrentIndex(1)
        self.assertFalse(visible(self.hwnd))
        self.assertFalse(self.host._timer.isActive())
        self.assertTrue(self.host.is_attached())
        self.stack.setCurrentIndex(0)
        self.assertTrue(visible(self.hwnd))
        # Simulate Tauri restoring window decorations and saved coordinates.
        style = native._user.GetWindowLongW(self.hwnd, native._GWL_STYLE)
        native._user.SetWindowLongW(self.hwnd, native._GWL_STYLE, style | 0x00CF0000)
        native._position(self.hwnd, 15, 15, 440, 300)
        with patch.object(native._user, "SetWindowPos", wraps=native._user.SetWindowPos) as position:
            QTest.qWait(650)
            position.assert_called_once()
            flags = position.call_args.args[-1]
            self.assertTrue(flags & native._SWP_NOACTIVATE)
            self.assertTrue(flags & native._SWP_NOZORDER)
        self.assertEqual(native._user.GetWindowLongW(self.hwnd, native._GWL_STYLE), style)
        self.assertEqual(self.bounds(self.hwnd), self.bounds(int(self.host.winId())))
        self.host.detach()
        self.host.detach()
        self.assertEqual(native.find_main_window(self.pid), self.hwnd)
        self.assertEqual(self.bounds(self.hwnd), before)
        self.assertTrue(visible(self.hwnd))
        self.assertEqual(native.find_main_window(self.pid, visible_only=True), self.hwnd)
        self.assertTrue(native.request_close(self.hwnd, self.pid))
        self.proc.wait(timeout=3)

    def test_failed_resize_restores_standalone_window(self):
        before = self.bounds(self.hwnd)
        with (
            patch.object(native._Attachment, "fit", side_effect=OSError("test failure")),
            self.assertRaisesRegex(OSError, "test failure"),
        ):
            self.host.attach(self.hwnd, self.pid)
        self.assertFalse(self.host.is_attached())
        self.assertEqual(native.find_main_window(self.pid), self.hwnd)
        self.assertEqual(self.bounds(self.hwnd), before)

    def test_stale_window_is_not_moved_or_restored(self):
        self.host.attach(self.hwnd, self.pid)
        # A recycled HWND does not carry the original ownership marker.
        native._user.RemovePropW(self.hwnd, native._HOST_PROPERTY)
        self.assertFalse(self.host.is_attached())
        with patch.object(native, "_position") as position:
            self.host._fit()
            self.host.detach()
            position.assert_not_called()
        self.proc.terminate()
        self.proc.wait(timeout=3)
        self.assertEqual(native.find_main_window(self.pid), 0)
        self.assertFalse(native.request_close(self.hwnd, self.pid))
