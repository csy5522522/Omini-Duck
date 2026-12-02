"""Official release metadata, archive verification, and engine activation checks."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import ai_assistants as core
from cli_proxy_engine import EngineRelease


def _engine_archive(machine=0x8664) -> tuple[bytes, bytes]:
    executable = bytearray(512)
    executable[:2] = b"MZ"
    struct.pack_into("<I", executable, 60, 64)
    executable[64:68] = b"PE\x00\x00"
    struct.pack_into("<HHIIIHHH", executable, 68, machine, 1, 0, 0, 0, 0xF0, 2, 0x20B)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("cli-proxy-api.exe", executable)
        archive.writestr("LICENSE", "Fixture license")
    return buffer.getvalue(), bytes(executable)


class _Response:
    def __init__(self, body=b"", status=200, location=None):
        self.body = body
        self.status_code = status
        self.headers = {"Location": location} if location is not None else {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def iter_content(self, chunk_size):
        for start in range(0, len(self.body), chunk_size):
            yield self.body[start:start + chunk_size]


class CliProxyEngineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="omini-cli-proxy-engine-")
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name) / "workspace"
        self.resources = Path(temporary.name) / "resources"
        resources = patch.object(core, "RESOURCE_ROOT", self.resources)
        resources.start()
        self.addCleanup(resources.stop)
        self.archive, self.executable = _engine_archive()
        self.release = EngineRelease("8.1.11", len(self.archive), hashlib.sha256(self.archive).hexdigest())
        self.old_engine = self._write_local_engine(self.workspace / "bin", "8.0.35")

    def _write_local_engine(self, directory, version):
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "cli-proxy-api.exe"
        path.write_bytes(b"legacy fixture engine")
        (directory / "CLIProxyAPI-release.txt").write_text(f"CLIProxyAPI v{version}\n", encoding="utf-8")
        return path

    def _metadata(self):
        return {"tag_name": f"v{self.release.version}", "draft": False, "prerelease": False, "assets": [{
            "name": self.release.archive_name, "size": self.release.size, "digest": f"sha256:{self.release.sha256}",
            "browser_download_url": self.release.archive_url,
        }]}

    def test_checks_latest_official_asset_and_skips_equal_or_older_version(self):
        body = json.dumps(self._metadata()).encode()
        with patch("cli_proxy_engine.requests.Session.get", return_value=_Response(body)) as get:
            self.assertEqual(core.check_engine_update(self.workspace), self.release)
            self.assertEqual(get.call_args.args[0], "https://api.github.com/repos/router-for-me/CLIProxyAPI/releases/latest")
            self.assertFalse(get.call_args.kwargs["allow_redirects"])

            for installed in ("8.1.11", "8.2.0"):
                with self.subTest(installed=installed):
                    self._write_local_engine(self.resources / "tools", installed)
                    self.assertIsNone(core.check_engine_update(self.workspace))
                    self.assertEqual(core.engine_version(self.workspace), installed)

    def test_rejects_incomplete_or_modified_release_metadata(self):
        for field, change in (
            ("name", "other_windows_arm64.zip"),
            ("digest", None),
            ("size", 0),
            ("browser_download_url", "https://example.test/engine.zip"),
        ):
            with self.subTest(field=field):
                metadata = self._metadata()
                metadata["assets"][0][field] = change
                with patch("cli_proxy_engine.requests.Session.get", return_value=_Response(json.dumps(metadata).encode())):
                    with self.assertRaises(ValueError):
                        core.check_engine_update(self.workspace)

    def test_verified_install_becomes_the_next_launch_without_overwriting_old_engine(self):
        location = "https://release-assets.githubusercontent.com/fixture/engine.zip"
        with patch("cli_proxy_engine.requests.Session.get", side_effect=[
            _Response(status=302, location=location), _Response(self.archive),
        ]) as get:
            path = core.install_engine_update(self.workspace, self.release)
        self.assertEqual([call.args[0] for call in get.call_args_list], [self.release.archive_url, location])
        self.assertEqual(path, self.workspace / "bin" / "engine-versions" / self.release.version / "cli-proxy-api.exe")
        self.assertEqual(path.read_bytes(), self.executable)
        self.assertIn(self.release.sha256, (path.parent / "CLIProxyAPI-release.txt").read_text(encoding="utf-8"))
        self.assertTrue(self.old_engine.is_file())
        self.assertEqual(core.engine_path(self.workspace), path)
        self.assertEqual(core.engine_version(self.workspace), self.release.version)
        with patch("cli_proxy_engine.requests.Session.get") as get:
            self.assertEqual(core.install_engine_update(self.workspace, self.release), path)
        get.assert_not_called()

    def test_bad_digest_wrong_architecture_and_untrusted_redirect_leave_old_engine_selected(self):
        wrong_architecture, _ = _engine_archive(0x014C)
        mismatched = bytes([self.archive[0] ^ 1]) + self.archive[1:]
        for response, release, message in (
            (_Response(mismatched), self.release, "SHA-256"),
            (_Response(wrong_architecture), EngineRelease(self.release.version, len(wrong_architecture),
             hashlib.sha256(wrong_architecture).hexdigest()), "Windows x64"),
            (_Response(status=302, location="https://example.test/engine.zip"), self.release, "跳转"),
        ):
            with self.subTest(message=message), patch("cli_proxy_engine.requests.Session.get", return_value=response):
                with self.assertRaisesRegex(ValueError, message):
                    core.install_engine_update(self.workspace, release)
            self.assertEqual(core.engine_path(self.workspace), self.old_engine)
            self.assertEqual(list((self.workspace / "bin" / "engine-versions").iterdir()), [])

    def test_failed_activation_and_stale_release_protect_the_selected_engine(self):
        with patch("cli_proxy_engine.requests.Session.get", return_value=_Response(self.archive)), \
                patch.object(Path, "rename", side_effect=PermissionError("fixture publish denied")):
            with self.assertRaises(PermissionError):
                core.install_engine_update(self.workspace, self.release)
        self.assertEqual(core.engine_path(self.workspace), self.old_engine)

        bundled = self._write_local_engine(self.resources / "tools", "8.2.0")
        with patch("cli_proxy_engine.requests.Session.get") as get:
            with self.assertRaisesRegex(ValueError, "更新"):
                core.install_engine_update(self.workspace, self.release)
        get.assert_not_called()
        self.assertEqual(core.engine_path(self.workspace), bundled)

    def test_cancellation_after_the_download_starts_keeps_the_old_engine(self):
        cancelled = False

        def request_cancellation(_message):
            nonlocal cancelled
            cancelled = True

        with patch("cli_proxy_engine.requests.Session.get", return_value=_Response(self.archive)):
            with self.assertRaisesRegex(ValueError, "取消"):
                core.install_engine_update(
                    self.workspace, self.release, progress=request_cancellation, cancelled=lambda: cancelled,
                )
        self.assertEqual(core.engine_path(self.workspace), self.old_engine)
        self.assertEqual(list((self.workspace / "bin" / "engine-versions").iterdir()), [])
