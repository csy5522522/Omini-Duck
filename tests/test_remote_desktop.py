"""RustDesk handoff and first-run configuration using local fixtures."""
import base64
import hashlib
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import tomllib
from PySide6.QtWidgets import QApplication

import remote_desktop as module
from remote_desktop_window import EmbeddedRemoteDesktop, _AttachedWindow, _NativeWindow

PUBLIC_KEY = base64.b64encode(b"\xff" * 32).decode("ascii")


class RemoteDesktopTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="omini-rustdesk-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.native = self.root / "native" / "RustDesk"
        self.desktop = module.RemoteDesktop(self.root / "omini")
        self.client = self.desktop._cached_client
        self.settings = self.desktop.save_settings("assist.example.test", "", PUBLIC_KEY)

    def test_settings_are_public_and_native_import_matches_upstream_format(self):
        self.assertEqual(self.desktop.load_settings(), self.settings)
        self.assertEqual(self.settings.id_server, "assist.example.test:21116")
        self.assertEqual(self.settings.relay_server, "assist.example.test:21117")
        imported = json.loads(base64.urlsafe_b64decode(self.desktop.native_settings_text()[::-1]))
        self.assertEqual(imported, {"host": self.settings.id_server, "relay": self.settings.relay_server,
                                    "api": "", "key": PUBLIC_KEY})
        for endpoint, key in (("public", PUBLIC_KEY), ("host@public", PUBLIC_KEY), ("https://host", PUBLIC_KEY),
                              ("host:0", PUBLIC_KEY), ("host:22", "not-a-key")):
            with self.subTest(endpoint=endpoint, key=key), self.assertRaises(ValueError):
                self.desktop.save_settings(endpoint, "", key)
        self.assertEqual(self.desktop.load_settings(), self.settings)

    def test_import_reads_a_separate_settings_file_without_publishing_it(self):
        file = self.root / "shared.json"
        file.write_text(json.dumps({"id_server": "other.example.test", "public_key": PUBLIC_KEY}), encoding="utf-8")
        imported = module.RemoteDesktopSettings.from_file(file)
        self.assertEqual(imported.id_server, "other.example.test:21116")
        self.assertEqual(self.desktop.load_settings(), self.settings)

    def test_customer_package_selects_one_remote_network_and_ships_only_public_fields(self):
        from release_packaging import copy_device_services

        source = self.root / "operator.json"
        source.write_text(json.dumps({
            "pairing_url": "https://pair.example.test/", "extra": "operator-only",
            "remote_desktop": {"id_server": "customers.example.test", "public_key": PUBLIC_KEY, "extra": "private"},
        }), encoding="utf-8")
        destination = self.root / "bundle"
        destination.mkdir()
        copy_device_services(source, destination)
        bundled = json.loads((destination / "device-services.json").read_text(encoding="utf-8"))
        self.assertEqual(set(bundled), {"pairing_url", "remote_desktop"})
        self.assertEqual(set(bundled["remote_desktop"]), {"id_server", "relay_server", "public_key"})
        with patch("device_services.RESOURCE_ROOT", destination):
            self.assertEqual(self.desktop.load_settings().id_server, "customers.example.test:21116")
        self.assertEqual(self.desktop.load_settings(), self.settings)

    def test_attended_launch_uses_one_uri_without_touching_native_profile(self):
        with patch.object(self.desktop, "find_client", return_value=self.client), \
                patch.object(module, "_windows_process_images", return_value=[]), \
                patch.object(subprocess, "Popen", return_value=Mock(pid=42)) as launch:
            self.assertEqual(self.desktop.connect("123 456 789"), 42)
            executable, uri = launch.call_args.args[0]
            self.assertEqual(Path(executable), self.client)
            parsed = urlsplit(uri)
            self.assertEqual((parsed.scheme, parsed.netloc), ("rustdesk", "connect"))
            self.assertEqual(parsed.path, "/123456789/r@assist.example.test:21116")
            self.assertEqual(parse_qs(parsed.query), {"key": [PUBLIC_KEY], "request-approval": ["true"]})
            self.assertFalse(self.native.exists())
            with self.assertRaises(ValueError):
                self.desktop.connect("123456789@public")
            launch.assert_called_once()

    def test_one_time_code_authenticates_without_an_approval_request(self):
        with patch.object(self.desktop, "_require_client", return_value=self.client):
            request = self.desktop.session_request("123456789", code="000 432")
            query = parse_qs(urlsplit(request.uri).query)
            self.assertEqual(query, {"key": [PUBLIC_KEY], "password": ["000432"]})
            self.assertNotIn("000432", repr(request))
            with self.assertRaises(ValueError):
                self.desktop.session_request("123456789", code="code&request-approval=true")

    def test_packaged_receiver_alias_reuses_engine_with_expected_network_and_policy(self):
        from release_packaging import copy_device_services

        remote = self.settings.to_mapping()
        remote["receiver_aliases"] = [{
            "id_server": "OLD.example.test", "relay_server": "old-relay.example.test", "extra": "operator-only",
        }]
        source = self.root / "deployment.json"
        source.write_text(json.dumps({"pairing_url": "https://pair.example.test", "remote_desktop": remote}))
        bundle = self.root / "bundle"
        bundle.mkdir()
        copy_device_services(source, bundle)
        public = json.loads((bundle / "device-services.json").read_text(encoding="utf-8"))
        legacy = {"id_server": "old.example.test:21116", "relay_server": "old-relay.example.test:21117"}
        self.assertEqual(public["remote_desktop"]["receiver_aliases"], [legacy])
        config = self.native / "config" / "RustDesk2.toml"
        config.parent.mkdir(parents=True)
        old = module.RemoteDesktopSettings(**legacy, public_key=PUBLIC_KEY)
        options = module._receiver_options(old)
        original = module._merge_receiver_options(b"", options)
        config.write_bytes(original)
        with patch("device_services.RESOURCE_ROOT", bundle), \
                patch.object(self.desktop, "_require_client", return_value=self.client), \
                patch.object(module, "_native_profile", return_value=self.native), \
                patch.object(module, "_running_client_paths", return_value=[str(self.client)]), \
                patch.object(subprocess, "Popen") as launch, \
                patch.object(self.desktop, "_read_client_id", return_value=Mock(stdout=b"123456789", returncode=0)):
            self.assertEqual(self.desktop.prepare_receiver(), 0)
            self.assertEqual(self.desktop.get_local_id(), "123456789")
            self.assertEqual(config.read_bytes(), original)
            self.assertEqual(self.desktop.session_request("987654321").server, self.settings.id_server)
            for overrides in ({"key": base64.b64encode(b"x" * 32).decode("ascii")}, {"approve-mode": "password"},
                              {"verification-method": "use-both-passwords"},
                              {"relay-server": self.settings.relay_server}, {"custom-rendezvous-server": "other.test"},
                              {"custom-rendezvous-server": "old.example.test:21115"}):
                with self.subTest(overrides=overrides):
                    changed = module._merge_receiver_options(b"", {**options, **overrides})
                    config.write_bytes(changed)
                    with self.assertRaises(module.ReceiverConfigurationRequired):
                        self.desktop.prepare_receiver()
                    with self.assertRaises(module.ReceiverInUse):
                        self.desktop.prepare_receiver(allow_reconfigure=True)
                    with self.assertRaises(ValueError):
                        self.desktop.get_local_id()
                    self.assertEqual(config.read_bytes(), changed)
            launch.assert_not_called()

    def test_verified_portable_runner_build_metadata_passes_version_gate(self):
        running = self.root / "RustDesk.exe"
        running.touch()
        with patch.object(module, "_windows_installer_metadata", return_value=("RustDesk", "1.5.3+71")), \
                patch.object(module, "_windows_process_images", return_value=[str(running)]):
            self.assertEqual(module._client_version(running), (1, 5, 3))
            module._check_running_client()

    def test_embedded_session_only_matches_the_requested_peer_and_server(self):
        with patch.object(self.desktop, "_require_client", return_value=self.client):
            request = self.desktop.session_request("123456789")
        for label in ("123456789", "123456789/r@assist.example.test:21116?key=public@peer-host"):
            caption = f"{label} - Remote Desktop - RustDesk"
            self.assertTrue(_NativeWindow(1, 25, 42, caption).matches(request))
        for caption in (
            "RustDesk", "RustDesk - Connection Manager", "123456789 - File Transfer - RustDesk",
            "1234567890/r@assist.example.test:21116 - Remote Desktop - RustDesk",
            "123456789/r@other.example.test:21116 - Remote Desktop - RustDesk",
            "123456789/r@assist.example.test:211160 - Remote Desktop - RustDesk",
        ):
            with self.subTest(caption=caption):
                self.assertFalse(_NativeWindow(1, 25, 42, caption).matches(request))

    def test_unknown_or_older_running_client_is_left_alone(self):
        with patch.object(self.desktop, "find_client", return_value=self.client), \
                patch.object(module, "_windows_process_images", return_value=["RustDesk.exe"]), \
                patch.object(module, "_client_version", return_value=(1, 4, 9)), \
                patch.object(subprocess, "Popen") as launch:
            with self.assertRaisesRegex(ValueError, "一次性批准"):
                self.desktop.connect("123456789")
            launch.assert_not_called()

    def test_native_settings_are_only_seeded_for_new_portable_profile(self):
        with patch.object(self.desktop, "_require_client", return_value=self.client), \
                patch.object(module, "_client_candidates", return_value=[]), \
                patch.object(module, "_running_client_paths", return_value=[]), \
                patch.object(module, "_native_profile", return_value=self.native), \
                patch.object(self.desktop, "_start_receiver", return_value=17) as launch:
            self.assertEqual(self.desktop.prepare_receiver(), 17)
            startup = self.native / "config" / "RustDesk2.toml"
            text = startup.read_bytes()
            self.assertEqual(tomllib.loads(text.decode())["options"],
                             {"custom-rendezvous-server": self.settings.id_server,
                              "relay-server": self.settings.relay_server,
                              "key": PUBLIC_KEY, "approve-mode": "password-click",
                              "verification-method": "use-temporary-password", "temporary-password-length": "6",
                              "allow-numeric-one-time-password": "Y"})
            self.assertEqual(self.desktop.prepare_receiver(), 17)
            self.assertEqual(startup.read_bytes(), text)
            self.desktop.save_settings("another.example.test", "", PUBLIC_KEY)
            with self.assertRaisesRegex(ValueError, "已有本机设置"):
                self.desktop.prepare_receiver()
            self.assertEqual(startup.read_bytes(), text)
            self.assertEqual(launch.call_count, 2)
            self.assertTrue(all(call.args == (self.client,) for call in launch.call_args_list))

    def test_reconfigure_preserves_unrelated_native_settings_and_requires_consent(self):
        config = self.native / "config" / "RustDesk2.toml"
        config.parent.mkdir(parents=True)
        original = (b"rendezvous_server = 'old.example.test:21116'\r\n"
                    b"[options]\r\ncustom-rendezvous-server = 'old.example.test'\r\n"
                    b"approve-mode = 'password'\r\nallow-file-transfer = 'N'\r\n"
                    b"[other]\r\nname = 'keep'\r\n")
        config.write_bytes(original)
        with patch.object(self.desktop, "_require_client", return_value=self.client), \
                patch.object(module, "_native_profile", return_value=self.native), \
                patch.object(module, "_running_client_paths", return_value=[]) as running, \
                patch.object(self.desktop, "_start_receiver", return_value=17) as launch:
            with self.assertRaises(module.ReceiverConfigurationRequired):
                self.desktop.prepare_receiver()
            running.return_value = [str(self.client)]
            with self.assertRaisesRegex(ValueError, "正在运行"):
                self.desktop.prepare_receiver(allow_reconfigure=True)
            self.assertEqual(config.read_bytes(), original)
            running.return_value = []
            self.assertEqual(self.desktop.prepare_receiver(allow_reconfigure=True), 17)
            updated = tomllib.loads(config.read_text(encoding="utf-8"))
            self.assertEqual(updated["rendezvous_server"], "old.example.test:21116")
            self.assertEqual(updated["other"]["name"], "keep")
            self.assertEqual(updated["options"]["allow-file-transfer"], "N")
            self.assertEqual(updated["options"]["approve-mode"], "password-click")
            self.assertEqual(updated["options"]["verification-method"], "use-temporary-password")
            self.assertEqual(updated["options"]["custom-rendezvous-server"], self.settings.id_server)
            launch.assert_called_once_with(self.client)

    def test_receiver_launches_once_and_stops_only_its_own_background_process(self):
        runtime = self.root / "rustdesk.exe"
        process = Mock(pid=415, poll=Mock(return_value=None))
        with patch.object(module, "_portable_runtime", return_value=runtime), \
                patch.object(module, "_portable_runtime_is_verified", return_value=True), \
                patch.object(module, "_running_client_paths", return_value=[]) as running, \
                patch.object(subprocess, "Popen", return_value=process) as spawn:
            self.assertEqual(self.desktop._start_receiver(self.client), 415)
            self.assertEqual(self.desktop._start_receiver(self.client), 415)
            spawn.assert_called_once()
            self.assertEqual(spawn.call_args.args[0], [str(runtime), "--server"])
            self.desktop.stop_receiver()
            process.terminate.assert_called_once()
            running.return_value = [str(runtime)]
            self.assertEqual(self.desktop._start_receiver(self.client), 0)
            self.desktop.stop_receiver()
            process.terminate.assert_called_once()
            spawn.assert_called_once()

    def test_local_id_requires_the_expected_native_server_and_receiver_policy(self):
        with patch.object(self.desktop, "_require_client", return_value=self.client), \
                patch.object(module, "_client_candidates", return_value=[]), \
                patch.object(module, "_running_client_paths", return_value=[]), \
                patch.object(module, "_native_profile", return_value=self.native), \
                patch.object(self.desktop, "_start_receiver"), \
                patch.object(subprocess, "run", return_value=Mock(stdout=b"123456789\r\n", returncode=0)) as run:
            with self.assertRaisesRegex(ValueError, "网络设置"):
                self.desktop.get_local_id()
            run.assert_not_called()
            self.desktop.prepare_receiver()
            self.assertEqual(self.desktop.get_local_id(), "123456789")
            self.assertEqual(run.call_args.args[0], [str(self.client), "--get-id"])
            config = self.native / "config" / "RustDesk2.toml"
            changed = config.read_text(encoding="utf-8").replace('approve-mode = "password-click"', 'approve-mode = "click"')
            config.write_text(changed, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "接收方式"):
                self.desktop.get_local_id()

    def test_download_validates_hash_and_does_not_leave_partial_files(self):
        body = b"MZstateless-fixture"
        digest = hashlib.sha256(body).hexdigest()
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.iter_content.return_value = [body]
        with patch.object(module.requests, "get", return_value=response) as fetch, \
                patch.object(module, "_CLIENT_SIZE", len(body)):
            with self.assertRaisesRegex(ValueError, "校验失败"):
                module._download_client(self.client, None, None)
            self.assertEqual(list(self.client.parent.iterdir()), [])
            with patch.object(module, "_CLIENT_SHA256", digest):
                module._download_client(self.client, None, None)
            self.assertEqual(self.client.read_bytes(), body)
            self.assertEqual(list(self.client.parent.iterdir()), [self.client])
            self.assertTrue(all(call.args[0] == module._CLIENT_URL for call in fetch.call_args_list))


class EmbeddedSessionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.host = EmbeddedRemoteDesktop()
        fixed_view = patch("remote_desktop_window._prepare_fixed_view")
        self.configure_view = fixed_view.start()
        self.addCleanup(fixed_view.stop)
        self.addCleanup(self.host.deleteLater)
        self.addCleanup(self.host._shutdown)
        self.native = self.host._native = Mock()
        self.remote = Mock()
        self.request = self.remote.session_request.return_value = module.RemoteDesktopRequest(
            Path(sys.executable), (Path(sys.executable),), "123456789", "relay.test:21116", "fixture"
        )
        self.window = _NativeWindow(71, 27, 39, "123456789 - Remote Desktop - RustDesk")
        self.native.remote_windows.return_value = []
        self.native.owner_exited.return_value = False
        self.native.is_target.return_value = True
        self.native.is_visible.return_value = True
        self.native.close.return_value = True
        self.native.watch_owner.return_value = 91
        self.native.attach.side_effect = lambda window, parent: _AttachedWindow(window, parent, 0, 0, (0, 0, 90, 60))
        self.results, self.active, self.messages = [], [], []
        self.host.session_result.connect(self.results.append)
        self.host.session_changed.connect(self.active.append)
        self.host.status_changed.connect(self.messages.append)
        self.now = 100
        timer = patch("remote_desktop_window.monotonic", side_effect=lambda: self.now)
        timer.start()
        self.addCleanup(timer.stop)

    def start(self):
        self.host.start(self.remote, self.request.peer_id)
        self.host._timer.stop()

    def attach(self):
        self.start()
        self.native.remote_windows.return_value = [self.window]
        self.host._poll()
        self.assertIsNotNone(self.host._attached)

    def test_failed_post_keeps_ownership_and_retry_waits_for_the_actual_gui(self):
        self.attach()
        self.configure_view.assert_called_once_with(self.request)
        self.native.close.return_value = False
        self.host.close_session()
        self.assertIn("未送达", self.messages[-1])
        self.assertTrue(self.host.is_active())
        self.assertEqual(self.results, [])
        self.native.close.return_value = True
        self.host.close_session()
        self.now += 7
        self.host._poll()
        self.assertIn("尚未确认", self.messages[-1])
        self.assertEqual(self.active, [True])
        self.native.owner_exited.return_value = True
        self.host._poll()
        self.assertEqual(self.results, ["远程会话已断开。"])
        self.assertEqual(self.active, [True, False])
        self.native.close_handle.assert_called_once_with(91)
        self.native.close.assert_called_with(self.window)

    def test_cancel_before_window_waits_past_both_timeouts_and_closes_late_matching_window_once(self):
        self.start()
        self.host.close_session()
        self.native.remote_windows.return_value = [_NativeWindow(72, 28, 40, "987654321 - Remote Desktop - RustDesk")]
        self.now += 30
        self.host._poll()
        self.assertEqual(self.active, [True])
        self.native.close.assert_not_called()
        self.native.remote_windows.return_value.append(self.window)
        self.host._poll()
        self.host._poll()
        self.native.close.assert_called_once_with(self.window)
        self.native.attach.assert_not_called()
        self.assertEqual(self.results, [])
        self.native.owner_exited.return_value = True
        self.host._poll()
        self.assertIn("已断开", self.results[-1])

    def test_hidden_reparented_or_reused_window_is_neither_resized_nor_closed(self):
        self.attach()
        for visible, matches in ((False, True), (True, False)):
            with self.subTest(visible=visible, matches=matches):
                self.native.is_visible.return_value = visible
                self.native.is_target.return_value = matches
                self.host._poll()
                self.host.close_session()
                self.assertTrue(self.host.is_active())
                self.assertEqual(self.results, [])
                self.native.close.assert_not_called()
                self.native.resize.assert_not_called()
        self.host.handoff()
        self.assertIn("停止跟踪", self.results[-1])
        self.assertNotIn("已断开", self.results[-1])
        self.native.detach.assert_called_once()

    def test_hidden_preexisting_window_is_not_claimed_when_it_reappears(self):
        self.native.remote_windows.return_value = [self.window]
        self.native.is_visible.return_value = False
        self.start()
        self.native.is_visible.return_value = True
        self.now += 25
        self.host._poll()
        self.host.close_session()
        self.host._poll()
        self.native.watch_owner.assert_not_called()
        self.native.close.assert_not_called()
        self.assertTrue(self.host.is_active())

    def test_ambiguous_candidates_are_never_taken_over_when_one_of_them_later_disappears(self):
        self.start()
        self.host.close_session()
        other = _NativeWindow(72, 28, 40, self.window.title)
        self.native.remote_windows.return_value = [self.window, other]
        self.host._poll()
        self.native.remote_windows.return_value = [other]
        self.host._poll()
        self.native.close.assert_not_called()
        self.assertTrue(self.host.is_active())

    def test_switched_tab_cannot_be_closed_by_switching_back_to_original_title(self):
        self.attach()
        self.native.is_target.return_value = False
        self.host._poll()
        self.native.is_target.return_value = True
        self.host.close_session()
        self.native.close.assert_not_called()
        self.assertTrue(self.host.is_active())

    def test_failed_embed_requests_close_but_external_shutdown_never_claims_success(self):
        self.start()
        self.native.remote_windows.return_value = [self.window]
        self.native.attach.side_effect = OSError("embed failed")
        self.host._poll()
        self.native.close.assert_called_once_with(self.window)
        self.assertTrue(self.host.is_active())
        self.host._shutdown()
        self.assertEqual(self.results, [])
        self.assertEqual(self.active, [True])

    def test_unsuccessful_handoff_keeps_tracking_the_window(self):
        self.attach()
        self.native.close.return_value = False
        self.host.close_session()
        self.native.detach.side_effect = OSError("busy")
        self.host.handoff()
        self.assertTrue(self.host.is_active())
        self.assertEqual(self.results, [])

    @unittest.skipUnless(sys.platform == "win32", "Win32 process/window evidence")
    def test_native_hidden_window_does_not_end_session_until_its_owner_exits(self):
        from remote_desktop_window import _Win32

        if self.qt.platformName() != "windows":
            self.skipTest("Embedding a real Win32 HWND requires the Qt Windows platform plugin.")
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "exit"
            # The fixture emulates a shared GUI that hides its peer window
            # on WM_CLOSE but continues running until separately released.
            script = """
import pathlib, sys, tkinter
root = tkinter.Tk()
root.geometry('1x1+0+0')
root.title('123456789 - Remote Desktop - RustDesk')
root.protocol('WM_DELETE_WINDOW', root.withdraw)
def poll():
    if pathlib.Path(sys.argv[1]).exists():
        root.destroy()
    else:
        root.after(20, poll)
root.after(20, poll)
root.mainloop()
"""
            self.host._native = native = _Win32()
            children = []

            def launch(_):
                children.append(subprocess.Popen([sys.executable, "-c", script, str(marker)]))
                return 1  # URI launcher, deliberately different from the GUI owner

            def wait_for(check):
                deadline = time.monotonic() + 8
                while not check():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.03)

            self.remote.start_session.side_effect = launch
            try:
                self.start()
                wait_for(lambda: any(native.is_visible(w.handle) for w in native.remote_windows(self.request)))
                self.host._poll()
                self.assertEqual(self.host._window.pid, children[0].pid)
                self.assertEqual(native.get_parent(self.host._window.handle), int(self.host.winId()))
                self.host.close_session()
                wait_for(lambda: not native.is_visible(self.host._window.handle))
                self.now += 15
                self.host._poll()
                self.assertTrue(self.host.is_active())
                self.assertEqual(self.results, [])
                self.assertFalse(native.get_parent(self.host._window.handle))
                marker.touch()
                children[0].wait(5)
                self.host._poll()
                self.assertEqual(self.results, ["远程会话已断开。"])
            finally:
                marker.touch()
                for child in children:
                    child.wait(5)
