"""Windows DPAPI helpers for desktop data and older Omini workspaces."""
from __future__ import annotations

import base64
import ctypes
from functools import lru_cache
import sys


def protect_password(password: str) -> str:
    return _dpapi(password.encode("utf-8"), False)


def unprotect_password(blob: str) -> str:
    if not blob:
        return ""
    return _dpapi(base64.b64decode(blob, validate=True), True).decode("utf-8")


class _DataBlob(ctypes.Structure):
    # ctypes.POINTER caches by type identity for the life of the interpreter.
    # A new Structure class on every decrypt permanently retains each class.
    _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_ubyte))]


@lru_cache(maxsize=1)
def _dpapi_functions():
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    for fn in (crypt.CryptProtectData, crypt.CryptUnprotectData):
        fn.argtypes = [ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_DataBlob)]
        fn.restype = ctypes.c_int
    return crypt.CryptProtectData, crypt.CryptUnprotectData, kernel.LocalFree


def _dpapi(data: bytes, decrypt: bool):
    if sys.platform != "win32":
        raise RuntimeError("保存密码需要 Windows 本机加密服务。")

    buffer = ctypes.create_string_buffer(data)
    source = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = _DataBlob()
    protect, unprotect, free = _dpapi_functions()
    fn = unprotect if decrypt else protect
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise RuntimeError("Windows 密码加密服务失败，请重新输入密码。")
    try:
        value = ctypes.string_at(output.data, output.size)
        return value if decrypt else base64.b64encode(value).decode("ascii")
    finally:
        free(output.data)
