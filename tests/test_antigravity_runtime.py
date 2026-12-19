"""Offline coverage of the pinned Antigravity Tools runtime."""
from __future__ import annotations

import hashlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

import antigravity_runtime as runtime


def _response(data=b"", *, location="", status=200):
    response = requests.Response()
    response.raw = io.BytesIO(data)
    response.status_code = 302 if location else status
    if location:
        response.headers["Location"] = location
    return response


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="omini-antigravity-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "含空格 目录"
        self.exe = runtime.runtime_path(self.root)
        self.package = b"official package"
        self.files = {name: name.encode() for name in runtime._FILES}
        self.enterContext(patch.multiple(
            runtime,
            DOWNLOAD_SIZE=len(self.package),
            _MSI_SHA256=hashlib.sha256(self.package).hexdigest(),
            _FILES={name: hashlib.sha256(data).hexdigest() for name, data in self.files.items()},
        ))
        self.get = self.enterContext(patch.object(requests.Session, "get", return_value=_response(self.package)))
        self.extract = self.enterContext(patch.object(runtime, "_extract", side_effect=self._unpack))
        self.messages = []

    def _unpack(self, package, destination):
        self.assertEqual(package.read_bytes(), self.package)
        destination.mkdir()
        for name, content in self.files.items():
            (destination / name).write_bytes(content)
        return destination

    def _ensure(self, cancelled=lambda: False):
        return runtime.ensure_runtime(self.root, self.messages.append, cancelled)

    def test_download_then_offline_cache_and_corrupt_loader_repair(self):
        location = "https://release-assets.githubusercontent.com/test.msi"
        self.get.side_effect = [_response(location=location), _response(self.package), _response(self.package)]
        self.assertFalse(self.root.exists())
        self.assertEqual(self._ensure(), self.exe)
        self.assertEqual(self.exe.read_bytes(), self.files[self.exe.name])
        self.assertEqual([call.args[0] for call in self.get.call_args_list], [runtime._URL, location])
        self.assertFalse(self.get.call_args.kwargs["allow_redirects"])
        self.assertTrue(any(message.endswith("100%") for message in self.messages))
        self.assertEqual(self._ensure(), self.exe)
        self.assertEqual(self.get.call_count, 2)
        loader = self.exe.parent / "WebView2Loader.dll"
        loader.write_bytes(b"modified")
        self.assertEqual(self._ensure(), self.exe)
        self.assertEqual(loader.read_bytes(), self.files[loader.name])
        self.assertEqual(self.get.call_count, 3)
        self.assertEqual(list(self.exe.parent.parent.iterdir()), [self.exe.parent])

    def test_invalid_download_never_runs_installer(self):
        for response, message in (
            (_response(location="https://example.org/other.msi"), "跳转"),
            (_response(status=403), "403"),
            (_response(self.package + b"x"), "超过"),
            (_response(self.package[:-1]), "SHA-256"),
            (_response(self.package.upper()), "SHA-256"),
        ):
            with self.subTest(message=message):
                self.get.return_value = response
                with self.assertRaisesRegex(RuntimeError, message):
                    self._ensure()
                self.extract.assert_not_called()
                self.assertEqual(list(self.exe.parent.parent.iterdir()), [])

    def test_cancelled_download_cleans_staging_and_preserves_old_version(self):
        old = self.exe.parent.parent / "5.0.6" / self.exe.name
        old.parent.mkdir(parents=True)
        old.write_bytes(b"previous release")
        with self.assertRaisesRegex(RuntimeError, "取消"):
            self._ensure(lambda: any(item.endswith("%") for item in self.messages))
        self.extract.assert_not_called()
        self.assertEqual(old.read_bytes(), b"previous release")
        self.assertEqual(list(old.parent.parent.iterdir()), [old.parent])

    def test_unverified_extraction_never_replaces_existing_files(self):
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"old cache")
        del self.files["antigravity-server.exe"]
        with self.assertRaisesRegex(RuntimeError, "校验"):
            self._ensure()
        self.assertEqual(self.exe.read_bytes(), b"old cache")

    def test_unexpected_dll_is_kept_outside_the_active_cache(self):
        self.exe.parent.mkdir(parents=True)
        for name, content in self.files.items():
            (self.exe.parent / name).write_bytes(content)
        extra = self.exe.parent / "extra.dll"
        extra.write_bytes(b"unknown")
        self.assertEqual(self._ensure(), self.exe)
        self.assertFalse(extra.exists())
        saved = list(self.exe.parent.parent.glob("*.previous/extra.dll"))
        self.assertEqual([path.read_bytes() for path in saved], [b"unknown"])

    def test_concurrent_downloads_do_not_share_staging(self):
        self.exe.parent.parent.mkdir(parents=True)
        lock = runtime.QLockFile(str(self.exe.parent.parent / ".prepare.lock"))
        self.assertTrue(lock.tryLock(0))
        self.addCleanup(lock.unlock)
        with self.assertRaisesRegex(RuntimeError, "另一个窗口"):
            self._ensure()
        self.get.assert_not_called()

    def test_failed_publish_rolls_back_existing_cache(self):
        self.exe.parent.mkdir(parents=True)
        self.exe.write_bytes(b"old cache")
        rename = Path.rename

        def fail_publish(source, destination):
            if source.name == "image":
                raise PermissionError("in use")
            return rename(source, destination)

        with patch.object(Path, "rename", new=fail_publish), self.assertRaises(PermissionError):
            self._ensure()
        self.assertEqual(self.exe.read_bytes(), b"old cache")
        self.assertEqual(list(self.exe.parent.parent.iterdir()), [self.exe.parent])


class WindowsExtractionTests(unittest.TestCase):
    @unittest.skipUnless(runtime.sys.platform == "win32", "Windows Installer only")
    def test_extract_only_with_spaces_and_report_windows_error(self):
        package = Path("test folder/package.msi")
        output = Path("test folder/output")
        with patch.object(subprocess, "run") as run:
            run.return_value.returncode = 1618
            with self.assertRaisesRegex(RuntimeError, "1618"):
                runtime._extract(package, output)
            command = run.call_args.args[0]
            self.assertIn(f'/a "{package}" /qn /norestart TARGETDIR="{output}"', command)
            self.assertEqual(run.call_args.kwargs["executable"].name, "msiexec.exe")
            self.assertEqual(run.call_args.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
