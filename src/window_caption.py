"""Match a native Windows title bar to the desktop app palette."""
import ctypes
from ctypes import wintypes
import sys

from PySide6.QtGui import QColor, QGuiApplication


_DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY = 19
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_BORDER_COLOR = 34
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36
_WINDOWS_10_DARK_FRAME = 17763
_WINDOWS_11 = 22000


def _colorref(value: str):
    color = QColor(value)
    if not color.isValid():
        return None
    return wintypes.DWORD(color.red() | (color.green() << 8) | (color.blue() << 16))


def apply_window_caption(window, *, dark: bool, surface: str, foreground: str) -> None:
    """Apply colors to an existing HWND without replacing its system frame."""
    if sys.platform != "win32" or QGuiApplication.platformName() != "windows":
        return
    build = sys.getwindowsversion().build
    handle = window.windowHandle()
    if build < _WINDOWS_10_DARK_FRAME or handle is None:
        return
    hwnd = int(handle.winId())
    if not hwnd:
        return

    try:
        set_attribute = ctypes.windll.dwmapi.DwmSetWindowAttribute
    except (AttributeError, OSError):
        return
    set_attribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
    set_attribute.restype = ctypes.c_long

    def apply(attribute, value):
        return set_attribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))

    dark_mode = wintypes.BOOL(dark)
    if apply(_DWMWA_USE_IMMERSIVE_DARK_MODE, dark_mode) < 0 and build < _WINDOWS_11:
        apply(_DWMWA_USE_IMMERSIVE_DARK_MODE_LEGACY, dark_mode)
    if build < _WINDOWS_11:
        return

    caption_color = _colorref(surface)
    text_color = _colorref(foreground)
    if caption_color is not None:
        apply(_DWMWA_CAPTION_COLOR, caption_color)
        apply(_DWMWA_BORDER_COLOR, caption_color)
    if text_color is not None:
        apply(_DWMWA_TEXT_COLOR, text_color)
