"""Folder pairing unit checks and an opt-in integration against two real engines."""
from pathlib import Path
import os
import tempfile
from time import monotonic, sleep
import unittest
from unittest.mock import patch

import requests

from folder_pairing import FolderPairingService, _device_address, _device_id, _folder_id


class FolderPairingTests(unittest.TestCase):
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

    def test_real_dual_peer_invite_bidirectional_catchup_pause_and_unpair(self):
        with tempfile.TemporaryDirectory(prefix="omini-pairing-e2e-") as directory:
            root = Path(directory)
            first = FolderPairingService(root / "instance-a", executable=_SYNCTHING, local_only=True)
            second = FolderPairingService(root / "instance-b", executable=_SYNCTHING, local_only=True)
            share_a, share_b = root / "share-a", root / "share-b"
            share_a.mkdir()
            share_b.mkdir()
            (share_a / "from-a.txt").write_text("first peer", encoding="utf-8")
            (share_b / "from-b.txt").write_text("second peer", encoding="utf-8")
            try:
                state_a, state_b = first.start(), second.start()
                self.assertEqual(state_a["folders"], [])
                self.assertEqual(state_b["folders"], [])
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
                second.accept_folder(id_a, "project-files", share_b)
                self.wait_for(lambda: (share_a / "from-b.txt").is_file() and (share_b / "from-a.txt").is_file(),
                              "initial transfer in both directions")
                self.assertEqual((share_a / "from-b.txt").read_text(encoding="utf-8"), "second peer")
                self.assertEqual((share_b / "from-a.txt").read_text(encoding="utf-8"), "first peer")
                self.assertTrue(any(row["connected"] for row in first.status()["devices"]))
                self.wait_for(lambda: all(service.status()["folders"][0]["state"] == "up-to-date"
                                          for service in (first, second)), "both peers report completion")

                with self.assertRaisesRegex(ValueError, "另一个目录"):
                    first.pair(id_b, share_b, "project-files")
                second.set_folder_paused("project-files", True)
                self.assertTrue(second.status()["folders"][0]["paused"])
                second.set_folder_paused("project-files", False)
                self.assertFalse(second.status()["folders"][0]["paused"])

                second.stop()
                self.assertFalse(second.status()["running"])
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
                self.assertTrue((share_b / "from-a.txt").is_file())
                self.assertTrue((share_b / "from-b.txt").is_file())
                second.stop(remember=True)
                self.assertFalse(FolderPairingService(second.root).auto_start_requested())
            finally:
                second.stop()
                first.stop()
