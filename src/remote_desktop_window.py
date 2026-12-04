"""Host an attended RustDesk session in a Windows Qt widget."""

from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import sys
from ctypes import wintypes
from dataclasses import dataclass
from time import monotonic

import tomllib
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QFrame, QScrollArea, QWidget

from assistant_data import atomic_bytes
from remote_desktop import RemoteDesktop, RemoteDesktopRequest, _native_profile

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
_PEER_CONFIG_LIMIT = 262_144
_FIXED_VIEW = {"view_style": "adaptive", "scroll_style": "scrollbar",
               "follow_remote_cursor": False, "follow_remote_window": False}


def _fixed_view_config(data: bytes) -> bytes:
    encoding = "utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "utf-8"
    try:
        text = data.decode(encoding)
        previous = tomllib.loads(text)
        if all(type(previous.get(key)) is type(value) and previous[key] == value
               for key, value in _FIXED_VIEW.items()):
            return data
        newline = "\r\n" if "\r\n" in text else "\n"
        fields = "|".join(_FIXED_VIEW)
        assignments = (f"{key} = {json.dumps(value)}" for key, value in _FIXED_VIEW.items())
        table = re.search(r"(?m)^[ \t]*\[", text)
        end = table.start() if table else len(text)
        top = re.sub(rf"""(?m)^[ \t]*["']?(?:{fields})["']?[ \t]*=[^\r\n]*(?:\r?\n|$)""", "", text[:end])
        updated = newline.join(assignments) + newline + top + text[end:]
        if tomllib.loads(updated) != {**previous, **_FIXED_VIEW}:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("远程显示配置格式不受支持，原有设置已保留。") from None
    return updated.encode(encoding)


def _prepare_fixed_view(request: RemoteDesktopRequest) -> None:
    # RustDesk strips the relay suffix and query before locating the peer TOML.
    identity = f"{request.peer_id}@{request.server}".encode("ascii")
    filename = "base64_" + base64.b64encode(identity).decode("ascii") + ".toml"
    path = _native_profile() / "config" / "peers" / filename
    try:
        with path.open("rb") as stream:
            data = stream.read(_PEER_CONFIG_LIMIT + 1)
    except FileNotFoundError:
        data = b""
    if len(data) > _PEER_CONFIG_LIMIT:
        raise ValueError("远程显示配置过大，原有设置已保留。")
    updated = _fixed_view_config(data)
    if updated != data:
        atomic_bytes(path, updated)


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


class _AttachRollbackError(OSError):
    def __init__(self, attached: _AttachedWindow):
        super().__init__("远程窗口的原有样式尚未恢复。")
        self.attached = attached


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
        self.wait_process = _bind(kernel, "WaitForSingleObject", dword, wintypes.HANDLE, dword)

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

    def title(self, handle: int) -> str:
        value = ctypes.create_unicode_buffer(2048)
        self.get_title(handle, value, len(value))
        return value.value

    def remote_windows(self, request: RemoteDesktopRequest) -> list[_NativeWindow]:
        allowed = {_image_key(path) for path in request.images}
        images = {}
        windows = []

        @self.enum_callback
        def visit(handle, _):
            title = self.title(handle)
            if not title.endswith(_REMOTE_SUFFIX):
                return True
            pid = wintypes.DWORD()
            thread = self.get_thread(handle, ctypes.byref(pid))
            if pid.value not in images:
                images[pid.value] = self._process_image(pid.value)
            if images[pid.value] in allowed:
                windows.append(_NativeWindow(handle, pid.value, thread, title))
            return True

        if not self.enum_windows(visit, 0):
            raise OSError("未能检查远程引擎窗口。")
        return windows

    def owns(self, window: _NativeWindow) -> bool:
        pid = wintypes.DWORD()
        return self.get_thread(window.handle, ctypes.byref(pid)) == window.thread and pid.value == window.pid

    def watch_owner(self, window: _NativeWindow):
        # Keep a real process handle: the URI launcher can hand off to an
        # existing GUI, and both its numeric PID and HWND can be recycled.
        handle = self.open_process(0x00100000, False, window.pid)  # SYNCHRONIZE only
        if handle and not self.owns(window):
            self.close_handle(handle)
            return None
        return handle

    def owner_exited(self, handle) -> bool:
        return self.wait_process(handle, 0) == 0  # WAIT_OBJECT_0

    def is_target(self, window: _NativeWindow, request: RemoteDesktopRequest, parent: int) -> bool:
        current = _NativeWindow(window.handle, window.pid, window.thread, self.title(window.handle))
        return (self.owns(window) and current.matches(request)
                and (self.get_parent(window.handle) or 0) == parent)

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
            try:
                self.detach(attached, rollback=True)
            except OSError:
                raise _AttachRollbackError(attached) from None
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

    def detach(self, attached: _AttachedWindow, *, rollback: bool = False) -> None:
        window = attached.window
        if not self.owns(window):
            return
        handle = window.handle
        in_host = self.get_parent(handle) == attached.parent
        if not in_host and not rollback:
            # RustDesk moved its window. It owns the new parent's styling.
            return
        # Preserve whether RustDesk intentionally hid the session on close.
        current_visibility = self.get_style(handle, _GWL_STYLE) & _WS_VISIBLE
        self._style(handle, _GWL_STYLE, (attached.style & ~_WS_VISIBLE) | current_visibility)
        self._style(handle, _GWL_EXSTYLE, attached.ex_style)
        if in_host:
            self._parent(handle, 0)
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
    session_result = Signal(str)
    view_ready = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setObjectName("embeddedRustDesk")
        self._native = _Win32() if sys.platform == "win32" else None
        self._request: RemoteDesktopRequest | None = None
        self._existing_windows: set[tuple[int, int, int]] = set()
        self._window: _NativeWindow | None = None
        self._owner_handle = None
        self._window_changed = False
        self._attached: _AttachedWindow | None = None
        self._launched_at = 0.0
        self._close_requested_at: float | None = None
        self._close_attempted = False
        self._problem = ""
        self._timer = QTimer(self)
        self._timer.setInterval(125)
        self._timer.timeout.connect(self._poll)
        if app := QApplication.instance():
            app.aboutToQuit.connect(self._shutdown)

    def is_active(self) -> bool:
        return self._request is not None

    def start(self, remote: RemoteDesktop, peer_id: str, *, code: str | None = None) -> None:
        if self._native is None:
            raise ValueError("远程画面嵌入适用于 Windows。")
        if self.is_active():
            raise ValueError("请先结束当前远程会话。")
        request = remote.session_request(peer_id) if code is None else remote.session_request(peer_id, code=code)
        existing = self._native.remote_windows(request)
        if any(self._native.is_visible(window.handle) for window in existing):
            raise ValueError("远程引擎已有独立会话，请先结束原有会话。")
        _prepare_fixed_view(request)
        remote.start_session(request)
        self._existing_windows = {window.key for window in existing}
        self._request = request
        self._launched_at = monotonic()
        self._timer.start(125)
        self.session_changed.emit(True)
        self.status_changed.emit("正在打开远程会话，请等待对方确认请求。")

    def close_session(self) -> None:
        if not self.is_active() or (self._close_requested_at is not None and not self._problem):
            return
        self._problem = ""
        self._close_attempted = False
        self._close_requested_at = monotonic()
        self.status_changed.emit("正在断开，等待远程引擎确认。")
        if self._window is not None:
            self._post_close()

    def _post_close(self) -> None:
        self._close_attempted = True
        parent = self._attached.parent if self._attached else 0
        if self._owner_handle and not self._native.is_target(self._window, self._request, parent):
            self._window_changed = True
        if self._window_changed or not self._owner_handle or not self._native.is_visible(self._window.handle):
            self._stall("当前会话窗口已变化。请在 RustDesk 中查看并结束对应会话。")
        elif not self._native.close(self._window):
            self._stall("断开请求未送达。请重试，或在 RustDesk 中结束对应会话。")
        else:
            self._problem = ""
            self._close_requested_at = monotonic()
            self.status_changed.emit("断开请求已送达，等待远程引擎确认。")

    def _stall(self, message: str) -> None:
        if self._problem != message:
            self._problem = message
            self.status_changed.emit(message)
            self.close_stalled.emit()
        self._timer.setInterval(500)

    def _release(self) -> None:
        self._timer.stop()
        if self._owner_handle:
            self._native.close_handle(self._owner_handle)
        self._owner_handle = None
        self._window_changed = False
        self._window = None
        self._attached = None
        self._request = None
        self._existing_windows.clear()
        self._close_requested_at = None
        self._close_attempted = False
        self._problem = ""
        self.view_ready.emit(False)

    def _finish(self, message: str) -> None:
        self._release()
        self.status_changed.emit(message)
        self.session_changed.emit(False)
        self.session_result.emit(message)

    def handoff(self) -> None:
        if not self.is_active():
            return
        if self._owner_handle and self._native.owner_exited(self._owner_handle):
            self._finish("远程会话已断开。")
            return
        if self._attached:
            try:
                self._native.detach(self._attached)
            except OSError:
                self._stall("窗口还在工具箱内。请在会话画面内断开，再重试。")
                return
        # A deliberate handoff is distinct from confirmation, including when
        # the engine may still be opening a delayed window.
        self.close_stalled.emit()
        self._finish("工具箱已停止跟踪。连接状态请在 RustDesk 中确认。")

    def _poll(self) -> None:
        if self._request is None:
            return
        if self._owner_handle and self._native.owner_exited(self._owner_handle):
            self._finish("远程会话已断开。")
            return
        if self._attached and not self._native.is_target(self._window, self._request, self._attached.parent):
            # A Flutter window can switch tabs or be reparented. Once it has
            # belonged to another view, closing it could close other tabs.
            self._window_changed = True
        if (self._attached and not self._native.is_visible(self._window.handle)
                and self._native.is_target(self._window, self._request, self._attached.parent)):
            # Restore a hidden Flutter subwindow so RustDesk can tear down its
            # own window hierarchy. Keep the owner handle and keep waiting.
            try:
                self._native.detach(self._attached)
            except OSError:
                self._stall("远程窗口正在恢复。请查看 RustDesk 中的会话。")
            else:
                self._attached = None
                self.view_ready.emit(False)
                if self._close_requested_at is None:
                    self._stall("会话画面已隐藏。工具箱正在等待引擎确认断开。")
        if self._window is None:
            try:
                candidates = [window for window in self._native.remote_windows(self._request)
                              if window.key not in self._existing_windows and window.matches(self._request)
                              and self._native.is_visible(window.handle)]
            except OSError:
                self._stall("暂时未能查看远程引擎窗口。工具箱将继续检查。")
                return
            if len(candidates) > 1:
                self._existing_windows.update(window.key for window in candidates)
                self._stall("发现多个对应的窗口。请在 RustDesk 中选择并结束此次会话。")
                return
            if not candidates:
                if ((self._close_requested_at is not None and monotonic() - self._close_requested_at >= _CLOSE_TIMEOUT)
                        or monotonic() - self._launched_at >= _WINDOW_TIMEOUT):
                    self._stall("尚未确认对应的会话窗口。工具箱将继续等待，请同时查看 RustDesk。")
                return
            window = self._window = candidates[0]
            self._owner_handle = self._native.watch_owner(window)
            if not self._owner_handle:
                self._stall("未能跟踪远程引擎。请在 RustDesk 中查看并结束此次会话。")
                return
            if self._close_requested_at is not None:
                self._post_close()
                return
            if not self._native.is_target(window, self._request, 0):
                self._stall("会话窗口已移动。请在 RustDesk 中查看并结束对应会话。")
                return
            try:
                self._attached = self._native.attach(window, int(self.winId()))
            except OSError as error:
                if isinstance(error, _AttachRollbackError):
                    self._attached = error.attached
                self.close_session()
                if not self._problem:
                    self.status_changed.emit("画面未能嵌入，正在等待远程引擎确认断开。")
                return
            self._problem = ""
            self.view_ready.emit(True)
            self.status_changed.emit("OminiDesk 会话画面已打开。连接状态和批准请求显示在画面中。")
        elif self._close_requested_at is not None:
            if not self._close_attempted:
                self._post_close()
            elif not self._problem and monotonic() - self._close_requested_at >= _CLOSE_TIMEOUT:
                self._stall("尚未确认断开。请查看会话内的提示，或在 RustDesk 中结束对应会话后重试。")
        elif self._attached:
            if not self._window_changed and self._native.is_visible(self._window.handle):
                self._native.resize(self._attached)
            else:
                self._stall("会话画面已隐藏或移动。工具箱正在等待引擎确认断开。")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if (self._attached and not self._window_changed
                and self._native.is_target(self._window, self._request, self._attached.parent)):
            self._native.resize(self._attached)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if (self._attached and not self._window_changed
                and self._native.is_target(self._window, self._request, self._attached.parent)):
            self._native.focus(self._attached.window)

    def _shutdown(self) -> None:
        if self.is_active():
            self.close_session()
            self.close_stalled.emit()
            # aboutToQuit also runs during externally forced Qt shutdown. A
            # timer cannot confirm anything once the event loop has stopped.
            if self._attached:
                try:
                    self._native.detach(self._attached)
                except OSError:
                    pass
            self._release()


class RemoteDesktopViewport(QScrollArea):
    """Resize RustDesk's adaptive canvas and clip it at a fixed viewport."""

    zoom_changed = Signal(int)
    minimum_zoom = 50
    maximum_zoom = 200
    zoom_step = 25

    def __init__(self, host: EmbeddedRemoteDesktop, parent=None):
        super().__init__(parent)
        self.zoom = 100
        self.setObjectName("remoteDesktopViewport")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setWidget(host)

    def set_zoom(self, percent: int) -> None:
        level = max(self.minimum_zoom, min(self.maximum_zoom, percent))
        if level == self.zoom:
            return
        self.zoom = level
        self._resize_host()
        self.zoom_changed.emit(level)

    def zoom_in(self) -> None:
        self.set_zoom(self.zoom + self.zoom_step)

    def zoom_out(self) -> None:
        self.set_zoom(self.zoom - self.zoom_step)

    def fit(self) -> None:
        self.set_zoom(100)

    def _resize_host(self) -> None:
        host = self.widget()
        if host is None:
            return
        bars = self.horizontalScrollBar(), self.verticalScrollBar()
        # Keep the centre of the current view stationary as scale changes.
        centers = [((bar.value() + bar.pageStep() / 2) / (bar.maximum() + bar.pageStep()))
                   if bar.maximum() and bar.pageStep() else 0.5 for bar in bars]
        size = self.maximumViewportSize()
        host.setFixedSize(max(1, round(size.width() * self.zoom / 100)),
                          max(1, round(size.height() * self.zoom / 100)))
        for bar, center in zip(bars, centers):
            bar.setValue(round(center * (bar.maximum() + bar.pageStep()) - bar.pageStep() / 2))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_host()
