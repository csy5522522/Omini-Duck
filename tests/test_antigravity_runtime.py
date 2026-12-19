"""Offline integrity checks for the bundled Windows manager."""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import antigravity_runtime as runtime


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "工具箱 含空格"
        self.component = self.root / "tools" / "antigravity"
        self.dist = self.component / "dist"
        self.dist.mkdir(parents=True)
        self.html = self.dist / "index.html"
        self.html.write_bytes(b'<script src="./main.js"></script>')
        self.script = self.dist / "main.js"
        self.script.write_bytes(b"console.info('ok')")
        self.server = self.component / "antigravity-server.exe"
        self.loader = self.component / "WebView2Loader.dll"
        self.server.write_bytes(b"server")
        self.loader.write_bytes(b"loader")
        self.enterContext(patch.multiple(
            runtime,
            _SERVER_SHA256=hashlib.sha256(b"server").hexdigest(),
            _LOADER_SHA256=hashlib.sha256(b"loader").hexdigest(),
            _WEB_SHA256=runtime.web_digest(self.dist),
        ))

    def test_verified_assets_are_used_directly_without_download_or_extraction(self):
        with patch("requests.Session.request", side_effect=AssertionError), patch("subprocess.Popen") as launch:
            bundle = runtime.verify_bundle(self.root)
        launch.assert_not_called()
        self.assertEqual(bundle, runtime.ManagerBundle(self.server, self.loader, self.dist))
        self.assertEqual(set(self.component.iterdir()), {self.dist, self.server, self.loader})

    def test_missing_or_modified_assets_block_start_and_are_never_replaced(self):
        for path in (self.server, self.loader, self.html, self.script):
            with self.subTest(asset=path.name):
                original = path.read_bytes()
                path.unlink()
                with self.assertRaisesRegex(RuntimeError, "完整安装包"):
                    runtime.verify_bundle(self.root)
                self.assertFalse(path.exists())
                path.write_bytes(b"corrupt")
                with self.assertRaisesRegex(RuntimeError, "校验"):
                    runtime.verify_bundle(self.root)
                self.assertEqual(path.read_bytes(), b"corrupt")
                path.write_bytes(original)

    def test_added_or_renamed_script_is_rejected(self):
        extra = self.dist / "extra.js"
        self.script.rename(extra)
        with self.assertRaisesRegex(RuntimeError, "校验"):
            runtime.verify_bundle(self.root)
        self.script.write_bytes(extra.read_bytes())
        with self.assertRaisesRegex(RuntimeError, "校验"):
            runtime.verify_bundle(self.root)

    def test_frozen_build_loads_from_installation_not_working_directory(self):
        with patch.object(runtime.sys, "frozen", True, create=True), \
                patch.object(runtime.sys, "executable", str(self.root / "Omini工具箱.exe")):
            self.assertEqual(runtime.verify_bundle().executable, self.server)


class ReleaseAssetsTests(unittest.TestCase):
    def test_checked_in_bundle_is_complete_and_has_no_external_manager(self):
        bundle = runtime.verify_bundle()
        self.assertFalse((bundle.executable.parent / "antigravity-tools.exe").exists())
        self.assertTrue((bundle.executable.parent / "LICENSE.txt").is_file())
        self.assertFalse(list(bundle.dist.rglob("*.map")))
