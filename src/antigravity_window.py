"""Embed the main Windows window of an Antigravity Tools process launched by Omini."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes as wt
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QFrame

_TITLE = "Antigravity Tools"
_HOST_PROPERTY = "OminiDuck.AntigravityTools.Host"
_GWL_STYLE, _GWL_EXSTYLE = -16, -20
_WS_CHILD, _WS_CLIPSIBLINGS, _WS_VISIBLE = 0x40000000, 0x04000000, 0x10000000
_TOP_LEVEL = 0x80000000 | 0x00CF0000 | 0x21000000  # popup, window decorations, min/max
_WS_EX_APPWINDOW = 0x00040000
_SWP_NOZORDER, _SWP_NOACTIVATE, _SWP_FRAMECHANGED, _SWP_SHOWWINDOW = 4, 16, 32, 64


if sys.platform == "win32":
    _user = ctypes.WinDLL("user32", use_last_error=True)
    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _visitor = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def _bind(name, result, *args, dll=_user):
        func = getattr(dll, name)
        func.restype = result
        func.argtypes = args

    _bind("EnumWindows", wt.BOOL, _visitor, wt.LPARAM)
    _bind("GetWindowThreadProcessId", wt.DWORD, wt.HWND, ctypes.POINTER(wt.DWORD))
    _bind("GetWindowTextW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
    _bind("GetParent", wt.HWND, wt.HWND)
    _bind("SetParent", wt.HWND, wt.HWND, wt.HWND)
    _bind("GetWindowLongW", wt.LONG, wt.HWND, ctypes.c_int)
    _bind("SetWindowLongW", wt.LONG, wt.HWND, ctypes.c_int, wt.LONG)
    _bind("GetWindowRect", wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
    _bind("GetClientRect", wt.BOOL, wt.HWND, ctypes.POINTER(wt.RECT))
    _bind("ClientToScreen", wt.BOOL, wt.HWND, ctypes.POINTER(wt.POINT))
    _bind("PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    _bind("SetWindowPos", wt.BOOL, wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
          ctypes.c_int, ctypes.c_int, wt.UINT)
    _bind("IsHungAppWindow", wt.BOOL, wt.HWND)
    _bind("IsWindowVisible", wt.BOOL, wt.HWND)
    _bind("SetPropW", wt.BOOL, wt.HWND, wt.LPCWSTR, wt.HANDLE)
    _bind("GetPropW", wt.HANDLE, wt.HWND, wt.LPCWSTR)
    _bind("RemovePropW", wt.HANDLE, wt.HWND, wt.LPCWSTR)
    _bind("OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD, dll=_kernel)
    _bind("CloseHandle", wt.BOOL, wt.HANDLE, dll=_kernel)
    _bind("QueryFullProcessImageNameW", wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR,
          ctypes.POINTER(wt.DWORD), dll=_kernel)


def _owner(hwnd: int) -> int:
    pid = wt.DWORD()
    _user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _is_main(hwnd: int, pid: int) -> bool:
    if not hwnd or pid <= 0 or _owner(hwnd) != pid or _user.GetParent(hwnd):
        return False
    title = ctypes.create_unicode_buffer(len(_TITLE) + 2)
    _user.GetWindowTextW(hwnd, title, len(title))
    return (title.value == _TITLE and not (_user.GetWindowLongW(hwnd, _GWL_STYLE) & _WS_CHILD)
            and not _user.GetPropW(hwnd, _HOST_PROPERTY))


def _matches_executable(pid: int, executable: Path) -> bool:
    process = _kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not process:
        return False
    try:
        size = wt.DWORD(32768)
        path = ctypes.create_unicode_buffer(size.value)
        return bool(_kernel.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
                    and Path(path.value) == executable)
    finally:
        _kernel.CloseHandle(process)


def _find_main(*, pid: int | None = None, executable: Path | None = None) -> tuple[int, int] | None:
    found = None

    @_visitor
    def visit(hwnd, _):
        nonlocal found
        owner = pid if pid is not None else _owner(hwnd)
        if not _is_main(hwnd, owner):
            return True
        if executable is not None and not _matches_executable(owner, executable):
            return True
        found = hwnd, owner
        return False

    _user.EnumWindows(visit, 0)
    return found


def find_main_window(pid: int, *, visible_only: bool = False) -> int:
    """Wait for Tauri's first show on launch. Hidden tray windows may be reused later."""
    if sys.platform != "win32" or pid <= 0:
        return 0
    match = _find_main(pid=pid)
    if match and visible_only and not _user.IsWindowVisible(match[0]):
        return 0
    return match[0] if match else 0


def find_runtime_window(executable: Path) -> tuple[int, int] | None:
    """Find a tray instance only at the exact, already verified runtime path."""
    if sys.platform != "win32" or not executable.is_absolute():
        return None
    return _find_main(executable=executable)


def request_close(hwnd: int, pid: int) -> bool:
    """Post WM_CLOSE only to the detached main window. The app may go to tray."""
    return (sys.platform == "win32" and _is_main(hwnd, pid)
            and bool(_user.PostMessageW(hwnd, 0x0010, 0, 0)))


def _change(function, *args) -> None:
    # SetParent and SetWindowLongW can return zero on success.
    ctypes.set_last_error(0)
    if not function(*args) and (error := ctypes.get_last_error()):
        raise ctypes.WinError(error)


def _position(hwnd: int, x: int, y: int, width: int, height: int, *, frame=False) -> None:
    flags = _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_SHOWWINDOW
    if frame:
        flags |= _SWP_FRAMECHANGED
    if not _user.SetWindowPos(hwnd, None, x, y, width, height, flags):
        raise ctypes.WinError(ctypes.get_last_error())


@dataclass(frozen=True)
class _Attachment:
    hwnd: int
    pid: int
    host: int
    style: int
    ex_style: int
    bounds: tuple[int, int, int, int]

    def owns_window(self) -> bool:
        # Windows discards properties on destruction, even if the same process
        # subsequently creates another window with a recycled numeric HWND.
        return _owner(self.hwnd) == self.pid and _user.GetPropW(self.hwnd, _HOST_PROPERTY) == self.host

    def fit(self, *, frame=False) -> None:
        # Use native pixels on both sides, including when changing monitors.
        area = wt.RECT()
        if not _user.GetClientRect(self.host, ctypes.byref(area)):
            raise ctypes.WinError(ctypes.get_last_error())
        # Tauri restores decorations after loading the page and permits dragging
        # its main view. Only reposition when the embedded geometry has changed.
        style = _user.GetWindowLongW(self.hwnd, _GWL_STYLE)
        if (style & _TOP_LEVEL) or not (style & _WS_CHILD):
            _change(_user.SetWindowLongW, self.hwnd, _GWL_STYLE,
                    (style & ~_TOP_LEVEL) | _WS_CHILD | _WS_CLIPSIBLINGS)
            frame = True
        if not frame and style & _WS_VISIBLE:
            origin, bounds = wt.POINT(), wt.RECT()
            if (_user.ClientToScreen(self.host, ctypes.byref(origin))
                    and _user.GetWindowRect(self.hwnd, ctypes.byref(bounds))
                    and (bounds.left, bounds.top) == (origin.x, origin.y)
                    and (bounds.right - origin.x, bounds.bottom - origin.y) == (area.right, area.bottom)):
                return
        _position(self.hwnd, 0, 0, max(1, area.right), max(1, area.bottom), frame=frame)

    def restore(self) -> None:
        if not self.owns_window():
            return
        parent = _user.GetParent(self.hwnd)
        if parent == self.host:
            _change(_user.SetParent, self.hwnd, None)
        elif parent:
            # A different parent has taken over this window.
            _user.RemovePropW(self.hwnd, _HOST_PROPERTY)
            return
        _change(_user.SetWindowLongW, self.hwnd, _GWL_STYLE, self.style & ~_WS_VISIBLE)
        _change(_user.SetWindowLongW, self.hwnd, _GWL_EXSTYLE, self.ex_style)
        _position(self.hwnd, *self.bounds, frame=True)
        _user.RemovePropW(self.hwnd, _HOST_PROPERTY)


class ManagerWindowHost(QFrame):
    """The native Qt parent handles clipping and visibility on tab changes."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._attached: _Attachment | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._fit)
        QApplication.instance().aboutToQuit.connect(self.detach)

    def attach(self, hwnd: int, pid: int) -> None:
        if sys.platform != "win32" or QApplication.platformName() != "windows":
            raise OSError("嵌入 Antigravity Tools 需要 Windows 桌面。")
        if self.is_attached():
            raise OSError("已有嵌入窗口，请先分离。")
        host = int(self.winId())
        rect = wt.RECT()
        if (not _is_main(hwnd, pid) or hwnd == host or _user.IsHungAppWindow(hwnd)
                or not _user.GetWindowRect(hwnd, ctypes.byref(rect))):
            raise OSError("Antigravity Tools 主窗口尚未就绪。")
        state = _Attachment(
            hwnd, pid, host, _user.GetWindowLongW(hwnd, _GWL_STYLE), _user.GetWindowLongW(hwnd, _GWL_EXSTYLE),
            (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top),
        )
        if not _user.SetPropW(hwnd, _HOST_PROPERTY, host):
            raise ctypes.WinError(ctypes.get_last_error())
        self._attached = state
        try:
            style = (state.style & ~_TOP_LEVEL) | _WS_CHILD | _WS_CLIPSIBLINGS
            _change(_user.SetWindowLongW, hwnd, _GWL_STYLE, style)
            _change(_user.SetWindowLongW, hwnd, _GWL_EXSTYLE, state.ex_style & ~_WS_EX_APPWINDOW)
            _change(_user.SetParent, hwnd, host)
            state.fit(frame=True)
        except OSError:
            self.detach()
            raise
        if self.isVisible():
            self._timer.start()

    def is_attached(self) -> bool:
        state = self._attached
        return bool(state and state.owns_window() and _user.GetParent(state.hwnd) == state.host)

    def detach(self) -> None:
        if self._attached:
            self._attached.restore()
            self._attached = None
        self._timer.stop()

    def _fit(self) -> None:
        if not self.is_attached():
            self._timer.stop()
        elif not _user.IsHungAppWindow(self._attached.hwnd):
            try:
                self._attached.fit()
            except OSError:
                # The foreign window can disappear while Qt delivers an event.
                pass

    def showEvent(self, event):
        super().showEvent(event)
        if self._attached:
            self._timer.start()
            self._fit()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()
