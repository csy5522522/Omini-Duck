import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import delta_apply as updater
from delta_package import DeltaError, build_delta, verify_tree


@unittest.skipUnless(sys.platform == "win32", "Windows process handles")
class ObservedProcessTests(unittest.TestCase):
    def test_exited_process_with_open_handle_is_already_gone(self):
        with subprocess.Popen([sys.executable, "-c", "pass"]) as child:
            self.assertEqual(child.wait(timeout=10), 0)
            # Popen still holds the process object, as another Windows application can.
            with updater._observed_process(child.pid, Path(sys.executable)) as observed:
                self.assertIsNone(observed)

    def test_query_error_is_ignored_only_if_process_exits_during_query(self):
        for api in ("QueryFullProcessImageNameW", "GetProcessTimes"):
            for exits in (False, True):
                with self.subTest(api=api, exits=exits), subprocess.Popen(
                    [sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
                    stdin=subprocess.PIPE,
                ) as child:
                    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

                    def fail_query(*_, exit_during_query=exits):
                        if exit_during_query:
                            child.stdin.close()
                            child.wait(timeout=10)
                        ctypes.set_last_error(31)
                        return 0

                    with patch.object(kernel, api, side_effect=fail_query) as query, \
                            patch.object(ctypes, "WinDLL", return_value=kernel):
                        if exits:
                            with updater._observed_process(child.pid, Path(sys.executable)) as observed:
                                self.assertIsNone(observed)
                        else:
                            with self.assertRaises(OSError) as caught, \
                                    updater._observed_process(child.pid, Path(sys.executable)):
                                self.fail("live process query failed without raising")
                            self.assertEqual(caught.exception.winerror, 31)
                        query.assert_called_once()


class DeltaApplyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        parent = Path(temp.name)
        self.root = parent / "installed"
        self.old = parent / "old"
        self.new = parent / "new"
        self.archive = parent / "update.zip"
        content = {
            updater.APP_NAME: b"before", updater.HELPER_NAME: b"helper",
            "tools/service": b"unchanged", "_internal/deleted": b"old library",
            "_internal/config": b"shipping config",
        }
        for name, data in content.items():
            p = self.old / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        shutil.copytree(self.old, self.new)
        (self.new / updater.APP_NAME).write_bytes(b"after")
        (self.new / "_internal/deleted").unlink()
        (self.new / "_internal/added").write_bytes(b"new library")
        shutil.copytree(self.old, self.root)
        (self.root / "tools/customer.txt").write_bytes(b"keep this")
        self.manifest = build_delta(self.old, self.new, "2.1.4", "2.1.5", self.archive)
        self.home = updater._home(self.root, create=True)
        self.digest = updater._hash(self.archive)
        self.state = updater._prepare(self.root, self.home, self.archive, self.digest, "2.1.4", "2.1.5")
        self.runonce = self.enterContext(patch.object(updater, "_recovery_at_logon"))
        self.version = self.enterContext(patch.object(updater, "_registered_version", return_value="2.1.4"))
        self.launch = self.enterContext(patch.object(updater, "_spawn"))

    def test_apply_confirm_commit_preserves_user_files(self):
        with patch.object(updater, "_start_and_confirm", return_value=True):
            updater._run(self.root, self.home)
        verify_tree(self.root, self.manifest, "after")
        self.version.assert_called_with(self.root, "2.1.5")
        self.assertIsNone(updater._read_state(self.home))
        self.assertEqual((self.root / "tools/customer.txt").read_bytes(), b"keep this")
        self.assertEqual(set(updater._json(self.home / "extra.json")), {"_internal/added"})

    def test_start_failure_restarts_original_and_prefers_full_once(self):
        with patch.object(updater, "_start_and_confirm", return_value=False):
            updater._run(self.root, self.home)
        verify_tree(self.root, self.manifest, "before")
        self.assertTrue(updater.prefer_full_update(self.root, "2.1.4", "2.1.5"))
        self.assertFalse(updater.prefer_full_update(self.root, "2.1.4", "2.1.6"))
        self.assertEqual(self.launch.call_args.args, (self.root / updater.APP_NAME,))

    def test_mid_replace_failure_rolls_back(self):
        replace = updater._replace
        count = 0
        def fail_second(source, dest):
            nonlocal count
            count += 1
            if count == 2:
                raise PermissionError("locked")
            replace(source, dest)
        with patch.object(updater, "_replace", side_effect=fail_second):
            updater._run(self.root, self.home)
        verify_tree(self.root, self.manifest, "before")
        self.assertIsNone(updater._read_state(self.home))

    def test_power_loss_between_files_is_recovered_without_overwriting_unknowns(self):
        replace = updater._replace
        def interrupt(source, dest):
            replace(source, dest)
            raise KeyboardInterrupt("power loss")
        with patch.object(updater, "_replace", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            updater._run(self.root, self.home)
        self.assertEqual(updater._read_state(self.home)["phase"], "applying")
        updater._run(self.root, self.home)
        verify_tree(self.root, self.manifest, "before")
        self.assertEqual((self.root / "tools/customer.txt").read_bytes(), b"keep this")

    def test_collision_or_mutation_never_overwrites_customer_file(self):
        f = self.root / "_internal/added"
        f.write_bytes(b"customer file")
        updater._run(self.root, self.home)
        self.assertEqual(f.read_bytes(), b"customer file")
        self.assertEqual((self.root / updater.APP_NAME).read_bytes(), b"before")
        self.assertTrue(updater.prefer_full_update(self.root, "2.1.4", "2.1.5"))

    def test_restore_leaves_modified_live_file_and_its_backup(self):
        updater._apply_files(self.root, self.home, self.state)
        (self.root / updater.APP_NAME).write_bytes(b"external change")
        with self.assertRaises(DeltaError):
            updater._run(self.root, self.home)
        self.assertEqual((self.root / updater.APP_NAME).read_bytes(), b"external change")
        saved = updater._work(self.home, self.state) / "before" / updater.APP_NAME
        self.assertEqual(saved.read_bytes(), b"before")

    def test_crash_after_confirm_commits_without_rolling_back(self):
        updater._apply_files(self.root, self.home, self.state)
        updater._phase(self.home, self.state, "starting")
        with patch.dict(os.environ, {updater._BOOT: self.state["id"]}), \
                patch.object(updater, "installed_update_root", return_value=self.root):
            self.assertTrue(updater.acknowledge_startup("2.1.5"))
        updater._run(self.root, self.home)
        verify_tree(self.root, self.manifest, "after")
        self.assertIsNone(updater._read_state(self.home))

    def test_wrong_boot_version_or_nonce_cannot_acknowledge(self):
        updater._phase(self.home, self.state, "starting")
        for token, version in ((self.state["id"], "2.1.4"), ("unknown", "2.1.5")):
            with patch.dict(os.environ, {updater._BOOT: token}), \
                    patch.object(updater, "installed_update_root", return_value=self.root):
                self.assertFalse(updater.acknowledge_startup(version))
        self.assertFalse(updater._healthy(self.home, self.state))

    def test_damaged_archive_and_unrelated_workdir_rejected(self):
        package = updater._work(self.home, self.state) / "update.zip"
        package.write_bytes(b"truncated")
        updater._run(self.root, self.home)
        verify_tree(self.root, self.manifest, "before")
        with self.assertRaises(DeltaError):
            updater._remove_owned_tree(self.home, self.root / "tools")

    def test_uninstall_preserves_modified_added_file_and_private_state_neighbors(self):
        with patch.object(updater, "_start_and_confirm", return_value=True):
            updater._run(self.root, self.home)
        user = self.root / "_internal/added"
        user.write_bytes(b"locally edited")
        (self.home / "keep").write_bytes(b"untracked")
        updater._uninstall(self.root, self.home)
        self.assertEqual(user.read_bytes(), b"locally edited")
        self.assertTrue((self.home / "keep").is_file())
        self.assertTrue((self.root / "tools/customer.txt").is_file())

    def test_open_pending_and_registration_guard(self):
        paths = dict(executable=str(self.root / updater.HELPER_NAME), frozen=True)
        with patch.multiple(sys, create=True, **paths), patch.object(updater, "_registration", return_value=None):
            self.assertEqual(updater.main(["--open"]), 2)
        with patch.multiple(sys, create=True, **paths), patch.object(updater, "_registration", return_value="registered"):
            self.assertEqual(updater.main(["--open"]), 0)
            self.assertEqual(self.launch.call_args.args, (self.home / updater.HELPER_NAME, ["--recover"]))
            updater._discard(self.root, self.home, self.state)
            self.assertEqual(updater.main(["--open", "--startup"]), 0)
            self.launch.assert_called_with(self.root / updater.APP_NAME, ["--startup"])

    def test_lock_and_parent_image_checks(self):
        with updater._exclusive(self.home), self.assertRaises(updater.UpdateBusy):
            with updater._exclusive(self.home):
                self.fail("lock acquired twice")
        with updater._observed_process(os.getpid(), Path(sys.executable)) as seen:
            self.assertGreater(seen[2], 0)
        with updater._observed_process(os.getpid(), self.root / updater.APP_NAME) as seen:
            self.assertIsNone(seen)

    def test_recovery_racing_with_apply_waits_for_the_original_process(self):
        self.state["owner"] = [98225, 9111119]
        updater._phase(self.home, self.state, "prepared")
        work = updater._work(self.home, self.state)
        (work / "stage").mkdir()
        (work / "stage/partial").write_bytes(b"incomplete")
        with patch.object(updater, "_wait_for_exit", side_effect=updater.DeltaError("still closing")) as wait:
            with self.assertRaises(updater.DeltaError):
                updater._run(self.root, self.home)
            wait.assert_called_once_with(98225, self.root / updater.APP_NAME, creation=9111119)
        verify_tree(self.root, self.manifest, "before")
        with patch.object(updater, "_wait_for_exit"), patch.object(updater, "_start_and_confirm", return_value=True):
            updater._run(self.root, self.home)
        verify_tree(self.root, self.manifest, "after")

    def test_another_running_copy_blocks_mutation_and_retry_works(self):
        with patch.object(updater, "_other_instance", return_value=True), self.assertRaises(updater.DeltaError):
            updater._run(self.root, self.home)
        verify_tree(self.root, self.manifest, "before")
        self.assertEqual(updater._read_state(self.home)["phase"], "prepared")
        with patch.object(updater, "_start_and_confirm", return_value=True):
            updater._run(self.root, self.home)
        verify_tree(self.root, self.manifest, "after")

    def test_reserved_name_occupied_by_customer_leaves_gui_and_data_intact(self):
        updater._discard(self.root, self.home, self.state)
        self.home.rename(self.root / "prior-state")
        self.home.mkdir()
        (self.home / "transaction.json").write_bytes(b"customer document")
        with patch.multiple(sys, executable=str(self.root / updater.APP_NAME), frozen=True, create=True), \
                patch.object(updater, "_registration", return_value="registered"):
            self.assertFalse(updater.recover_interrupted_update())
            self.assertIsNone(updater.installed_update_root())
        with patch.multiple(sys, executable=str(self.root / updater.HELPER_NAME), frozen=True, create=True), \
                patch.object(updater, "_registration", return_value="registered"):
            self.assertEqual(updater.main(["--open"]), 0)
            self.launch.assert_called_once_with(self.root / updater.APP_NAME, [])
            self.assertEqual(updater.main(["--uninstall-delta"]), 0)
        self.assertEqual((self.home / "transaction.json").read_bytes(), b"customer document")

    def test_reparse_installation_disables_incremental_but_allows_shortcut(self):
        with patch.object(updater, "_plain", side_effect=DeltaError("reparse")), \
                patch.object(updater, "_registration", return_value="registered"):
            with patch.multiple(sys, executable=str(self.root / updater.APP_NAME), frozen=True, create=True):
                self.assertIsNone(updater.installed_update_root())
                self.assertFalse(updater.recover_interrupted_update())
            with patch.multiple(sys, executable=str(self.root / updater.HELPER_NAME), frozen=True, create=True):
                self.assertEqual(updater.main(["--open", "--startup"]), 0)
                self.launch.assert_called_once_with(self.root / updater.APP_NAME, ["--startup"])

    def test_prepared_patch_superseded_by_full_setup_is_discarded(self):
        self.version.return_value = "2.2.0"
        (self.root / updater.APP_NAME).write_bytes(b"newer complete installer")
        updater._run(self.root, self.home)
        self.assertEqual((self.root / updater.APP_NAME).read_bytes(), b"newer complete installer")
        self.assertIsNone(updater._read_state(self.home))
        self.version.assert_called_once_with(self.root)

    def test_cleanup_after_power_loss_reopens_committed_application(self):
        updater._apply_files(self.root, self.home, self.state)
        updater._phase(self.home, self.state, "committed")
        updater._run(self.root, self.home)
        verify_tree(self.root, self.manifest, "after")
        self.launch.assert_called_once_with(self.root / updater.APP_NAME)

    def test_partial_download_copy_is_recovered_before_any_program_changes(self):
        updater._phase(self.home, self.state, "preparing")
        (updater._work(self.home, self.state) / "update.zip").write_bytes(b"partial")
        updater._run(self.root, self.home)
        verify_tree(self.root, self.manifest, "before")
        self.assertIsNone(updater._read_state(self.home))


if __name__ == "__main__":
    unittest.main()
