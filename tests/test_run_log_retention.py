"""Run-log retention, encryption compatibility, and atomic compaction."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

import assistant_data as data


NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def encrypted_log(when, message, event="action"):
    return data.encode_protected({"time": when.isoformat(), "event": event, "message": message}) + b"\n"


class RunLogRetentionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="omini-run-log-retention-")
        self.addCleanup(temporary.cleanup)
        self.history = data.OperationHistory(Path(temporary.name))
        self.history.root.mkdir()
        self.clock = patch.object(data, "_history_now", return_value=NOW)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)

    def test_exact_cutoff_physically_prunes_legacy_logs_and_preserves_encrypted_lines(self):
        cutoff = NOW - timedelta(hours=24)
        recent = encrypted_log(NOW - timedelta(minutes=1), "recent")
        expired = encrypted_log(cutoff - timedelta(microseconds=1), "expired")
        boundary = encrypted_log(cutoff.astimezone(timezone(timedelta(hours=-5))), "boundary")
        legacy = encrypted_log((NOW - timedelta(hours=2)).astimezone().replace(tzinfo=None), "legacy engine", "engine")
        malformed = b'{"interrupted":\n'
        unknown_stamp = data.encode_protected({"time": "unknown", "message": "unknown age"}) + b"\n"

        blended = self.history.root / "operations-2026-11.jsonl"
        blended.write_bytes(recent + expired + boundary + malformed + unknown_stamp)
        expired_only = self.history.root / "operations-2026-10.jsonl"
        expired_only.write_bytes(expired)
        legacy_sync = self.history.root / "operations-0000-synced.jsonl"
        legacy_sync.write_bytes(legacy)
        unrelated = self.history.root / "keep.jsonl"
        unrelated.write_bytes(b"not an operation history file")
        other_data = self.history.root.parent / "state.json"
        other_data.write_bytes(b"other workspace data")

        records = self.history.records(limit=None, include_engine=True)
        self.assertEqual([record["message"] for record in records], ["legacy engine", "recent", "boundary"])
        self.assertEqual(blended.read_bytes(), recent + boundary + malformed + unknown_stamp)
        self.assertFalse(expired_only.exists())
        self.assertEqual(legacy_sync.read_bytes(), legacy)
        self.assertEqual(unrelated.read_bytes(), b"not an operation history file")
        self.assertEqual(other_data.read_bytes(), b"other workspace data")
        self.assertEqual([record["message"] for record in self.history.records(limit=1)], ["boundary"])
        self.assertNotIn("legacy engine", [record["message"] for record in self.history.records()])

    def test_interval_bounded_append_keeps_new_logs_without_rewriting_each_line(self):
        with patch.object(data.time, "monotonic", return_value=100) as interval, \
             patch.object(self.history, "_scan_locked", wraps=self.history._scan_locked) as scan:
            self.history.append("old")
            self.history.append("also old", "engine")
            self.assertEqual(scan.call_count, 1)
            self.now.return_value = NOW + timedelta(hours=25)
            interval.return_value = 100 + 25 * 3600
            self.history.append("current")
            self.history.append("also current")
            self.assertEqual(scan.call_count, 2)

        records = self.history.records(include_engine=True)
        self.assertEqual([record["message"] for record in records], ["current", "also current"])
        encrypted = next(self.history.root.glob("operations-*.jsonl")).read_bytes()
        self.assertNotIn(b"current", encrypted)
        self.assertEqual(len(encrypted.splitlines()), 2)

    def test_failed_atomic_replacement_keeps_original_and_cleans_temporary_file(self):
        path = self.history.root / "operations-2026-11.jsonl"
        old = encrypted_log(NOW - timedelta(hours=25), "old")
        current = encrypted_log(NOW, "current")
        path.write_bytes(old + current)
        with patch.object(Path, "replace", side_effect=PermissionError("fixture denied")):
            with self.assertRaises(PermissionError):
                self.history.prune()
        self.assertEqual(path.read_bytes(), old + current)
        self.assertEqual(list(self.history.root.glob("*.prune")), [])
        self.history.prune()
        self.assertEqual(path.read_bytes(), current)

    def test_recent_history_read_does_not_replace_an_unchanged_file(self):
        path = self.history.root / "operations-2026-12.jsonl"
        current = encrypted_log(NOW, "current")
        path.write_bytes(current)
        with patch.object(Path, "replace", side_effect=AssertionError("unexpected rewrite")):
            self.assertEqual([record["message"] for record in self.history.records()], ["current"])
        self.assertEqual(path.read_bytes(), current)

    def test_compaction_and_append_use_the_same_file_lock(self):
        path = self.history.root / ("operations-" + NOW.astimezone().strftime("%Y-%m") + ".jsonl")
        path.write_bytes(encrypted_log(NOW - timedelta(hours=25), "expired") + encrypted_log(NOW, "kept"))
        scanning, release, entering = Event(), Event(), Event()
        actual_scan = data._retained_history

        def slow_scan(path, cutoff):
            scanning.set()
            if not release.wait(3):
                raise AssertionError("test did not release the active compaction")
            yield from actual_scan(path, cutoff)

        def append_from_other_instance():
            entering.set()
            return data.OperationHistory(self.history.root.parent).append("concurrent")

        with patch.object(data, "_retained_history", side_effect=slow_scan):
            with ThreadPoolExecutor(max_workers=2) as tasks:
                cleanup = tasks.submit(self.history.prune)
                try:
                    self.assertTrue(scanning.wait(3))
                    writer = tasks.submit(append_from_other_instance)
                    self.assertTrue(entering.wait(3))
                    self.assertFalse(writer.done())
                finally:
                    release.set()
                cleanup.result(timeout=5)
                writer.result(timeout=5)
        self.assertEqual([record["message"] for record in self.history.records()], ["kept", "concurrent"])

    def test_lookup_without_logs_does_not_create_history_directory(self):
        empty = data.OperationHistory(self.history.root.parent / "empty-workspace")
        empty.prune()
        self.assertEqual(empty.records(), [])
        self.assertFalse(empty.root.exists())


if __name__ == "__main__":
    unittest.main()
