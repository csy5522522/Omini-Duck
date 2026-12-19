"""Unit and Qt UI tests for Antigravity and client-specific Token statistics."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from ai_assistants_page import AiAssistantsPage
from antigravity_plugin import (
    AntigravityPluginStore, _extract_plugin_zip, active_heatmap_colors,
    inspect_antigravity_host_integrity, install_antigravity_plugin,
    plugin_cache_dir, plugin_zip_url, read_plugin_version,
    restore_antigravity_plugin,
)
from extra_token_stats import import_extra_usage
from token_stats import (
    export_usage_csv, export_usage_json, read_latest_antigravity_context, scan_antigravity_usage, scan_codex_usage,
)


def _write_antigravity_fixtures(ag_dir: Path, now: datetime) -> str:
    conv_id = "11111111-2222-3333-4444-555555555555"
    brain = ag_dir / "brain" / conv_id
    logs = brain / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    t1 = (now - timedelta(hours=1)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    t2 = (now - timedelta(minutes=59, seconds=40)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    lines = [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": t1, "content": "Inspect architecture"},
        {
            "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": t2,
            "model": "gemini-4-neon-xhigh", "input_tokens": 12_000, "cache_read_tokens": 48_000,
            "output_tokens": 1_500, "thinking": "Detailed reasoning trace",
            "tool_calls": [{"name": "read_file", "args": {"Path": "app.py"}}],
        },
    ]
    (logs / "transcript.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    (brain / "analysis.md").write_text("# Report\n" + "hello world " * 40, encoding="utf-8")

    # Summary DB
    con = sqlite3.connect(ag_dir / "conversation_summaries.db")
    try:
        con.execute(
            "CREATE TABLE conversation_summaries (conversation_id text PRIMARY KEY, title text, "
            "step_count integer, last_modified_time text, workspace_uris text, status text, source text)"
        )
        con.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?)",
            (conv_id, "架构审查会话", 2, t2, "file:///workspace/Omini", "IDLE", "desktop"),
        )
        con.commit()
    finally:
        con.close()

    # Ledger with duplicate step 1 (must NOT double count) + an older archived call
    old_ts = (now - timedelta(days=10)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    ledger = {
        "version": "1.0.0",
        "calls": {
            f"{conv_id}#1": {
                "callId": f"{conv_id}#1", "cascadeId": conv_id, "stepIndex": 1,
                "source": "desktop", "model": "gemini-4-neon-xhigh",
                "inputTokens": 12_000, "cacheReadTokens": 48_000, "outputTokens": 1_500, "totalTokens": 61_500,
                "date": now.strftime("%Y-%m-%d"), "created_at": t2,
                "speedArchive": {"durationSec": 10.0, "ttftSec": 1.2, "streamingTps": 150.0},
            },
            "old-conv#1": {
                "callId": "old-conv#1", "cascadeId": "old-conv", "stepIndex": 1,
                "source": "cli", "model": "gemini-3.8-flash",
                "inputTokens": 5_000, "cacheReadTokens": 10_000, "outputTokens": 500, "totalTokens": 15_500,
                "date": (now - timedelta(days=10)).strftime("%Y-%m-%d"), "created_at": old_ts,
            },
        },
    }
    (ag_dir / "pricing_ledger_v1.json").write_text(json.dumps(ledger), encoding="utf-8")
    return conv_id


def _write_codex_fixtures(codex_home: Path, now: datetime) -> None:
    sess_dir = codex_home / "sessions" / now.strftime("%Y") / now.strftime("%m") / now.strftime("%d")
    sess_dir.mkdir(parents=True)
    ts1 = (now - timedelta(minutes=10)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    ts2 = (now - timedelta(minutes=5)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    events = [
        {"timestamp": ts1, "type": "session_meta", "payload": {"id": "sess-001", "cwd": r"C:\Work\OminiDuck"}},
        {"timestamp": ts1, "type": "turn_context", "payload": {"model": "gpt-6.2-sol", "cwd": r"C:\Work\OminiDuck"}},
        {
            "timestamp": ts1, "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"input_tokens": 20_000, "cached_input_tokens": 12_000, "output_tokens": 800, "reasoning_output_tokens": 300, "total_tokens": 20_800},
                    "last_token_usage": {"input_tokens": 20_000, "cached_input_tokens": 12_000, "output_tokens": 800, "reasoning_output_tokens": 300, "total_tokens": 20_800},
                    "model_context_window": 400_000,
                },
            },
        },
        # Duplicate snapshot (same total_token_usage) -> must be ignored
        {
            "timestamp": ts1, "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"input_tokens": 20_000, "cached_input_tokens": 12_000, "output_tokens": 800, "reasoning_output_tokens": 300, "total_tokens": 20_800},
                    "last_token_usage": {"input_tokens": 20_000, "cached_input_tokens": 12_000, "output_tokens": 800, "reasoning_output_tokens": 300, "total_tokens": 20_800},
                    "model_context_window": 400_000,
                },
            },
        },
        {
            "timestamp": ts2, "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "total_token_usage": {"input_tokens": 50_000, "cached_input_tokens": 37_000, "output_tokens": 2_000, "reasoning_output_tokens": 900, "total_tokens": 52_000},
                    "last_token_usage": {"input_tokens": 30_000, "cached_input_tokens": 25_000, "output_tokens": 1_200, "reasoning_output_tokens": 600, "total_tokens": 31_200},
                    "model_context_window": 400_000,
                },
            },
        },
    ]
    (sess_dir / "rollout-fixture.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")


class TokenStatsAnalyticsTests(unittest.TestCase):
    def test_antigravity_usage_deduplicates_transcript_and_ledger_and_exports(self):
        now = datetime(2026, 11, 30, 18, 0, tzinfo=timezone(timedelta(hours=8)))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            conv_id = _write_antigravity_fixtures(root, now)
            all_report = scan_antigravity_usage(ag_dir=root, period="all", now=now)
            self.assertEqual(all_report["summary"]["calls"], 2)
            self.assertEqual(all_report["summary"]["total_tokens"], 61_500 + 15_500)
            self.assertEqual(all_report["sources"]["desktop"]["total"], 61_500)
            self.assertEqual(all_report["sources"]["cli"]["total"], 15_500)
            self.assertEqual(all_report["sessions"][0]["id"], conv_id)
            self.assertEqual(all_report["sessions"][0]["title"], "架构审查会话")
            self.assertEqual(all_report["sessions"][0]["avg_tps"], 150.0)

            today_report = scan_antigravity_usage(ag_dir=root, period="today", now=now)
            self.assertEqual(today_report["summary"]["calls"], 1)
            self.assertEqual(today_report["summary"]["total_tokens"], 61_500)
            self.assertGreater(today_report["summary"]["cost_usd"], 0.0)

            csv_out = root / "out.csv"
            json_out = root / "out.json"
            export_usage_csv(all_report, csv_out)
            export_usage_json(all_report, json_out)
            self.assertIn("总 Token", csv_out.read_text(encoding="utf-8-sig"))
            self.assertEqual(json.loads(json_out.read_text(encoding="utf-8"))["summary"]["calls"], 2)

    def test_antigravity_source_filters_session_details_and_model_speeds(self):
        now = datetime(2026, 11, 30, 18, 0, tzinfo=timezone(timedelta(hours=8)))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            desktop_id = _write_antigravity_fixtures(root, now)
            ledger_path = root / "pricing_ledger_v1.json"
            ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
            model = "gemini-4-neon-xhigh"
            for case, summary_source, ledger_source, speed in (
                ("cli", None, "CLI", 60.0),
                ("unknown", "unlabelled", None, 300.0),
                ("conflicted", "desktop", "cli", 12.0),
            ):
                logs = root / "brain" / case / ".system_generated" / "logs"
                logs.mkdir(parents=True)
                (logs / "transcript.jsonl").write_text(json.dumps({
                    "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": now.isoformat(),
                    "model": model, "input_tokens": 40, "output_tokens": 20,
                }) + "\n", encoding="utf-8")
                connection = sqlite3.connect(root / "conversation_summaries.db")
                try:
                    connection.execute(
                        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (case, case, 1, now.isoformat(), "", "IDLE", summary_source),
                    )
                    connection.commit()
                finally:
                    connection.close()
                ledger["calls"][f"row-{case}"] = {
                    "callId": f"{case}#1", "cascadeId": case, "source": ledger_source,
                    "speedArchive": {"streamingTps": speed},
                }
            ledger_path.write_text(json.dumps(ledger), encoding="utf-8")

            desktop = scan_antigravity_usage(ag_dir=root, source_filter="desktop", now=now)
            self.assertEqual({s["id"] for s in desktop["sessions"]}, {desktop_id})
            self.assertEqual(desktop["summary"]["total_tokens"], 61_500)
            self.assertEqual(desktop["models"][0]["avg_tps"], 150.0)

            cli = scan_antigravity_usage(ag_dir=root, source_filter="cli", now=now)
            self.assertEqual({s["id"] for s in cli["sessions"]}, {"cli", "conflicted", "old-conv"})
            self.assertTrue(all(s["source"] == "cli" for s in cli["sessions"]))
            self.assertEqual(cli["summary"]["total_tokens"], 15_500 + 120)
            self.assertEqual(next(row["avg_tps"] for row in cli["models"] if row["model"] == model), 36.0)

            combined = scan_antigravity_usage(ag_dir=root, now=now)
            self.assertEqual({s["id"] for s in combined["sessions"] if s["source"] == "unknown"},
                             {"unknown", "conflicted"})
            self.assertEqual(combined["sources"]["unknown"]["total"], 60)
            self.assertEqual(combined["summary"]["calls"], 5)

            context = read_latest_antigravity_context(
                ag_dir=root, custom_context_limits={model: 100_000},
            )
            self.assertEqual(context["context_tokens"], 61_500)
            self.assertEqual(context["context_limit"], 100_000)
            self.assertEqual(context["context_percent"], 61.5)

    def test_antigravity_period_and_archive_heatmap_use_consistent_sources(self):
        now = datetime(2026, 11, 30, 12).astimezone()
        today, yesterday = now.date().isoformat(), (now - timedelta(days=1)).date().isoformat()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            conv_id = _write_antigravity_fixtures(root, now)
            transcript = root / "brain" / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
            earlier = {
                "step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE",
                "created_at": (now - timedelta(days=1)).isoformat(), "model": "old-model",
                "input_tokens": 100, "output_tokens": 20,
            }
            transcript.write_text(json.dumps(earlier) + "\n" + transcript.read_text(encoding="utf-8"), encoding="utf-8")
            legacy_day = (now - timedelta(days=2)).date().isoformat()
            archive = {"dailyMapBySource": {
                "desktop": {today: {"total": 5_000}, yesterday: {"total": 900}, legacy_day: {"total": 800}},
                "cli": {today: {"total": 25}, legacy_day: {"total": 200}},
                "unknown": {legacy_day: {"total": 50}},
            }}
            (root / "token_usage_archive_v2.json").write_text(json.dumps(archive), encoding="utf-8")

            report = scan_antigravity_usage(ag_dir=root, period="today", now=now)
            self.assertEqual(report["summary"]["total_tokens"], 61_500)
            self.assertEqual(report["daily"][0]["total"], 61_500)
            self.assertEqual([session["id"] for session in report["sessions"]], [conv_id])
            self.assertEqual(report["sessions"][0]["total_tokens"], 61_500)
            self.assertEqual(report["heatmap"][today]["total"], 61_500 + 25)
            self.assertEqual(report["heatmap"][yesterday]["total"], 120)
            self.assertEqual(report["heatmap"][legacy_day]["total"], 1_050)
            cli_report = scan_antigravity_usage(ag_dir=root, source_filter="cli", period="today", now=now)
            self.assertEqual(cli_report["heatmap"][legacy_day]["total"], 200)
            self.assertEqual(cli_report["sessions"], [])

    def test_codex_usage_deduplicates_repeated_snapshots_and_counts_reasoning(self):
        now = datetime(2026, 11, 30, 18, 0, tzinfo=timezone(timedelta(hours=8)))
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / ".codex"
            _write_codex_fixtures(home, now)
            report = scan_codex_usage(codex_homes=[("native", home)], period="today", now=now)
            summary = report["summary"]
            self.assertEqual(summary["calls"], 2)
            self.assertEqual(summary["sessions"], 1)
            # uncached input = (20000-12000) + (30000-25000) = 13000; cached = 37000; output = 2000
            self.assertEqual(summary["input_tokens"], 13_000)
            self.assertEqual(summary["cache_tokens"], 37_000)
            self.assertEqual(summary["output_tokens"], 2_000)
            self.assertEqual(summary["reasoning_tokens"], 900)
            self.assertEqual(summary["total_tokens"], 52_000)
            self.assertEqual(report["models"][0]["model"], "gpt-6.2-sol")
            self.assertEqual(report["workspaces"][0]["workspace"], r"C:\Work\OminiDuck")

    def test_codex_copied_rollouts_merge_overlaps_without_losing_new_calls(self):
        now = datetime(2026, 11, 30, 12).astimezone()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            native, isolated = root / "native", root / "isolated"
            _write_codex_fixtures(native, now)
            live = next((native / "sessions").rglob("*.jsonl"))
            archive = isolated / "archived_sessions" / "rollout-renamed.jsonl"
            archive.parent.mkdir(parents=True)
            archive.write_bytes(live.read_bytes())
            homes = [("native", native), ("isolated", isolated)]

            exact = scan_codex_usage(codex_homes=homes, now=now)
            self.assertEqual(exact["summary"]["total_tokens"], 52_000)
            self.assertEqual(exact["summary"]["calls"], 2)
            self.assertEqual(len(exact["sessions"]), 1)

            events = [json.loads(line) for line in live.read_text(encoding="utf-8").splitlines()]
            new_call = {"timestamp": now.isoformat(), "type": "event_msg", "payload": {
                "type": "token_count", "info": {
                    "total_token_usage": {"input_tokens": 51_000, "output_tokens": 2_020, "total_tokens": 53_020},
                    "last_token_usage": {"input_tokens": 1_000, "output_tokens": 20, "total_tokens": 1_020},
                    "model_context_window": 400_000,
                },
            }}
            archive.write_text("\n".join(map(json.dumps, [events[0], events[1], events[-1], new_call])), encoding="utf-8")

            report = scan_codex_usage(codex_homes=homes, now=now)
            self.assertEqual(report["summary"]["total_tokens"], 53_020)
            self.assertEqual(report["summary"]["calls"], 3)
            self.assertEqual(report["summary"]["sessions"], 1)
            self.assertEqual(report["daily"][0]["total"], 53_020)
            self.assertEqual(report["heatmap"][now.date().isoformat()]["calls"], 3)
            self.assertEqual(len(report["sessions"]), 1)
            self.assertEqual(report["sessions"][0]["total_tokens"], 53_020)
            self.assertEqual(report["sessions"][0]["context_tokens"], 1_020)
            self.assertEqual(report["workspaces"][0]["sessions"], 1)

            isolated_report = scan_codex_usage(codex_homes=homes, scope_filter="isolated", now=now)
            self.assertEqual(isolated_report["summary"]["total_tokens"], 32_220)
            self.assertEqual(isolated_report["homes_scanned"], [str(isolated)])

    def test_codex_without_cumulative_counts_keeps_distinct_calls(self):
        now = datetime(2026, 11, 30, 12).astimezone()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / ".codex"
            _write_codex_fixtures(home, now)
            rollout = next((home / "sessions").rglob("*.jsonl"))
            events = [json.loads(line) for line in rollout.read_text(encoding="utf-8").splitlines()]
            events.pop(3)
            for event in events[2:]:
                del event["payload"]["info"]["total_token_usage"]
            rollout.write_text("\n".join(map(json.dumps, events)), encoding="utf-8")

            report = scan_codex_usage(codex_homes=[("native", home)], now=now)
            self.assertEqual(report["summary"]["calls"], 2)
            self.assertEqual(report["summary"]["total_tokens"], 52_000)

    def test_codex_session_totals_follow_the_selected_day(self):
        now = datetime(2026, 11, 30, 12).astimezone()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / ".codex"
            _write_codex_fixtures(home, now)
            rollout = next((home / "sessions").rglob("*.jsonl"))
            records = [json.loads(line) for line in rollout.read_text(encoding="utf-8").splitlines()]
            for index in (2, 3):
                records[index]["timestamp"] = (now - timedelta(days=1)).isoformat()
            rollout.write_text("\n".join(map(json.dumps, records)), encoding="utf-8")

            report = scan_codex_usage(codex_homes=[("native", home)], period="today", now=now)
            self.assertEqual(report["summary"]["total_tokens"], 31_200)
            self.assertEqual(report["daily"][0]["total"], 31_200)
            self.assertEqual(report["sessions"][0]["total_tokens"], 31_200)
            self.assertEqual(report["sessions"][0]["calls"], 1)
            self.assertEqual(report["workspaces"][0]["total"], 31_200)
            self.assertEqual(len(report["heatmap"]), 2)
            today = report["heatmap"][now.date().isoformat()]
            self.assertEqual(report["daily"][0], today)
            self.assertIsNot(report["daily"][0], today)
            self.assertEqual(report["heatmap"][(now.date() - timedelta(days=1)).isoformat()]["cost_usd"], 0.0)
            self.assertEqual(report["sessions"][0]["context_tokens"], 31_200)
            self.assertEqual(report["sessions"][0]["context_limit"], 400_000)

    def test_plugin_store_and_host_integrity_detection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = AntigravityPluginStore(root)
            updated = dict(store.data)
            updated["panel_language"] = "en"
            updated["context_warn_percent"] = 85
            updated["model_context_limits"] = {"gemini-4-neon": 512_000}
            store.save(updated)
            reloaded = AntigravityPluginStore(root)
            self.assertEqual(reloaded.data["panel_language"], "en")
            self.assertEqual(reloaded.data["context_warn_percent"], 85)
            self.assertEqual(reloaded.data["model_context_limits"]["gemini-4-neon"], 512_000)
            self.assertEqual(len(active_heatmap_colors(reloaded.data, dark=False)), 5)

            exe = root / "Antigravity.exe"
            exe.write_bytes(b"MZ")
            asar = root / "resources" / "app.asar"
            asar.parent.mkdir(parents=True)
            header = b'{"files":{"dist":{"files":{"main.js":{"size":10}}}}}'
            asar.write_bytes(b"\x04\x00\x00\x00" + len(header).to_bytes(4, "little") * 3 + header)
            clean = inspect_antigravity_host_integrity(str(exe))
            self.assertTrue(clean["found"] and clean["clean"])

            patched_header = b'{"files":{"dist":{"files":{"meter-renderer.js":{"size":10}}}}}'
            asar.write_bytes(b"\x04\x00\x00\x00" + len(patched_header).to_bytes(4, "little") * 3 + patched_header)
            dirty = inspect_antigravity_host_integrity(str(exe))
            self.assertTrue(dirty["found"] and not dirty["clean"] and dirty["installed"])

    def test_plugin_zip_extraction_zip_slip_guard_and_stub_cli_install_restore(self):
        self.assertEqual(
            plugin_zip_url("https://github.com/elviscjn-cjn/antigravity-context-viewer"),
            "https://github.com/elviscjn-cjn/antigravity-context-viewer/archive/refs/heads/main.zip",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # 1. Valid archive extracts cleanly & strips GitHub top-level folder
            good_zip = root / "good.zip"
            stub_js = (
                "const fs = require('fs');\n"
                "const args = process.argv.slice(2);\n"
                "const cmd = args[0];\n"
                "const idx = args.indexOf('--path');\n"
                "const target = idx >= 0 ? args[idx + 1] : '';\n"
                "const makeAsar = (body) => {\n"
                "  const b = Buffer.from(body, 'utf8');\n"
                "  const h = Buffer.alloc(16);\n"
                "  h.writeUInt32LE(4, 0); h.writeUInt32LE(b.length, 4); h.writeUInt32LE(b.length, 8); h.writeUInt32LE(b.length, 12);\n"
                "  return Buffer.concat([h, b]);\n"
                "};\n"
                "if (cmd === 'install') {\n"
                "  fs.writeFileSync(target, makeAsar('{\"files\":{\"dist\":{\"files\":{\"meter-renderer.js\":{\"size\":1}}}}}'));\n"
                "  console.log('STUB_INSTALLED');\n"
                "} else if (cmd === 'restore') {\n"
                "  fs.writeFileSync(target, makeAsar('{\"files\":{\"dist\":{\"files\":{\"main.js\":{\"size\":1}}}}}'));\n"
                "  console.log('STUB_RESTORED');\n"
                "} else { process.exit(2); }\n"
            )
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("antigravity-context-viewer-main/cli.js", stub_js)
                zf.writestr("antigravity-context-viewer-main/package.json", json.dumps({"version": "0.9.3"}))
            cli = _extract_plugin_zip(good_zip, plugin_cache_dir(root))
            self.assertTrue(cli.is_file())
            self.assertEqual(read_plugin_version(cli), "0.9.3")

            # 2. Malicious Zip Slip archive is rejected
            bad_zip = root / "bad.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("repo-main/../../escape.txt", "nope")
            with self.assertRaises(ValueError):
                _extract_plugin_zip(bad_zip, root / "bad-dest")

            # 3. Real Node.js execution against isolated temp Antigravity app.asar
            fake_app = root / "FakeAntigravity"
            exe = fake_app / "Antigravity.exe"
            asar = fake_app / "resources" / "app.asar"
            asar.parent.mkdir(parents=True)
            exe.write_bytes(b"MZ")
            clean_hdr = b'{"files":{"dist":{"files":{"main.js":{"size":1}}}}}'
            asar.write_bytes(b"\x04\x00\x00\x00" + len(clean_hdr).to_bytes(4, "little") * 3 + clean_hdr)

            self.assertTrue(inspect_antigravity_host_integrity(str(exe))["clean"])
            ins = install_antigravity_plugin(root, str(exe), settings={"plugin_local_dir": ""})
            self.assertTrue(ins["ok"])
            self.assertEqual(ins["version"], "0.9.3")
            self.assertTrue(ins["integrity"]["installed"])
            self.assertFalse(ins["integrity"]["clean"])

            res = restore_antigravity_plugin(root, str(exe), settings={"plugin_local_dir": ""})
            self.assertTrue(res["ok"])
            self.assertFalse(res["already_clean"])
            self.assertTrue(res["integrity"]["clean"])
            self.assertFalse(res["integrity"]["installed"])


class AntigravityAndCodexUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="omini-ag-ui-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.page = AiAssistantsPage(self.root)

    def tearDown(self):
        self.page.stop()
        for worker in self.page.active_workers():
            if worker is not None:
                worker.wait(5000)
        self.page.close()
        self.page.deleteLater()
        self.qt.processEvents()

    def test_codex_and_antigravity_tabs_and_plugin_vs_plain_launch(self):
        page = self.page
        self.assertEqual(
            [page.codex_tabs.tabText(i) for i in range(page.codex_tabs.count())],
            ["程序启动", "API 配置", "Token 统计", "账号池"],
        )
        self.assertEqual(
            [page.antigravity_tabs.tabText(i) for i in range(page.antigravity_tabs.count())],
            ["账号与代理", "程序启动", "Token 统计"],
        )

        ag_profile = page.profiles["antigravity"]
        self.assertIsNone(ag_profile.favorite_button)
        self.assertIsNotNone(ag_profile.plugin_launch_button)
        self.assertEqual(ag_profile.plugin_launch_button.text(), "带插件启动")
        self.assertEqual(ag_profile.launch_button.text(), "启动应用")
        self.assertTrue(ag_profile.advanced_options.isHidden())
        ag_profile.advanced_toggle.click()
        self.assertFalse(ag_profile.advanced_options.isHidden())
        ag_profile.advanced_toggle.click()
        self.assertTrue(ag_profile.advanced_options.isHidden())

        fake_app = self.root / "FakeAntigravity"
        exe = fake_app / "Antigravity.exe"
        asar = fake_app / "resources" / "app.asar"
        asar.parent.mkdir(parents=True)
        exe.write_bytes(b"MZfixture")
        clean_hdr = b'{"files":{"dist":{"files":{"main.js":{"size":1}}}}}'
        asar.write_bytes(b"\x04\x00\x00\x00" + len(clean_hdr).to_bytes(4, "little") * 3 + clean_hdr)

        # Put a stub antigravity-context-viewer cli.js in the page's isolated plugin cache
        cache_dir = plugin_cache_dir(self.root)
        cache_dir.mkdir(parents=True)
        (cache_dir / "package.json").write_text(json.dumps({"version": "0.9.3"}), encoding="utf-8")
        (cache_dir / "cli.js").write_text(
            "const fs = require('fs');\n"
            "const args = process.argv.slice(2);\n"
            "const cmd = args[0];\n"
            "const target = args[args.indexOf('--path') + 1];\n"
            "const makeAsar = (body) => {\n"
            "  const b = Buffer.from(body, 'utf8');\n"
            "  const h = Buffer.alloc(16);\n"
            "  h.writeUInt32LE(4, 0); h.writeUInt32LE(b.length, 4); h.writeUInt32LE(b.length, 8); h.writeUInt32LE(b.length, 12);\n"
            "  return Buffer.concat([h, b]);\n"
            "};\n"
            "if (cmd === 'install') fs.writeFileSync(target, makeAsar('{\"files\":{\"meter-renderer.js\":{\"size\":1}}}'));\n"
            "else if (cmd === 'restore') fs.writeFileSync(target, makeAsar('{\"files\":{\"main.js\":{\"size\":1}}}'));\n",
            encoding="utf-8",
        )

        ag_profile.program.setText(str(exe))
        ag_profile.cwd.setText(str(self.root))

        # 1. Plain launch ("启动应用") on clean app.asar launches immediately without installing plugin.
        with patch("ai_assistants_page.launch_assistant", return_value=4321) as launcher:
            ag_profile.launch_button.click()
            self.qt.processEvents()
        launcher.assert_called_once()
        self.assertTrue(inspect_antigravity_host_integrity(str(exe))["clean"])
        self.assertFalse(page.antigravity_context.poll_timer.isActive())

        controls = page.antigravity_plugin_controls
        page.antigravity_plugin_store.save({
            **page.antigravity_plugin_store.data,
            "plugin_local_dir": str(self.root / "missing-plugin"),
            "install_viewer_on_plugin_launch": False,
        })
        controls.refresh_status()
        self.assertFalse(controls.reset_install_button.isHidden())
        with patch("ai_assistants_page.launch_assistant") as launcher:
            self.assertFalse(page.launch_antigravity_with_plugin())
        launcher.assert_not_called()
        self.assertIn("尚未安装插件", ag_profile.status.text())
        controls.reset_install_button.click()
        self.assertTrue(controls.reset_install_button.isHidden())
        self.assertEqual(page.antigravity_plugin_store.data["plugin_local_dir"], "")
        self.assertTrue(page.antigravity_plugin_store.data["install_viewer_on_plugin_launch"])

        # 2. Plugin launch ("带插件启动") installs plugin via cli.js install AND launches Antigravity!
        with patch("ai_assistants_page.launch_assistant", return_value=5432) as launcher:
            ag_profile.plugin_launch_button.click()
            self._wait_until(lambda: page.worker is None and launcher.call_count == 1)
        launcher.assert_called_once()
        self.assertTrue(inspect_antigravity_host_integrity(str(exe))["installed"])
        self.assertIn("已安装", page.antigravity_plugin_controls.integrity_label.text())

        # 3. Subsequent plain launch ("启动应用") detects installed plugin, auto-restores clean app.asar, and launches cleanly!
        with patch("ai_assistants_page.launch_assistant", return_value=6543) as launcher:
            ag_profile.launch_button.click()
            self._wait_until(lambda: page.worker is None and launcher.call_count == 1)
        launcher.assert_called_once()
        self.assertTrue(inspect_antigravity_host_integrity(str(exe))["clean"])
        self.assertFalse(page.antigravity_context.poll_timer.isActive())

    def test_antigravity_main_form_exposes_program_and_network_actions(self):
        page = self.page
        profile = page.profiles["antigravity"]
        page._auto_detection_attempted.add("antigravity")
        page.tabs.setCurrentWidget(page.antigravity_tabs)
        page.antigravity_tabs.setCurrentIndex(1)
        page.resize(900, 640)
        page.show()
        self.qt.processEvents()

        self.assertTrue(profile.advanced_options.isHidden())
        for control in (profile.mode, profile.proxy, profile.proxy_port, profile.program,
                        profile.detect_button, profile.test_button, profile.save_button):
            self.assertTrue(control.isVisibleTo(profile), control.objectName() or control.accessibleName())
        self.assertEqual(profile.test_button.text(), "测试线路")

        profile.mode.setCurrentIndex(profile.mode.findData("custom"))
        profile.proxy.setText("socks5h://[::1]:18080/")
        self.assertEqual(profile.proxy_port.value(), 18080)
        profile.proxy_port.setValue(19090)
        self.assertEqual(profile.raw_value()["proxy"], "socks5h://[::1]:19090/")
        for mode in ("direct", "inherit"):
            profile.mode.setCurrentIndex(profile.mode.findData(mode))
            self.assertTrue(profile.proxy_port.isVisibleTo(profile))
            self.assertFalse(profile.proxy_port.isEnabled())
        profile.mode.setCurrentIndex(profile.mode.findData("custom"))
        self.assertTrue(profile.proxy_port.isEnabled())
        self.assertEqual(profile.proxy_port.value(), 19090)

        profile.proxy.setText("http://[::1]:invalid/")
        self.assertEqual(profile.proxy_port.value(), 0)
        profile.proxy_port.setValue(18081)
        self.assertEqual(profile.value()["proxy"], "http://[::1]:18081/")

        exe = self.root / "Antigravity.exe"
        exe.write_bytes(b"MZfixture")
        with patch("ai_assistants_page.detect_program", return_value=str(exe)) as detect:
            profile.detect_button.click()
            self._wait_until(lambda: page.worker is None)
        detect.assert_called_once_with("antigravity", desktop=True)
        self.assertEqual(profile.program.text(), str(exe))

        with patch("ai_assistants_page.test_connection", return_value={"message": "线路可达"}) as probe:
            profile.test_button.click()
            self._wait_until(lambda: page.worker is None)
        probe.assert_called_once()
        name, config = probe.call_args.args
        self.assertEqual(name, "antigravity")
        self.assertEqual(config["proxy"], "http://[::1]:18081/")
        self.assertEqual(page.store.data["profiles"]["antigravity"]["proxy"], config["proxy"])
        self.assertEqual(profile.status.text(), "线路可达")

    def _wait_until(self, predicate, timeout_ms: int = 5000) -> None:
        if predicate():
            return
        loop = QEventLoop()
        poll = QTimer()
        poll.timeout.connect(lambda: loop.quit() if predicate() else None)
        poll.start(25)
        QTimer.singleShot(timeout_ms, loop.quit)
        loop.exec()
        poll.stop()

    def test_failed_filter_refresh_keeps_previous_display_but_blocks_wrong_scope_export(self):
        panel = self.page.codex_token_stats
        native = self.root / "native"
        _write_codex_fixtures(native, datetime.now().astimezone())
        panel._codex_homes = [("native", native)]
        panel.refresh()
        self._wait_until(lambda: panel._worker is None)
        self.assertEqual(panel.last_report["source_filter"], "all")
        self.assertTrue(panel.export_csv_button.isEnabled())
        self.assertTrue(panel.export_json_button.isEnabled())

        with patch("token_stats_panel.scan_codex_usage", side_effect=ValueError("fixture scan failure")):
            panel.scope_combo.setCurrentIndex(panel.scope_combo.findData("isolated"))
            self._wait_until(lambda: panel._worker is None)
        self.assertEqual(panel.scope_combo.currentData(), "isolated")
        self.assertEqual(panel.last_report["source_filter"], "all")
        self.assertIn("上次成功的统计", panel.status_label.text())
        self.assertTrue(panel.refresh_button.isEnabled())
        self.assertFalse(panel.export_csv_button.isEnabled())
        self.assertFalse(panel.export_json_button.isEnabled())
        with patch.object(QFileDialog, "getSaveFileName") as choose_destination:
            panel.export_data("json")
        choose_destination.assert_not_called()

        panel.refresh()
        self._wait_until(lambda: panel._worker is None)
        self.assertEqual(panel.last_report["source_filter"], "isolated")
        self.assertTrue(panel.export_json_button.isEnabled())
        destination = self.root / "isolated.json"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(destination), "JSON")):
            panel.export_json_button.click()
        self.assertEqual(json.loads(destination.read_text(encoding="utf-8"))["source_filter"], "isolated")

    def test_token_panels_render_fixture_reports_in_background(self):
        now = datetime.now().astimezone()
        ag_dir = self.root / "ag-fixture"
        codex_home = self.root / "codex-fixture"
        _write_antigravity_fixtures(ag_dir, now)
        _write_codex_fixtures(codex_home, now)

        self.page.antigravity_token_stats._ag_dir = ag_dir
        self.page.antigravity_context._ag_dir = ag_dir
        self.page.antigravity_plugin_store.save({
            **self.page.antigravity_plugin_store.data,
            "model_context_limits": {"gemini-4-neon-xhigh": 65_000},
        })
        self.page.codex_token_stats._codex_homes = [("native", codex_home)]
        for client, output in (("claude_desktop", 23), ("deepseek", 47)):
            path = self.root / f"{client}.json"
            path.write_text(json.dumps({
                "client": client,
                "records": [{
                    "timestamp": now.isoformat(), "model": f"{client}-model",
                    "input_tokens": 100, "output_tokens": output,
                }],
            }), encoding="utf-8")
            import_extra_usage(client, path, workspace_root=self.root)

        self.page.antigravity_token_stats.period_combo.setCurrentIndex(
            self.page.antigravity_token_stats.period_combo.findData("all")
        )
        self.page.codex_token_stats.period_combo.setCurrentIndex(
            self.page.codex_token_stats.period_combo.findData("all")
        )
        for panel in self.page.token_stats.values():
            panel.refresh()
        self.page.antigravity_context.refresh()

        self._wait_until(
            lambda: (
                all(panel.last_report is not None and panel._worker is None
                    for panel in self.page.token_stats.values())
                and self.page.antigravity_context._worker is None
            )
        )

        self.assertIsNotNone(self.page.antigravity_token_stats.last_report)
        self.assertEqual(self.page.antigravity_token_stats.models_table.rowCount(), 1)
        self.assertEqual(self.page.antigravity_token_stats.scope_combo.currentData(), "desktop")
        for client, expected in (("claude_desktop", 123), ("deepseek", 147)):
            panel = self.page.token_stats[client]
            self.assertIs(self.page.extra_stats_tabs[client].widget(1), panel)
            self.assertEqual(panel.last_report["kind"], client)
            self.assertEqual(panel.last_report["summary"]["total_tokens"], expected)
            self.assertEqual(panel.models_table.item(0, 0).text(), f"{client}-model")
        self.assertIsNotNone(self.page.codex_token_stats.last_report)
        self.assertEqual(self.page.codex_token_stats.models_table.rowCount(), 1)
        self.assertIn("52.0K", self.page.codex_token_stats.card_total.value_label.text())

        ctx = self.page.antigravity_context
        self.assertIn("最近会话上下文 95%", ctx.status.text())
        self.assertIn("接近上下文上限", ctx.status.text())
        panel = self.page.antigravity_token_stats
        self.assertEqual(panel.models_table.columnCount(), 3)
        self.assertFalse(panel.details_button.isChecked())
        self.assertTrue(panel.detail_tabs.parentWidget().isHidden())
        panel.details_button.click()
        self.assertFalse(panel.detail_tabs.parentWidget().isHidden())

        controls = self.page.antigravity_plugin_controls
        controls.restore_on_launch.setChecked(False)
        self.assertFalse(self.page.antigravity_plugin_store.data["restore_clean_on_plain_launch"])
        self.assertEqual(
            self.page.antigravity_plugin_store.data["model_context_limits"],
            {"gemini-4-neon-xhigh": 65_000},
        )

    def test_import_preview_preserves_data_until_confirmed_and_applies_selected_action(self):
        panel = self.page.token_stats["claude_desktop"]
        source = self.root / "claude.json"
        timestamp = datetime.now().astimezone().isoformat()
        def create_record(identifier, tokens):
            source.write_text(json.dumps({"client": "claude_desktop", "records": [{
                "call_id": identifier, "timestamp": timestamp, "model": "claude-fixture",
                "input_tokens": tokens, "output_tokens": 0,
            }]}), encoding="utf-8")
        create_record("old", 100)
        import_extra_usage("claude_desktop", source, workspace_root=self.root)
        create_record("new", 200)
        panel.refresh()
        self._wait_until(lambda: panel.last_report is not None and panel._worker is None)
        real_exec = QMessageBox.exec

        for button_label, expected in (("cancel", 100), ("追加记录", 300), ("替换全部记录", 200)):
            dialogs = []
            def decide(dialog):
                dialogs.append(dialog.text())
                button = dialog.button(QMessageBox.StandardButton.Cancel) if button_label == "cancel" else next(
                    button for button in dialog.buttons() if button.text() == button_label
                )
                QTimer.singleShot(0, button.click)
                return real_exec(dialog)

            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(source), "")), \
                    patch.object(QMessageBox, "exec", new=decide):
                panel.import_button.click()
                self._wait_until(lambda: bool(dialogs) and panel._worker is None)
            self.assertIn("Claude 桌面端 · 1 条用量记录", dialogs[0])
            self.assertEqual(panel.last_report["summary"]["total_tokens"], expected)


if __name__ == "__main__":
    unittest.main()
