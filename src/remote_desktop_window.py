"""Host an attended RustDesk session in a Windows Qt widget."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import os
import sys
from time import monotonic

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import QApplication, QWidget

from remote_desktop import RemoteDesktop, RemoteDesktopRequest


_REMOTE_SUFFIX = " - Remote Desktop - RustDesk"
_GWL_STYLE = -16
_GWL_EXSTYLE = -20
_WS_CHILD = 0x40000000
_WS_VISIBLE = 0x10000000
_WS_CLIPSIBLINGS = 0x04000000
_TOP_LEVEL_STYLES = 0x80000000 | 0x00CF0000 | 0x21000000
_WS_EX_APPWINDOW = 0x00040000
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_ASYNCWINDOWPOS = 0x4000
_WM_CLOSE = 0x0010
_WINDOW_TIMEOUT = 20
_CLOSE_TIMEOUT = 5


@dataclass(frozen=True)
class _NativeWindow:
    handle: int
    pid: int
    thread: int
    title: str

    @property
    def key(self) -> tuple[int, int, int]:
        return self.handle, self.pid, self.thread

    def matches(self, request: RemoteDesktopRequest) -> bool:
        if not self.title.endswith(_REMOTE_SUFFIX):
            return False
        label = self.title.removesuffix(_REMOTE_SUFFIX)
        target = f"{request.peer_id}/r@{request.server}"
        return label == request.peer_id or label == target or label.startswith((target + "?", target + "@"))


@dataclass(frozen=True)
class _AttachedWindow:
    window: _NativeWindow
    parent: int
    style: int
    ex_style: int
    bounds: tuple[int, int, int, int]


def _bind(dll, name, result, *arguments):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = arguments
    return function


def _image_key(path) -> str:
    return os.path.normcase(os.path.abspath(path))


class _Win32:
    def __init__(self):
        user = ctypes.WinDLL("user32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        hwnd, boolean, dword = wintypes.HWND, wintypes.BOOL, wintypes.DWORD
        point, rect = ctypes.POINTER(dword), ctypes.POINTER(wintypes.RECT)
        self.enum_callback = ctypes.WINFUNCTYPE(boolean, hwnd, wintypes.LPARAM)
        self.enum_windows = _bind(user, "EnumWindows", boolean, self.enum_callback, wintypes.LPARAM)
        self.get_title = _bind(user, "GetWindowTextW", ctypes.c_int, hwnd, wintypes.LPWSTR, ctypes.c_int)
        self.get_thread = _bind(user, "GetWindowThreadProcessId", dword, hwnd, point)
        self.get_style = _bind(user, "GetWindowLongW", wintypes.LONG, hwnd, ctypes.c_int)
        self.set_style = _bind(user, "SetWindowLongW", wintypes.LONG, hwnd, ctypes.c_int, wintypes.LONG)
        self.get_parent = _bind(user, "GetParent", hwnd, hwnd)
        self.set_parent = _bind(user, "SetParent", hwnd, hwnd, hwnd)
        self.get_bounds = _bind(user, "GetWindowRect", boolean, hwnd, rect)
        self.get_client_rect = _bind(user, "GetClientRect", boolean, hwnd, rect)
        self.client_origin = _bind(user, "ClientToScreen", boolean, hwnd, ctypes.POINTER(wintypes.POINT))
        self.position = _bind(user, "SetWindowPos", boolean, hwnd, hwnd, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, wintypes.UINT)
        self.post = _bind(user, "PostMessageW", boolean, hwnd, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        self.is_hung = _bind(user, "IsHungAppWindow", boolean, hwnd)
        self.get_child = _bind(user, "GetWindow", hwnd, hwnd, wintypes.UINT)
        self.set_focus = _bind(user, "SetFocus", hwnd, hwnd)
        self.get_focus = _bind(user, "GetFocus", hwnd)
        self.attach_input = _bind(user, "AttachThreadInput", boolean, dword, dword, boolean)
        self.current_thread = _bind(kernel, "GetCurrentThreadId", dword)
        self.open_process = _bind(kernel, "OpenProcess", wintypes.HANDLE, dword, boolean, dword)
        self.get_image = _bind(kernel, "QueryFullProcessImageNameW", boolean, wintypes.HANDLE, dword,
                               wintypes.LPWSTR, point)
        self.close_handle = _bind(kernel, "CloseHandle", boolean, wintypes.HANDLE)

    def _process_image(self, pid: int) -> str:
        process = self.open_process(0x1000, False, pid)
        if not process:
            return ""
        try:
            size = wintypes.DWORD(32768)
            value = ctypes.create_unicode_buffer(size.value)
            return _image_key(value.value) if self.get_image(process, 0, value, ctypes.byref(size)) else ""
        finally:
            self.close_handle(process)

    def visible_remote_windows(self, request: RemoteDesktopRequest) -> list[_NativeWindow]:
        allowed = {_image_key(path) for path in request.images}
        images = {}
        windows = []

        @self.enum_callback
        def visit(handle, _):
            if not self.is_visible(handle):
                return True
            title = ctypes.create_unicode_buffer(2048)
            self.get_title(handle, title, len(title))
            if not title.value.endswith(_REMOTE_SUFFIX):
                return True
            pid = wintypes.DWORD()
            thread = self.get_thread(handle, ctypes.byref(pid))
            if pid.value not in images:
                images[pid.value] = self._process_image(pid.value)
            if images[pid.value] in allowed:
                windows.append(_NativeWindow(handle, pid.value, thread, title.value))
            return True

        self.enum_windows(visit, 0)
        return windows

    def owns(self, window: _NativeWindow) -> bool:
        pid = wintypes.DWORD()
        return self.get_thread(window.handle, ctypes.byref(pid)) == window.thread and pid.value == window.pid

    def is_visible(self, handle: int) -> bool:
        # WS_VISIBLE tracks RustDesk hiding its own window, even when a stacked
        # Qt page has already hidden the containing native widget.
        return bool(self.get_style(handle, _GWL_STYLE) & _WS_VISIBLE)

    def _style(self, handle: int, which: int, style: int) -> None:
        ctypes.set_last_error(0)
        previous = self.set_style(handle, which, style)
        if not previous and (error := ctypes.get_last_error()):
            raise ctypes.WinError(error)

    def _parent(self, handle: int, parent: int) -> None:
        ctypes.set_last_error(0)
        old_parent = self.set_parent(handle, parent)
        if not old_parent and (error := ctypes.get_last_error()):
            raise ctypes.WinError(error)

    def attach(self, window: _NativeWindow, parent: int) -> _AttachedWindow:
        handle = window.handle
        rect = wintypes.RECT()
        if not self.owns(window) or self.is_hung(handle) or not self.get_bounds(handle, ctypes.byref(rect)):
            raise OSError("远程会话窗口尚未就绪。")
        attached = _AttachedWindow(window, parent, self.get_style(handle, _GWL_STYLE),
                                   self.get_style(handle, _GWL_EXSTYLE),
                                   (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top))
        try:
            self._style(handle, _GWL_STYLE, (attached.style | _WS_CHILD | _WS_CLIPSIBLINGS) & ~_TOP_LEVEL_STYLES)
            self._style(handle, _GWL_EXSTYLE, attached.ex_style & ~_WS_EX_APPWINDOW)
            self._parent(handle, parent)
            self.resize(attached, _SWP_FRAMECHANGED)
        except OSError:
            self.detach(attached)
            raise
        return attached

    def resize(self, attached: _AttachedWindow, extra_flags: int = 0) -> None:
        handle, parent = attached.window.handle, attached.parent
        parent_area, child_area, child_bounds = wintypes.RECT(), wintypes.RECT(), wintypes.RECT()
        parent_origin, child_origin = wintypes.POINT(), wintypes.POINT()
        if not (self.get_client_rect(parent, ctypes.byref(parent_area))
                and self.get_client_rect(handle, ctypes.byref(child_area))
                and self.get_bounds(handle, ctypes.byref(child_bounds))
                and self.client_origin(parent, ctypes.byref(parent_origin))
                and self.client_origin(handle, ctypes.byref(child_origin))):
            return
        if not extra_flags and (child_area.right, child_area.bottom, child_origin.x, child_origin.y) == (
            parent_area.right, parent_area.bottom, parent_origin.x, parent_origin.y
        ):
            return
        # Flutter's frameless window retains a thin internal non-client frame
        # even after WS_CAPTION is removed. Keep the rendered area aligned.
        margin_x = child_origin.x - child_bounds.left
        margin_y = child_origin.y - child_bounds.top
        width = parent_area.right + child_bounds.right - child_bounds.left - child_area.right
        height = parent_area.bottom + child_bounds.bottom - child_bounds.top - child_area.bottom
        flags = _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_ASYNCWINDOWPOS | extra_flags
        self.position(handle, None, -margin_x, -margin_y, width, height, flags)

    def detach(self, attached: _AttachedWindow) -> None:
        window = attached.window
        if not self.owns(window):
            return
        handle = window.handle
        if self.get_parent(handle) == attached.parent:
            self._parent(handle, 0)
        # Preserve whether RustDesk intentionally hid the session on close.
        current_visibility = self.get_style(handle, _GWL_STYLE) & _WS_VISIBLE
        self._style(handle, _GWL_STYLE, (attached.style & ~_WS_VISIBLE) | current_visibility)
        self._style(handle, _GWL_EXSTYLE, attached.ex_style)
        flags = _SWP_FRAMECHANGED | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_ASYNCWINDOWPOS
        self.position(handle, None, *attached.bounds, flags)

    def focus(self, window: _NativeWindow) -> None:
        if not self.owns(window):
            return
        target = self.get_child(window.handle, 5) or window.handle  # GW_CHILD is usually the Flutter view.
        self.set_focus(target)
        if self.get_focus() == target:
            return
        thread = self.current_thread()
        if thread != window.thread and self.attach_input(thread, window.thread, True):
            try:
                self.set_focus(target)
            finally:
                self.attach_input(thread, window.thread, False)

    def close(self, window: _NativeWindow) -> bool:
        return self.owns(window) and bool(self.post(window.handle, _WM_CLOSE, 0, 0))


class EmbeddedRemoteDesktop(QWidget):
    """Display the native RustDesk window for the single session started here."""

    status_changed = Signal(str)
    session_changed = Signal(bool)
    close_stalled = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setObjectName("embeddedRustDesk")
        self._native = _Win32() if sys.platform == "win32" else None
        self._request: RemoteDesktopRequest | None = None
        self._attached: _AttachedWindow | None = None
        self._launched_at = 0.0
        self._close_requested_at: float | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(125)
        self._timer.timeout.connect(self._poll)
        if app := QApplication.instance():
            app.aboutToQuit.connect(self._shutdown)

    def is_active(self) -> bool:
        return self._request is not None

    def start(self, remote: RemoteDesktop, peer_id: str) -> None:
        if self._native is None:
            raise ValueError("远程画面嵌入适用于 Windows。")
        if self.is_active():
            raise ValueError("请先结束当前远程会话。")
        request = remote.session_request(peer_id)
        if self._native.visible_remote_windows(request):
            raise ValueError("远程引擎已有独立会话，请先结束原有会话。")
        remote.start_session(request)
        self._request = request
        self._launched_at = monotonic()
        self._timer.start()
        self.session_changed.emit(True)
        self.status_changed.emit("正在打开远程会话，请等待对方确认请求。")

    def close_session(self) -> None:
        if not self.is_active() or self._close_requested_at is not None:
            return
        if self._attached and not self._native.close(self._attached.window):
            self._finish("远程会话已关闭。")
            return
        self._close_requested_at = monotonic()
        self.status_changed.emit("正在结束远程会话。")

    def _finish(self, message: str) -> None:
        self._timer.stop()
        if self._attached is not None:
            try:
                self._native.detach(self._attached)
            except OSError:
                if self._native.owns(self._attached.window):
                    message = "已结束远程会话。远程引擎正在恢复自己的窗口。"
        self._attached = None
        self._request = None
        self._close_requested_at = None
        self.status_changed.emit(message)
        self.session_changed.emit(False)

    def _poll(self) -> None:
        if self._attached is not None:
            window = self._attached.window
            if not self._native.owns(window) or not self._native.is_visible(window.handle):
                self._finish("远程会话已结束。")
            elif self._close_requested_at is not None and monotonic() - self._close_requested_at >= _CLOSE_TIMEOUT:
                self._close_requested_at = None
                self.status_changed.emit("远程引擎仍在结束会话，请查看画面内的提示。")
                self.close_stalled.emit()
            else:
                self._native.resize(self._attached)
            return

        candidates = [window for window in self._native.visible_remote_windows(self._request)
                      if window.matches(self._request)]
        if len(candidates) == 1:
            window = candidates[0]
            if self._close_requested_at is not None:
                self._native.close(window)
                self._finish("已取消打开远程会话。")
                return
            try:
                self._attached = self._native.attach(window, int(self.winId()))
            except OSError:
                self._native.close(window)
                self._finish("远程会话窗口未能嵌入，请结束会话后重试。")
                return
            self.status_changed.emit("OminiDesk 会话画面已打开。连接状态和批准请求显示在画面中。")
        elif monotonic() - self._launched_at >= _WINDOW_TIMEOUT:
            self._finish("未找到对应的远程会话窗口，请重试。")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._attached is not None and self._native.owns(self._attached.window):
            self._native.resize(self._attached)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if self._attached is not None:
            self._native.focus(self._attached.window)

    def _shutdown(self) -> None:
        if self.is_active():
            self.close_session()
            self._finish("远程会话已结束。")
