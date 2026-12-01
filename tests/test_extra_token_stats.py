"""Regression tests for the two independent desktop usage snapshots."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from extra_token_stats import import_extra_usage, preview_extra_usage, scan_extra_usage


class ExtraTokenStatsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "usage.json"
        self.now = datetime(2026, 12, 1, 12).astimezone()

    def call(self, **overrides):
        return {
            "timestamp": self.now.isoformat(), "model": "model-a", "input_tokens": 100, "output_tokens": 20,
            "cached_input_tokens": 25, "reasoning_tokens": 5, **overrides,
        }

    def write_usage(self, mode, records, **extras):
        self.source.write_text(json.dumps({"client": mode, "records": records, **extras}), encoding="utf-8-sig")

    def test_no_source_has_a_client_specific_empty_report(self):
        for mode, label in (("claude_desktop", "Claude 桌面端"), ("deepseek", "DeepSeek Harness")):
            with self.subTest(mode=mode):
                report = scan_extra_usage(mode, workspace_root=self.root)
                self.assertEqual(report["kind"], mode)
                self.assertEqual(report["summary"]["calls"], 0)
                self.assertIn(label, report["source_message"])
                self.assertEqual(report["models"], [])

    def test_import_is_atomic_per_client_and_reimport_replaces(self):
        self.write_usage("claude_desktop", [self.call(), self.call(model="model-b")])
        self.assertEqual(import_extra_usage("claude_desktop", self.source, workspace_root=self.root), 2)
        self.write_usage("deepseek", [self.call(input_tokens=40, model="deepseek-model")])
        import_extra_usage("deepseek", self.source, workspace_root=self.root)
        with self.assertRaisesRegex(ValueError, r"client .*不匹配"):
            import_extra_usage("claude_desktop", self.source, workspace_root=self.root)

        self.write_usage("claude_desktop", [self.call(), self.call(cached_input_tokens=101)])
        with self.assertRaisesRegex(ValueError, "第 2 条记录"):
            import_extra_usage("claude_desktop", self.source, workspace_root=self.root)
        self.assertEqual(scan_extra_usage("claude_desktop", workspace_root=self.root)["summary"]["calls"], 2)

        self.write_usage("claude_desktop", [self.call()])
        import_extra_usage("claude_desktop", self.source, workspace_root=self.root)
        import_extra_usage("claude_desktop", self.source, workspace_root=self.root)
        self.assertEqual(scan_extra_usage("claude_desktop", workspace_root=self.root)["summary"]["calls"], 1)
        self.assertEqual(scan_extra_usage("deepseek", workspace_root=self.root)["models"][0]["model"], "deepseek-model")

    def test_period_uses_measured_token_subsets_and_preserves_heatmap(self):
        older = self.now - timedelta(days=40)
        self.write_usage("deepseek", [
            self.call(timestamp=older.isoformat(), model="old-model"),
            self.call(session_id="test-session", workspace="test-workspace"),
            self.call(session_id="test-session", workspace="test-workspace", model="model-b"),
        ])
        report = scan_extra_usage("deepseek", import_path=self.source, period="7d", now=self.now)
        self.assertEqual(report["summary"], {
            "total_tokens": 240, "input_tokens": 150, "cache_tokens": 50, "output_tokens": 40,
            "reasoning_tokens": 10, "cache_hit_rate": 25.0, "calls": 2, "sessions": 1,
            "cost_usd": None, "priced_calls": 0, "active_days": 1,
        })
        self.assertEqual(len(report["heatmap"]), 2)
        self.assertEqual(report["sessions"][0]["model"], "多个模型")
        self.assertEqual(report["workspaces"][0]["sessions"], 1)
        self.assertEqual(report["daily"][0]["reasoning"], 10)
        json.dumps(report)

    def test_empty_template_and_unlisted_fields_do_not_enter_the_ledger(self):
        self.write_usage("claude_desktop", [self.call(prompt="ignored", response="ignored")], example_record=self.call())
        preview = preview_extra_usage("claude_desktop", self.source, workspace_root=self.root)
        import_extra_usage("claude_desktop", self.source, workspace_root=self.root, action="replace", preview=preview)
        snapshot = self.root / "token-usage" / "claude_desktop.json"
        self.assertEqual(json.loads(snapshot.read_text(encoding="utf-8"))["records"], [self.call()])
        self.write_usage("claude_desktop", [], example_record=self.call())
        healthy = snapshot.read_bytes()
        for action in ("append", "replace"):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "没有调用记录"):
                import_extra_usage("claude_desktop", self.source, workspace_root=self.root, action=action)
        with self.assertRaisesRegex(ValueError, "没有调用记录"):
            preview_extra_usage("claude_desktop", self.source, workspace_root=self.root)
        self.assertEqual(snapshot.read_bytes(), healthy)

    def test_append_preserves_distinct_identical_calls_and_skips_overlap(self):
        mode = "deepseek"
        same = self.call()
        older = self.call(timestamp=(self.now - timedelta(days=2)).isoformat(), call_id="old")
        self.write_usage(mode, [same, self.call(call_id="a"), older])
        import_extra_usage(mode, self.source, workspace_root=self.root, action="append")

        self.write_usage(mode, [same, same, self.call(call_id="a"), self.call(call_id="b"), older])
        preview = preview_extra_usage(mode, self.source, workspace_root=self.root)
        self.assertEqual((preview.client, preview.record_count, preview.existing_count), (mode, 5, 3))
        self.assertEqual((preview.first_date, preview.last_date), (older["timestamp"][:10], self.now.date().isoformat()))
        self.assertEqual((preview.append_count, preview.duplicate_count, preview.append_conflict_count), (2, 3, 0))
        self.assertEqual(import_extra_usage(mode, self.source, workspace_root=self.root, action="append", preview=preview), 2)
        self.assertEqual(import_extra_usage(mode, self.source, workspace_root=self.root, action="append"), 0)
        self.assertEqual(scan_extra_usage(mode, workspace_root=self.root)["summary"]["calls"], 5)

    def test_damaged_snapshot_requires_confirmed_replacement_and_keeps_original(self):
        mode = "claude_desktop"
        self.write_usage("deepseek", [self.call(model="other-client")])
        import_extra_usage("deepseek", self.source, workspace_root=self.root)
        folder = self.root / "token-usage"
        other = (folder / "deepseek.json").read_bytes()
        damaged = folder / f"{mode}.json"
        damaged.write_bytes(b"{")
        self.write_usage(mode, [self.call()])
        preview = preview_extra_usage(mode, self.source, workspace_root=self.root)
        self.assertTrue(preview.snapshot_damaged)
        with self.assertRaisesRegex(ValueError, "确认替换"):
            import_extra_usage(mode, self.source, workspace_root=self.root, action="append", preview=preview)
        with self.assertRaisesRegex(ValueError, "确认替换"):
            import_extra_usage(mode, self.source, workspace_root=self.root)
        damaged.write_bytes(b"[")
        with self.assertRaisesRegex(ValueError, "预览后已变更"):
            import_extra_usage(mode, self.source, workspace_root=self.root, action="replace", preview=preview)
        self.assertEqual(damaged.read_bytes(), b"[")
        self.assertFalse((folder / "recovery").exists())
        preview = preview_extra_usage(mode, self.source, workspace_root=self.root)
        self.assertEqual(import_extra_usage(mode, self.source, workspace_root=self.root, action="replace", preview=preview), 1)
        self.assertEqual([path.read_bytes() for path in (folder / "recovery").iterdir()], [b"["])
        self.assertEqual(scan_extra_usage(mode, workspace_root=self.root)["summary"]["calls"], 1)
        self.assertEqual((folder / "deepseek.json").read_bytes(), other)

    def test_append_conflicts_and_stale_previews_preserve_existing_bytes(self):
        mode = "deepseek"
        self.write_usage(mode, [self.call(call_id="same")])
        import_extra_usage(mode, self.source, workspace_root=self.root, action="replace")
        snapshot = self.root / "token-usage" / f"{mode}.json"
        healthy = snapshot.read_bytes()

        self.write_usage(mode, [self.call(call_id="same", model="different")])
        preview = preview_extra_usage(mode, self.source, workspace_root=self.root)
        self.assertEqual(preview.append_conflict_count, 1)
        with self.assertRaisesRegex(ValueError, "call_id.*冲突"):
            import_extra_usage(mode, self.source, workspace_root=self.root, action="append", preview=preview)
        self.assertEqual(snapshot.read_bytes(), healthy)

        self.write_usage(mode, [self.call(call_id="other", model="changed again")])
        with self.assertRaisesRegex(ValueError, "预览后已变更"):
            import_extra_usage(mode, self.source, workspace_root=self.root, action="replace", preview=preview)
        self.assertEqual(snapshot.read_bytes(), healthy)


if __name__ == "__main__":
    unittest.main()
