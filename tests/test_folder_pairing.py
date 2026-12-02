"""Folder pairing unit checks and an opt-in integration against two real engines."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch
from xml.etree import ElementTree

import psutil
import requests

from folder_pairing import FolderPairingService, _device_address, _device_id, _folder_id, preview_receive_folder


class FolderPairingTests(unittest.TestCase):
    def test_receive_preview_is_one_unused_child_of_the_selected_parent(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            for label in ("../outside", r"C:\outside", r"..\outside", "CON.txt", "LPT¹", ".stfolder",
                          "a:b", "a\nb", "文\u202e件", "a" * 300, "", None):
                with self.subTest(label=label):
                    self.assertEqual(preview_receive_folder(parent, "folder-id", label), parent / "folder-id")
            self.assertEqual(preview_receive_folder(parent, "NUL", ""), parent / "共享文件夹")
            self.assertEqual(list(parent.iterdir()), [])
            (parent / "项目").mkdir()
            (parent / "项目 (2)").write_bytes(b"private")
            self.assertEqual(preview_receive_folder(parent, "folder-id", " 项目. "), parent / "项目 (3)")
            with self.assertRaises(ValueError):
                preview_receive_folder(parent, "../bad", "项目")

    def test_fresh_receive_checks_the_offer_config_and_exclusively_creates_the_previewed_path(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory).resolve()
            service = FolderPairingService(parent / "engine")
            peer = _device_id("A" * 56)
            service._device_id = _device_id("B" * 56)
            service._sync_settings = {"mode": "automatic", "manually_paused": [], "scan_interval_seconds": 60}
            offer = {"folder_id": "work", "device_id": peer, "label": "Work"}
            target = preview_receive_folder(parent, "work", "Work")
            with patch.object(service, "_pending", return_value=[]) as pending, patch.object(service, "_api") as api:
                with self.assertRaisesRegex(ValueError, "邀请"):
                    service.accept_folder(peer, "work", target, create=True)
                api.assert_not_called()
                pending.return_value = [offer]
                for identifier, path in (("work", parent / "old"), ("other", parent)):
                    with self.subTest(identifier=identifier):
                        api.return_value = {"folders": [{"id": identifier, "path": str(path)}]}
                        with self.assertRaises(ValueError):
                            service.accept_folder(peer, "work", target, create=True)
                        self.assertFalse(target.exists())

                def config(method, *args, **kwargs):
                    self.assertEqual(method, "GET")
                    return {"folders": [], "devices": [], "defaults": {"device": {}, "folder": {}}}

                api.side_effect = config
                with (patch.object(Path, "mkdir", side_effect=PermissionError("read-only")),
                      self.assertRaisesRegex(ValueError, "权限")):
                    service.accept_folder(peer, "work", target, create=True)
                self.assertFalse(target.exists())
                target.mkdir()
                (target / "private").write_text("keep me")
                with self.assertRaisesRegex(ValueError, "占用"):
                    service.accept_folder(peer, "work", target, create=True)
                self.assertEqual((target / "private").read_text(), "keep me")
                self.assertFalse((parent / "Work (2)").exists())
                self.assertTrue(all(call.args[0] == "GET" for call in api.call_args_list))

                retry = preview_receive_folder(parent, "work", "Work")

                def lost_reply(method, *args, **kwargs):
                    if method == "GET":
                        return config(method)
                    self.assertEqual(kwargs["payload"]["folders"][0]["path"], str(retry))
                    self.assertEqual(list(retry.iterdir()), [])
                    (retry / "arrived").write_text("received before reply")
                    raise RuntimeError("lost reply")

                api.side_effect = lost_reply
                with self.assertRaisesRegex(RuntimeError, "刷新共享状态"):
                    service.accept_folder(peer, "work", retry, create=True)
                self.assertEqual((retry / "arrived").read_text(), "received before reply")

    def test_normalizes_pairing_inputs_without_building_an_arbitrary_api_url(self):
        device = "P56IOI7-MZJNU2Y-IQGDREY-DM2MGTI-MGL3BXN-PQ6W5BM-TBBZ4TJ-XZWICQ2"
        self.assertEqual(_device_id(device.replace("-", "").lower()), device)
        self.assertEqual(_folder_id("  work-files.42  "), "work-files.42")
        self.assertEqual(_device_address("tcp://127.0.0.1:45672"), "tcp://127.0.0.1:45672")
        for invalid in ("../system", "", "/rest/system/restart"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                _folder_id(invalid)
        for invalid in ("http://127.0.0.1:8384", "tcp://user@localhost:1234", "tcp://localhost:1234/path"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                _device_address(invalid)

    def test_cancellation_and_missing_executable_never_start_external_syncthing(self):
        with tempfile.TemporaryDirectory(prefix="omini-pairing-unit-") as directory:
            root = Path(directory)
            service = FolderPairingService(root, executable=root / "missing.exe", local_only=True)
            with patch("folder_pairing.subprocess.Popen") as launch:
                with self.assertRaisesRegex(ValueError, "取消"):
                    service.start(cancelled=lambda: True)
                with self.assertRaisesRegex(ValueError, "找不到"):
                    service.start()
            launch.assert_not_called()
            self.assertFalse(service.status()["running"])
            self.assertFalse(service.auto_start_requested())
            self.assertFalse((root / "engine.lock").exists())

    def test_corrupt_cached_engine_is_preserved_and_never_executed(self):
        with tempfile.TemporaryDirectory(prefix="omini-pairing-damaged-") as directory:
            root = Path(directory)
            engine = root / "engine" / "2.1.7" / "syncthing.exe"
            engine.parent.mkdir(parents=True)
            engine.write_bytes(b"damaged fixture")
            service = FolderPairingService(root, local_only=True)
            with patch("folder_pairing.subprocess.Popen") as launch, patch("folder_pairing._download_archive") as download:
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    service.start()
            launch.assert_not_called()
            download.assert_not_called()
            self.assertEqual(engine.read_bytes(), b"damaged fixture")

    def test_recovery_only_contacts_an_orphan_with_its_own_loopback_listener(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = FolderPairingService(root)
            service.home.mkdir()
            (service.home / "config.xml").write_text("<configuration><gui/><options/></configuration>")
            executable = root / "syncthing.exe"
            previous = Mock(info={"name": "syncthing.exe"})
            previous.exe.return_value = str(executable)
            previous.cmdline.return_value = [str(executable), *service._serve_arguments(41234)]
            with (patch("folder_pairing.psutil.process_iter", return_value=[previous]),
                  patch("folder_pairing.requests.Session") as session):
                different = FolderPairingService(root / "other")
                previous.cmdline.return_value = [str(executable), *different._serve_arguments(41234)]
                service._release_orphaned_engine(executable)
                previous.parent.assert_not_called()
                previous.cmdline.return_value = [str(executable), *service._serve_arguments(41234)]
                with self.assertRaisesRegex(RuntimeError, "另一个程序"):
                    service._release_orphaned_engine(executable)
                previous.parent.return_value = None
                previous.net_connections.return_value = [Mock(status=psutil.CONN_LISTEN, laddr=("127.0.0.1", 41235))]
                with self.assertRaisesRegex(RuntimeError, "未监听"):
                    service._release_orphaned_engine(executable)
                session.assert_not_called()

    def test_idle_local_folder_requires_confirmation_from_each_online_peer(self):
        service = FolderPairingService(Path(tempfile.gettempdir()) / "unused-pairing-state-fixture")
        local = {"state": "idle", "needBytes": 0, "needTotalItems": 0, "needDeletes": 0}
        confirmed = {"remoteState": "valid", "completion": 100, "needBytes": 0, "needItems": 0, "needDeletes": 0}
        online = {"peer-a": {"connected": True}, "peer-b": {"connected": True}}
        peers = list(online)
        with patch.object(service, "_api", return_value=confirmed):
            self.assertEqual(service._folder_state("files", local, peers, online), "up-to-date")
            self.assertEqual(service._folder_state("files", local, peers, {}), "unconfirmed")
            self.assertEqual(service._folder_state("files", {**local, "needTotalItems": 2}, peers, online), "waiting-receive")
            offline = {**online, "peer-b": {"connected": False}}
            self.assertEqual(service._folder_state("files", local, peers, offline), "peer-offline")
        for remote, expected in (
            ({**confirmed, "needDeletes": 1}, "waiting-send"),
            ({**confirmed, "remoteState": "notSharing"}, "unconfirmed"),
            ({"completion": 100}, "unconfirmed"),
            (None, "unconfirmed"),
        ):
            with self.subTest(remote=remote), patch.object(service, "_api", side_effect=[confirmed, remote]):
                self.assertEqual(service._folder_state("files", local, peers, online), expected)

    def test_daily_schedule_uses_local_calendar_and_only_opens_once_per_date(self):
        with tempfile.TemporaryDirectory(prefix="omini-pairing-daily-") as directory:
            root = Path(directory)
            service = FolderPairingService(root)
            service.configure_sync("daily", daily_time="01:30", interval_minutes=9, scan_interval_seconds=12)
            service._sync_settings = service._read_sync_settings()
            east = timezone(timedelta(hours=8))
            west = timezone(timedelta(hours=-4))
            with patch.object(service, "_open_sync_window") as opened:
                service._schedule_tick(100, datetime(2026, 12, 2, 1, 29, tzinfo=east))
                service._schedule_tick(101, datetime(2026, 12, 2, 1, 30, tzinfo=east))
                service._schedule_tick(102, datetime(2026, 12, 2, 1, 30, 40, tzinfo=west))
                service._schedule_tick(103, datetime(2026, 12, 3, 1, 30, tzinfo=west))
                self.assertEqual([call.args for call in opened.call_args_list], [(None, 101), (None, 103)])
            reopened = FolderPairingService(root)
            self.assertEqual(reopened.sync_preferences()["scan_interval_seconds"], 12)
            reopened._sync_settings = reopened._read_sync_settings()
            with patch.object(reopened, "_open_sync_window") as opened:
                reopened._schedule_tick(104, datetime(2026, 12, 3, 1, 30, 54, tzinfo=west))
            opened.assert_not_called()

    def test_offline_shared_detection_and_legacy_manual_pause_migration(self):
        with tempfile.TemporaryDirectory(prefix="omini-pairing-existing-") as directory:
            service = FolderPairingService(Path(directory))
            self.assertEqual(service.runtime_health(), (False, ""))
            self.assertFalse(service.status()["has_shared_folders"])
            service.home.mkdir()
            path = service.home / "config.xml"
            path.write_text(
                '<configuration><gui/><options/><folder id="legacy"><device id="local"/>'
                '<paused>true</paused></folder></configuration>', encoding="utf-8",
            )
            self.assertFalse(service.has_shared_folders())
            config = ElementTree.parse(path)
            ElementTree.SubElement(config.find("folder"), "device", {"id": "peer"})
            config.write(path, encoding="utf-8")
            self.assertTrue(service.status()["has_shared_folders"])
            service.configure_sync("automatic", scan_interval_seconds=21)
            service._sync_settings = service._read_sync_settings()
            service._configure(Path("unused"))
            self.assertEqual(service._read_sync_settings()["manually_paused"], ["legacy"])
            folder = ElementTree.parse(path).find("folder")
            self.assertEqual(folder.findtext("paused"), "true")
            self.assertEqual(folder.get("rescanIntervalS"), "21")

    def test_unconfirmed_opening_stops_engine_instead_of_allowing_unscheduled_transfers(self):
        with tempfile.TemporaryDirectory(prefix="omini-pairing-unconfirmed-") as directory:
            service = FolderPairingService(Path(directory))
            service.configure_sync("interval")
            service._sync_settings = service._read_sync_settings()
            service._scheduler_stop.clear()
            config = {"folders": [{"id": "shared", "paused": True}]}
            with (patch.object(service, "_api", side_effect=[config, RuntimeError("lost response")]),
                  patch.object(service, "_release_process") as released):
                with self.assertRaisesRegex(RuntimeError, "lost response"):
                    service.sync_now("shared")
            self.assertEqual(service.runtime_health(), (False, "lost response"))
            released.assert_called_once()


_SYNCTHING = os.environ.get("OMINI_TEST_SYNCTHING", "")


@unittest.skipUnless(_SYNCTHING and Path(_SYNCTHING).is_file(), "set OMINI_TEST_SYNCTHING to a verified Syncthing executable")
class FolderPairingIntegrationTests(unittest.TestCase):
    def wait_for(self, condition, label, timeout=45):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            if condition():
                return
            sleep(0.15)
        self.fail(label)

    @unittest.skipUnless(os.name == "nt", "Windows reparents an orphan differently from Unix")
    def test_abrupt_toolbox_exit_recovers_original_identity_despite_stale_gui_port(self):
        with tempfile.TemporaryDirectory(prefix="omini-pairing-orphan-") as directory:
            root = Path(directory)
            code = (
                "import json, os, sys\n"
                "from pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "from folder_pairing import FolderPairingService\n"
                "service = FolderPairingService(Path(sys.argv[2]), executable=sys.argv[3], local_only=True)\n"
                "status = service.start()\n"
                "print(json.dumps([service._process.pid, status['device_id'], service.gui_port]), flush=True)\n"
                "os._exit(0)\n"
            )
            started = subprocess.run(
                [sys.executable, "-c", code, str(Path(__file__).resolve().parents[1] / "src"), directory, _SYNCTHING],
                capture_output=True, text=True, timeout=30, check=True,
            )
            pid, device_id, old_port = json.loads(started.stdout)
            orphan = psutil.Process(pid)
            service = FolderPairingService(root, executable=_SYNCTHING, local_only=True)
            try:
                config_path = service.home / "config.xml"
                tree = ElementTree.parse(config_path)
                tree.find("gui/address").text = f"127.0.0.1:{old_port % 65535 + 1}"
                tree.write(config_path, encoding="utf-8", xml_declaration=True)
                self.assertEqual(service.start()["device_id"], device_id)
                self.assertFalse(orphan.is_running())
                self.assertNotEqual(pid, service._process.pid)
            finally:
                service.stop()
                if orphan.is_running():
                    orphan.kill()
                    orphan.wait(5)

    def test_real_dual_peer_invite_bidirectional_catchup_pause_and_unpair(self):
        with tempfile.TemporaryDirectory(prefix="omini-pairing-e2e-") as directory:
            root = Path(directory)
            first = FolderPairingService(root / "instance-a", executable=_SYNCTHING, local_only=True)
            second = FolderPairingService(root / "instance-b", executable=_SYNCTHING, local_only=True)
            share_a, receive_parent = root / "share-a", root / "receive"
            share_a.mkdir()
            receive_parent.mkdir()
            (receive_parent / "Example").mkdir()
            (receive_parent / "private.txt").write_text("outside this share")
            (share_a / "from-a.txt").write_text("first peer", encoding="utf-8")
            try:
                state_a, state_b = first.start(), second.start()
                self.assertEqual(state_a["folders"], [])
                self.assertEqual(state_b["folders"], [])
                self.assertFalse(state_a["has_shared_folders"])
                self.assertTrue(second.auto_start_requested())
                id_a, id_b = state_a["device_id"], state_b["device_id"]
                self.assertNotEqual(id_a, id_b)
                self.assertNotEqual(first.gui_port, second.gui_port)
                with requests.Session() as session:
                    session.trust_env = False
                    denied = session.get(f"http://127.0.0.1:{first.gui_port}/rest/system/status", timeout=2)
                    self.assertIn(denied.status_code, (401, 403))
                with self.assertRaises(RuntimeError):
                    FolderPairingService(first.root, executable=_SYNCTHING, local_only=True).start()

                first.pair(id_b, share_a, "project-files", label="Example",
                           address=f"tcp://127.0.0.1:{second.listen_port}")
                second.add_device(id_a, address=f"tcp://127.0.0.1:{first.listen_port}")
                self.wait_for(lambda: any(row["folder_id"] == "project-files" and row["device_id"] == id_a
                                          for row in second.status()["pending"]), "pending folder offer")
                share_b = preview_receive_folder(receive_parent, "project-files", "Example")
                self.assertEqual(share_b, receive_parent / "Example (2)")
                second.accept_folder(id_a, "project-files", share_b, create=True)
                (share_b / "from-b.txt").write_text("second peer", encoding="utf-8")
                self.wait_for(lambda: (share_a / "from-b.txt").is_file() and (share_b / "from-a.txt").is_file(),
                              "initial transfer in both directions")
                self.assertEqual((share_a / "from-b.txt").read_text(encoding="utf-8"), "second peer")
                self.assertEqual((share_b / "from-a.txt").read_text(encoding="utf-8"), "first peer")
                self.assertTrue(any(row["connected"] for row in first.status()["devices"]))
                self.wait_for(lambda: all(service.status()["folders"][0]["state"] == "up-to-date"
                                          for service in (first, second)), "both peers report completion")
                self.assertFalse((share_a / "private.txt").exists())
                self.assertEqual(list((receive_parent / "Example").iterdir()), [])

                with self.assertRaisesRegex(ValueError, "另一个目录"):
                    first.pair(id_b, share_b, "project-files")
                second.set_folder_paused("project-files", True)
                self.assertTrue(second.status()["folders"][0]["paused"])
                second.set_folder_paused("project-files", False)
                self.assertFalse(second.status()["folders"][0]["paused"])

                second.stop()
                self.assertFalse(second.status()["running"])
                self.assertTrue(second.status()["has_shared_folders"])
                self.assertTrue(second.auto_start_requested())
                (share_a / "offline-change.txt").write_text("written while peer offline", encoding="utf-8")
                first.scan("project-files")
                self.assertFalse((share_b / "offline-change.txt").exists())
                self.wait_for(lambda: first.status()["folders"][0]["state"] == "peer-offline",
                              "offline peer is not reported as synced")
                reopened = FolderPairingService(second.root, executable=_SYNCTHING,
                                                listen_port=second.listen_port, local_only=True)
                self.assertTrue(reopened.auto_start_requested())
                self.assertEqual(reopened.start(remember=False)["device_id"], id_b)
                second = reopened
                self.wait_for(lambda: (share_b / "offline-change.txt").is_file(), "offline changes caught up")
                self.assertEqual((share_b / "offline-change.txt").read_text(encoding="utf-8"), "written while peer offline")
                self.wait_for(lambda: first.status()["folders"][0]["state"] == "up-to-date",
                              "sender confirmed the reconnected peer caught up")

                second.remove_folder("project-files")
                self.assertEqual(second.status()["folders"], [])
                self.assertFalse(second.status()["has_shared_folders"])
                self.assertTrue((share_b / "from-a.txt").is_file())
                self.assertTrue((share_b / "from-b.txt").is_file())
                second.stop(remember=True)
                self.assertFalse(FolderPairingService(second.root).auto_start_requested())
            finally:
                second.stop()
                first.stop()

    def test_scheduled_mode_blocks_both_directions_outside_windows(self):
        with tempfile.TemporaryDirectory(prefix="omini-pairing-scheduled-") as directory:
            root = Path(directory)
            first = FolderPairingService(root / "instance-a", executable=_SYNCTHING, local_only=True)
            second = FolderPairingService(root / "instance-b", executable=_SYNCTHING, local_only=True)
            share_a, share_b = root / "share-a", root / "share-b"
            share_a.mkdir()
            share_b.mkdir()
            (share_a / "a.txt").write_text("first window sends this", encoding="utf-8")
            (share_b / "b.txt").write_text("first window receives this", encoding="utf-8")
            first.configure_sync("interval", interval_minutes=9)
            try:
                id_a, id_b = first.start()["device_id"], second.start()["device_id"]
                with self.assertRaisesRegex(RuntimeError, "另一个工具箱"):
                    FolderPairingService(first.root).configure_sync("automatic")
                identifier = first.share_new_folder(id_b, share_a, address=f"tcp://127.0.0.1:{second.listen_port}")
                self.assertEqual(first.share_new_folder(id_b, share_a), identifier)
                second.add_device(id_a, address=f"tcp://127.0.0.1:{first.listen_port}")
                self.wait_for(lambda: any(row["folder_id"] == identifier for row in second.status()["pending"]),
                              "scheduled sender still advertises its folder offer")
                second.accept_folder(id_a, identifier, share_b)
                self.assertEqual(first.status()["folders"][0]["state"], "scheduled-waiting")
                sleep(1)
                self.assertFalse((share_b / "a.txt").exists())
                self.assertFalse((share_a / "b.txt").exists())
                with patch("folder_pairing._SYNC_WINDOW_SECONDS", 10):
                    with first._guard:
                        first._next_interval = monotonic()
                    self.wait_for(lambda: (share_b / "a.txt").exists() and (share_a / "b.txt").exists(),
                                  "scheduled window transfers both ways")
                    self.wait_for(lambda: first.status()["folders"][0]["state"] == "scheduled-waiting",
                                  "engine pauses after the scheduled window")
                    (share_b / "later.txt").write_text("wait for manual action", encoding="utf-8")
                    second.sync_now(identifier)
                    sleep(1)
                    self.assertFalse((share_a / "later.txt").exists())
                    first.sync_now(identifier)
                    self.wait_for(lambda: (share_a / "later.txt").exists(), "immediate sync overrides a closed window")

                    first.configure_sync("interval", interval_minutes=10)
                    second.configure_sync("interval", interval_minutes=10)
                    (share_a / "overlap-a.txt").write_text("from A", encoding="utf-8")
                    (share_b / "overlap-b.txt").write_text("from B", encoding="utf-8")
                    first.sync_now(identifier)
                    sleep(1)
                    self.assertFalse((share_b / "overlap-a.txt").exists())
                    self.assertFalse((share_a / "overlap-b.txt").exists())
                    second.sync_now(identifier)
                    self.wait_for(lambda: (share_b / "overlap-a.txt").exists() and (share_a / "overlap-b.txt").exists(),
                                  "two scheduled peers transfer only in overlapping windows")

                    first.stop(remember=True)
                    (share_b / "scheduled-restart.txt").write_text("still waiting", encoding="utf-8")
                    second.sync_now(identifier)
                    reopened = FolderPairingService(first.root, executable=_SYNCTHING,
                                                    listen_port=first.listen_port, local_only=True)
                    first = reopened
                    self.assertTrue(first.has_shared_folders())
                    self.assertFalse(first.auto_start_requested())
                    state = first.start(remember=False)
                    self.assertEqual(state["device_id"], id_a)
                    self.assertEqual(state["folders"][0]["state"], "scheduled-waiting")
                    self.assertTrue(first._api("GET", "config")["folders"][0]["paused"])
                    sleep(1)
                    self.assertFalse((share_a / "scheduled-restart.txt").exists())
                    second.sync_now(identifier)
                    first.sync_now()
                    self.wait_for(lambda: (share_a / "scheduled-restart.txt").exists(),
                                  "on-demand start and immediate sync still transfer")
                    self.assertFalse(first.auto_start_requested())
                first.set_folder_paused(identifier, True)
                first.configure_sync("automatic", scan_interval_seconds=23)
                folder = first._api("GET", "config")["folders"][0]
                self.assertTrue(folder["fsWatcherEnabled"])
                self.assertEqual(folder["rescanIntervalS"], 23)
                self.assertTrue(folder["paused"])
            finally:
                second.stop()
                first.stop()
