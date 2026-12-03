"""Exercise the delta format against real files, Windows paths and malformed ZIPs."""
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from delta_package import (APP_EXE, BaselineMismatch, DeltaError, build_delta, read_delta,
                           release_inventory, safe_path, stage_delta, verify_tree)


class DeltaPackageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.old, self.new, self.stage = (root / n for n in ("old", "new", "stage"))
        self.stage.mkdir()
        for folder in (self.old, self.new):
            (folder / "_internal").mkdir(parents=True)
            (folder / "README.md").write_bytes(b"keep")
            (folder / "customer.txt").write_bytes(b"personal")
        (self.old / APP_EXE).write_bytes(b"old")
        (self.new / APP_EXE).write_bytes(b"new")
        (self.old / "_internal/removed.pyd").write_bytes(b"removed")
        (self.new / "_internal/added.pyd").write_bytes(b"added")
        self.zip = root / "Omini-Toolbox-1.0.0-to-1.0.1-Delta.zip"
        self.manifest = build_delta(self.old, self.new, "1.0.0", "1.0.1", self.zip)

    def read(self, **kwargs):
        return read_delta(self.zip, "1.0.0", "1.0.1", **kwargs)

    def test_complete_manifest_and_minimal_payload(self):
        with zipfile.ZipFile(self.zip) as zipped:
            self.assertEqual(set(zipped.namelist()), {"manifest.json", "payload/" + APP_EXE, "payload/_internal/added.pyd"})
        self.assertEqual(self.manifest, self.read(verify_payload=True))
        self.assertEqual(self.manifest, stage_delta(self.zip, "1.0.0", "1.0.1", self.stage))
        self.assertEqual((self.stage / "_internal/added.pyd").read_bytes(), b"added")
        self.assertFalse((self.stage / "customer.txt").exists())
        self.assertEqual((self.old / "customer.txt").read_bytes(), b"personal")
        for folder, field in ((self.old, "before"), (self.new, "after")):
            verify_tree(folder, self.manifest, field)
        digest = hashlib.sha256(self.zip.read_bytes()).hexdigest()
        self.assertEqual(self.zip.with_suffix(".zip.sha256").read_text("ascii"), f"{digest}  {self.zip.name}\n")

    def test_untouched_managed_files_checked_and_existing_new_file_preserved(self):
        (self.old / "README.md").write_bytes(b"locally modified")
        with self.assertRaises(BaselineMismatch):
            verify_tree(self.old, self.manifest, "before")
        (self.old / "README.md").write_bytes(b"keep")
        (self.old / "_internal/added.pyd").write_bytes(b"existing local content")
        with self.assertRaises(BaselineMismatch):
            verify_tree(self.old, self.manifest, "before")
        self.assertEqual((self.old / "_internal/added.pyd").read_bytes(), b"existing local content")

    def rewrite(self, *, manifest=None, extra=None, payload=b"new"):
        with zipfile.ZipFile(self.zip, "w") as z:
            z.writestr("manifest.json", manifest if manifest is not None else json.dumps(self.manifest))
            z.writestr("payload/" + APP_EXE, payload)
            z.writestr("payload/_internal/added.pyd", b"added")
            if extra is not None:
                z.writestr(extra, b"content")

    def test_corruption_unlisted_files_and_symlink_members(self):
        self.rewrite(payload=b"substituted")
        with self.assertRaises(DeltaError):
            self.read(verify_payload=True)
        self.rewrite(extra="unlisted")
        with self.assertRaises(DeltaError):
            self.read()
        info = zipfile.ZipInfo("manifest.json.link")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.rewrite(extra=info)
        with self.assertRaises(DeltaError):
            self.read()
        self.rewrite()
        with patch("delta_package.MAX_MANIFEST", 25), self.assertRaises(DeltaError):
            self.read()

    def test_downgrade_duplicate_fields_case_collision_and_prefixes(self):
        with self.assertRaises(DeltaError):
            read_delta(self.zip, "1.0.1", "1.0.0")
        with self.assertRaises(DeltaError):
            read_delta(self.zip, "1.0.0", "1.1.0")
        self.rewrite(manifest='{"schema":1,' + json.dumps(self.manifest)[1:])
        with self.assertRaises(DeltaError):
            self.read()
        for bad in ("_internal/Added.PYD", "_internal/added.pyd/sub"):
            m = {**self.manifest, "files": [*self.manifest["files"], {
                "path": bad, "before": "a" * 64, "after": "a" * 64}]}
            self.rewrite(manifest=json.dumps(m))
            with self.subTest(name=bad), self.assertRaises(DeltaError):
                self.read()

    def test_windows_unsafe_paths_and_unmanaged_top_level(self):
        for name in ("../x", "_internal/../file", "_internal/x:secret", "D:/file", "_internal/NUL.txt",
                     "_internal/COM1 .exe", "_internal/a\\b", "_internal/PRINTE~1", "_internal/b.",
                     "_internal/x?y", "_internal//z", "_internal/foo/../../other", ".omini-update/backup",
                     "unins000.exe", "customers/password.json"):
            with self.subTest(name=name), self.assertRaises(DeltaError):
                safe_path(self.old, name)
        (self.stage / "sentinel").write_text("keep")
        with self.assertRaises(DeltaError):
            stage_delta(self.zip, "1.0.0", "1.0.1", self.stage)
        self.assertEqual((self.stage / "sentinel").read_text(), "keep")

    def test_refuses_installed_links(self):
        path = self.old / "_internal/link"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(self.stage), str(path))
        else:
            os.symlink(self.stage, path, target_is_directory=True)
        with self.assertRaises(DeltaError):
            safe_path(self.old, "_internal/link/outside")
        with self.assertRaises(DeltaError):
            release_inventory(self.old)
