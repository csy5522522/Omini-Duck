"""Host the private, loopback-only Antigravity console in a native Qt child window."""

from __future__ import annotations

import ctypes as ct
import json
import re
import sys
import uuid
from contextlib import contextmanager, suppress
from ctypes import wintypes as wt
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QWidget

# The COM interfaces and vtable slots below are from the Windows WebView2 SDK.
# Only the loader DLL and the installed Edge WebView2 Runtime are needed at run time.
_P = ct.c_void_p
_WSTR = ct.c_wchar_p
_ABI = getattr(ct, "WINFUNCTYPE", ct.CFUNCTYPE)
_IUNKNOWN = uuid.UUID("00000000-0000-0000-c000-000000000046").bytes_le
_ENVIRONMENT10 = "ee0eb9df-6f12-46ce-b53f-3f47b9c928e0"
_WEBVIEW18 = "7a626017-28be-49b2-b865-3ba2b3522d90"
_ENV_READY = "4e8a3389-c9d8-4bd2-b6b5-124fee6cc14d"
_CONTROLLER_READY = "6c4819f3-c9b7-4260-8127-c9f5bde7f68c"
_SCRIPT_READY = "b99369f3-9b11-47b5-bc6f-8e7895fcea17"
_NAVIGATING = "9adbe429-f36d-432b-9ddc-f8881fbd76e3"
_CONTENT_LOADING = "364471e7-f2be-4910-bdba-d72077d51c4b"
_NAVIGATED = "d33a35bf-1c49-4f98-93ab-006e0533fe1c"
_WEB_MESSAGE = "57213f19-00e6-49fa-8e07-898ea01ecbd2"
_NEW_WINDOW = "d4c185fe-c81c-4989-97af-2d3fa7ab5651"
_WEB_RESOURCE = "ab00b74c-15f1-4646-80e8-e76341d25d71"
_EXTERNAL_SCHEME = "74f712e0-8165-43a9-a13f-0cce597e75df"
_PROCESS_FAILED = "79e0aea4-990b-42d9-aa1d-0fcc2e5bc7f1"
_UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE)
_TARGETS = ("classic", "ide", "agy", "acp")
_CLIENT_FIELDS = {f"{target}_{field}" for target in _TARGETS for field in ("account_id", "email")}


def _account_request(raw: str) -> dict | None:
    if len(raw) > 512:
        return None
    try:
        message = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(message, dict):
        return None
    request_id = message.get("requestId")
    if not isinstance(request_id, str) or not _UUID.fullmatch(request_id):
        return None
    if message.get("kind") == "status" and message.keys() == {"kind", "requestId"}:
        return message
    if (message.get("kind") == "switch"
            and message.keys() == {"kind", "requestId", "accountId", "targetIde"}
            and message["targetIde"] in _TARGETS
            and isinstance(message["accountId"], str) and _UUID.fullmatch(message["accountId"])):
        return message
    return None


def _origin(url: str) -> str:
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})(?:/[^\\\x00-\x20]*)?", url)
    if not match or int(match[1]) > 65535:
        raise ValueError("需要本机管理服务地址。")
    return "http://127.0.0.1" + ("" if match[1] == "80" else ":" + match[1])


def _check(hr):
    if hr < 0:
        raise OSError(f"WebView2 HRESULT 0x{hr & 0xffffffff:08X}")


def _call(obj, index, types=(), *args):
    table = ct.cast(obj, ct.POINTER(ct.POINTER(_P))).contents
    method = _ABI(ct.c_long, _P, *types)(table[index])
    _check(method(obj, *args))


def _get(obj, index, kind=_P):
    value = kind()
    _call(obj, index, (ct.POINTER(kind),), ct.byref(value))
    return value.value


def _text(obj, index):
    value = _get(obj, index)
    if not value:
        return ""
    try:
        return ct.wstring_at(value)
    finally:
        ct.windll.ole32.CoTaskMemFree(_P(value))


def _query(obj, iid):
    result = _P()
    _call(obj, 0, (_P, _P), uuid.UUID(iid).bytes_le, ct.byref(result))
    return result.value


# Each callback has IUnknown's three methods plus Invoke. Keep its storage
# alive until the runtime releases it, including after a cancelled async open.
_handlers = {}


@_ABI(ct.c_ulong, _P)
def _add_ref(this):
    handler = _handlers[this]
    handler.refs += 1
    return handler.refs


@_ABI(ct.c_ulong, _P)
def _release(this):
    handler = _handlers[this]
    handler.refs -= 1
    if not handler.refs:
        del _handlers[this]
    return handler.refs


@_ABI(ct.c_long, _P, _P, ct.POINTER(_P))
def _query_interface(this, iid, out):
    if ct.string_at(iid, 16) not in (_IUNKNOWN, _handlers[this].iid):
        out[0] = None
        return -2147467262  # E_NOINTERFACE
    _add_ref(this)
    out[0] = this
    return 0


def _callback_table(first_arg):
    @_ABI(ct.c_long, _P, first_arg, _P)
    def invoke(this, sender_or_hr, value):
        _handlers[this].callback(sender_or_hr, value)
        return 0

    return (_P * 4)(*(ct.cast(method, _P) for method in (_query_interface, _add_ref, _release, invoke)))


_event_table = _callback_table(_P)  # Invoke(sender, event_args)
_completion_table = _callback_table(ct.c_long)  # Invoke(HRESULT, result)


@contextmanager
def _handler(iid, callback, *, completion=False):
    slot = _P(ct.addressof(_completion_table if completion else _event_table))
    slot.iid = uuid.UUID(iid).bytes_le
    slot.callback = callback
    slot.refs = 1
    address = ct.addressof(slot)
    _handlers[address] = slot
    try:
        yield address
    finally:
        _release(address)


class ManagerWebView(QWidget):
    ready = Signal()
    failed = Signal(str)
    external_requested = Signal(str)
    account_requested = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self._controller = self._web = self._extended = self._blocked_response = None
        self._events = []
        self._generation = 0
        self._dark = False
        self._loaded = False
        self._account_page = False
        self._pending_accounts = {}
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.timeout.connect(lambda: self._fail("管理页面加载超时。"))
        QApplication.instance().aboutToQuit.connect(self.shutdown)

    def _later(self, callback):
        # WebView2 callbacks must return before a slot can open a dialog or close the controller.
        current = self._generation
        QTimer.singleShot(0, self, lambda: callback() if current == self._generation else None)

    def _callback(self, iid, action, *, completion=False):
        current = self._generation

        def invoke(first, second):
            if current != self._generation:
                return
            try:
                if completion:
                    _check(first)
                    if not second:
                        raise OSError("WebView2 returned no result")
                action(second)
            except (OSError, ValueError, RuntimeError, TypeError):
                self._later(lambda: self._fail("管理页面初始化失败，请检查 WebView2 运行时和本地服务。"))

        return _handler(iid, invoke, completion=completion)

    def open(self, url: str, loader: Path, user_data: Path, password: str):
        self.shutdown()
        if sys.platform != "win32" or QApplication.platformName() != "windows":
            self._fail("管理页面需要 Windows 和 Microsoft Edge WebView2 运行时。")
            return
        try:
            self._origin = _origin(url)
            self._url = url
            self._password = password
            self._hwnd = int(self.winId())
            user_data.mkdir(parents=True, exist_ok=True)
            self._loader = ct.WinDLL(str(loader.resolve(strict=True)))
            create = self._loader.CreateCoreWebView2EnvironmentWithOptions
            create.argtypes = (_WSTR, _WSTR, _P, _P)
            create.restype = ct.c_long
            self._timeout.start(30000)
            with self._callback(_ENV_READY, self._environment, completion=True) as callback:
                _check(create(None, str(user_data.resolve()), None, callback))
        except (AttributeError, OSError, ValueError):
            self._fail("本地管理页面加载失败，请检查地址和 Microsoft Edge WebView2 运行时。")

    def _environment(self, environment):
        response = _P()
        _call(environment, 4, (_P, ct.c_int, _WSTR, _WSTR, _P),
              None, 403, "Forbidden", "Cache-Control: no-store", ct.byref(response))
        self._blocked_response = response.value
        env = _query(environment, _ENVIRONMENT10)
        try:
            options = _get(env, 20)  # CreateCoreWebView2ControllerOptions
            try:
                _call(options, 6, (wt.BOOL,), True)  # IsInPrivateModeEnabled
                with self._callback(_CONTROLLER_READY, self._created, completion=True) as callback:
                    _call(env, 21, (_P, _P, _P), self._hwnd, options, callback)
            finally:
                _call(options, 2)
        finally:
            _call(env, 2)

    def _listen(self, obj, index, iid, action):
        token = ct.c_int64()
        with self._callback(iid, action) as callback:
            _call(obj, index, (_P, _P), callback, ct.byref(token))
        self._events.append((obj, index + 1, token))

    def _created(self, controller):
        _call(controller, 1)  # retain the borrowed controller until shutdown
        self._controller = controller
        self._web = _get(controller, 25)
        self._extended = _query(self._web, _WEBVIEW18)
        settings = _get(self._web, 3)
        try:
            _call(settings, 6, (wt.BOOL,), True)  # Web messages, top-level handler only
            # No status bar, DevTools, default menus, host objects or error pages.
            for setter in (10, 12, 14, 16, 20):
                _call(settings, setter, (wt.BOOL,), False)
        finally:
            _call(settings, 2)
        self._listen(self._web, 7, _NAVIGATING, self._starting)
        self._listen(self._web, 9, _CONTENT_LOADING, self._content_loading)
        self._listen(self._web, 15, _NAVIGATED, self._completed)
        self._listen(self._web, 34, _WEB_MESSAGE, self._account_message)
        self._listen(self._web, 44, _NEW_WINDOW, self._new_window)
        # NavigationStarting can race the browser's speculative HTTP request.
        # Intercept document requests as well, before any other origin sees them.
        self._listen(self._web, 55, _WEB_RESOURCE, self._document)
        _call(self._web, 57, (_WSTR, ct.c_int), "*", 1)  # WEB_RESOURCE_CONTEXT_DOCUMENT
        self._listen(self._extended, 117, _EXTERNAL_SCHEME, lambda args: _call(args, 7, (wt.BOOL,), True))
        self._listen(self._web, 25, _PROCESS_FAILED, self._crashed)
        self._sync_view()
        script = self._guarded(
            f"sessionStorage.setItem('abv_admin_api_key', {json.dumps(self._password)});"
            f"sessionStorage.setItem('omini_theme', '{self._theme()}');"
        )
        self._password = ""
        with self._callback(_SCRIPT_READY, self._navigate, completion=True) as callback:
            _call(self._web, 27, (_WSTR, _P), script, callback)

    def _guarded(self, source):
        return f"if (window === window.top && location.origin === {json.dumps(self._origin)}) {{ {source} }}"

    def _navigate(self, script_id):
        self._script_id = ct.wstring_at(script_id)
        _call(self._web, 5, (_WSTR,), self._url)

    def _starting(self, args):
        _call(args, 8, (wt.BOOL,), True)  # cancel by default
        uri = _text(args, 3)
        if uri.startswith(self._origin + "/"):
            self._reset_account_messages()
            _call(args, 8, (wt.BOOL,), False)
        elif uri.startswith("https://") and _get(args, 4, wt.BOOL) and not _get(args, 5, wt.BOOL):
            self._later(lambda: self.external_requested.emit(uri))

    def _reset_account_messages(self):
        self._account_page = False
        self._pending_accounts.clear()

    def _manager_document(self, uri):
        # The embedded app uses hash routing. Same-origin API and OAuth pages
        # must never receive account replies or send native requests.
        return uri.partition("#")[0] == self._origin + "/"

    def _content_loading(self, args):
        # The dashboard can request its initial status before NavigationCompleted.
        self._account_page = not _get(args, 3, wt.BOOL) and self._manager_document(_text(self._web, 4))

    def _account_message(self, args):
        if (not self._account_page or len(self._pending_accounts) >= 16
                or not self._manager_document(_text(args, 3))
                or not self._manager_document(_text(self._web, 4))):
            return
        request = _account_request(_text(args, 4))
        if request is None or request["requestId"] in self._pending_accounts:
            return
        request_id = request["requestId"]
        self._pending_accounts[request_id] = request

        def dispatch():
            if self._pending_accounts.get(request_id) is request:
                self.account_requested.emit(request)

        self._later(dispatch)

    def send_account_result(self, payload: dict):
        if not self._account_page or payload.get("kind") != "omini-account-result":
            return
        clients = payload.get("activeClients", {})
        if (payload.keys() - {"kind", "requestId", "ok", "error", "activeClients"}
                or not isinstance(clients, dict) or clients.keys() - _CLIENT_FIELDS
                or any(value is not None and not isinstance(value, str) for value in clients.values())
                or not isinstance(payload.get("error", ""), str)
                or not isinstance(payload.get("ok"), bool)
                or not isinstance(payload.get("requestId"), str)
                or self._pending_accounts.pop(payload["requestId"], None) is None):
            return
        with suppress(OSError):
            if self._manager_document(_text(self._web, 4)):
                _call(self._web, 32, (_WSTR,), json.dumps(payload, allow_nan=False))

    def _document(self, args):
        request = _get(args, 3)
        try:
            if not _text(request, 3).startswith(self._origin + "/"):
                _call(args, 5, (_P,), self._blocked_response)
        finally:
            _call(request, 2)

    def _new_window(self, args):
        _call(args, 6, (wt.BOOL,), True)  # Handled, including scripted popups
        uri = _text(args, 3)
        if uri.startswith("https://") and _get(args, 8, wt.BOOL):
            self._later(lambda: self.external_requested.emit(uri))

    def _completed(self, args):
        if self._loaded:
            return
        if not _get(args, 3, wt.BOOL) or not _text(self._web, 4).startswith(self._origin + "/"):
            self._later(lambda: self._fail("本地管理服务未能打开页面。"))
            return
        _call(self._web, 28, (_WSTR,), self._script_id)
        self._loaded = True
        self._timeout.stop()
        self.set_theme(self._dark)
        self._later(self.ready.emit)

    def _crashed(self, args):
        if _get(args, 3, ct.c_int) in (0, 1):  # browser or main renderer exited
            self._later(lambda: self._fail("WebView2 已退出，请重新打开管理页面。"))

    def _theme(self):
        return "dark" if self._dark else "light"

    def set_theme(self, dark: bool):
        self._dark = dark
        if self._loaded:
            script = self._guarded(
                f"sessionStorage.setItem('omini_theme', '{self._theme()}');"
                "window.dispatchEvent(new Event('omini-theme'));"
            )
            with suppress(OSError):
                _call(self._web, 29, (_WSTR, _P), script, None)

    def _sync_view(self):
        if self._controller:
            rect = wt.RECT()
            if ct.windll.user32.GetClientRect(_P(self._hwnd), ct.byref(rect)):
                _call(self._controller, 6, (wt.RECT,), rect)
            _call(self._controller, 4, (wt.BOOL,), self.isVisible())

    def _sync_after_layout(self):
        # A hidden Qt stack page can still have the default 640x480 HWND
        # during showEvent. Read native pixels after the window is mapped.
        if self.isVisible():
            with suppress(OSError):
                self._sync_view()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        with suppress(OSError):
            self._sync_view()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if self._controller and event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason):
            with suppress(OSError):
                direction = 1 if event.reason() == Qt.FocusReason.TabFocusReason else 2
                _call(self._controller, 12, (ct.c_int,), direction)  # MoveFocus

    def showEvent(self, event):
        super().showEvent(event)
        with suppress(OSError):
            self._sync_view()
        QTimer.singleShot(0, self, self._sync_after_layout)

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._controller:
            with suppress(OSError):
                _call(self._controller, 4, (wt.BOOL,), False)

    def _fail(self, message):
        self.shutdown()
        self.failed.emit(message)

    def shutdown(self):
        self._generation += 1
        self._loaded = False
        self._reset_account_messages()
        self._password = ""
        self._timeout.stop()
        for obj, remove, token in self._events:
            with suppress(OSError):
                _call(obj, remove, (ct.c_int64,), token)
        self._events.clear()
        if self._controller:
            with suppress(OSError):
                _call(self._controller, 24)  # Close before releasing references
        for obj in (self._extended, self._web, self._controller, self._blocked_response):
            if obj:
                with suppress(OSError):
                    _call(obj, 2)
        self._controller = self._web = self._extended = self._blocked_response = None
