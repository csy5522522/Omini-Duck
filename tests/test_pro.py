import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication

from pro_tunnel import authenticate, connect_service
from pro_device import CODES, generate_pair, load_codes, save_codes, stage_codes, validate
from pro_pages import TunnelPage
from pro_video import canonical_video, command, cookie_copy
from updater import ProUpdater, UpdateError


class ProTests(unittest.TestCase):
    def test_share_text(self):
        self.assertEqual(canonical_video("分享 https://www.bilibili.com/video/BV13x41117TL?p=2&foo=123 结束"),
                         "https://www.bilibili.com/video/BV13x41117TL?p=2")
        self.assertEqual(canonical_video("https://www.douyin.com/user/test?modal_id=6961737553342991651"),
                         "https://www.douyin.com/video/6961737553342991651")
        with self.assertRaises(ValueError):
            canonical_video("https://evilbilibili.com/video/BV13x41117TL")

    def test_short_link_redirects(self):
        request = MagicMock()
        response = request.return_value.__enter__.return_value
        response.is_redirect = True
        response.headers = {"Location": "https://www.iesdouyin.com/share/video/6961737553342991651/"}
        self.assertEqual(canonical_video("https://v.douyin.com/abc/", request),
                         "https://www.douyin.com/video/6961737553342991651")
        response.headers["Location"] = "http://127.0.0.1:80/private"
        with self.assertRaises(ValueError):
            canonical_video("https://b23.tv/example", request)
        self.assertEqual(request.call_count, 2)
        self.assertFalse(request.call_args.kwargs["allow_redirects"])

    def test_cookie_scope_and_downloader(self):
        with TemporaryDirectory() as tmp:
            original, copy = Path(tmp) / "original", Path(tmp) / "copy"
            original.write_text(".bilibili.com\tTRUE\t/\tFALSE\t0\ta\tone\n"
                                ".elsewhere.com\tTRUE\t/\tFALSE\t0\tb\ttwo\n")
            cookie_copy(original, copy, "bilibili.com")
            self.assertNotIn("two", copy.read_text())
            self.assertIn("two", original.read_text())
            self.assertIn("one", copy.read_text())
            args = command("https://www.bilibili.com/video/av123", tmp, copy)
            self.assertIn("--ignore-config", args)
            self.assertIn("--no-playlist", args)
            self.assertNotIn("one", args)
            self.assertEqual(args[-2], "--")

    def test_host_pin_precedes_user_auth(self):
        transport = MagicMock()
        transport.get_remote_server_key.return_value.fingerprint = "unexpected"
        with self.assertRaisesRegex(ValueError, "服务器身份"):
            authenticate(transport, {"pin": "expected"})
        transport.auth_publickey.assert_not_called()

    def test_generate_and_validate_pair(self):
        device, code = generate_pair()
        self.assertRegex(device, r"^[0-9]{9}$")
        self.assertRegex(code, r"^[A-Z2-9]{12}$")
        validate([device, code])
        for invalid in [["abc", code], [device, "123"], ["a b c", code], [device, "x" * 33]]:
            with self.assertRaises(ValueError):
                validate(invalid)

    def test_encrypted_codes_and_retry(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            first = load_codes(directory)
            self.assertEqual(first, load_codes(directory))
            self.assertNotIn(first["pair"][1].encode(), (directory / CODES).read_bytes())
            save_codes(directory, {"pair": first["pair"]})
            pair = generate_pair()
            stage_codes(directory, pair)
            self.assertEqual(load_codes(directory), {"pair": pair, "previous": first["pair"]})
            with self.assertRaises(ValueError):
                stage_codes(directory, ["bad", "bad"])
            self.assertEqual(load_codes(directory)["pair"], pair)

    def test_verification_response(self):
        transport = MagicMock()
        channel = transport.open_session.return_value
        channel.recv.side_effect = [b"N", b"O", b"\n"]
        with self.assertRaisesRegex(ValueError, "未通过验证"):
            connect_service(transport, "ssh", {"pair": generate_pair()}, check=True)
        channel.close.assert_called_once()
        channel.exec_command.assert_called_once_with("omini-v1")

    def test_device_editor(self):
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp, patch("pro_pages.Tunnel") as worker:
            directory = Path(tmp)
            page = TunnelPage(directory)
            page.show()
            qt.processEvents()
            initial = load_codes(directory)["pair"]
            self.assertEqual(page.device.text(), initial[0])
            self.assertTrue(page.code.isReadOnly())
            page.edit.click()
            page.random_buttons[0].click()
            page.cancel.click()
            self.assertEqual(page.device.text(), initial[0])
            page.edit.click()
            page.device.setText("desk_002")
            page.code.setText("too")
            page.edit.click()
            self.assertTrue(page.editing)
            page.code.setText("STAGING_1234")
            page.edit.click()
            self.assertEqual(load_codes(directory)["pair"], ["desk_002", "STAGING_1234"])
            self.assertTrue(page.code.isReadOnly())
            worker.assert_not_called()
            page.close()

    def test_first_visit_connects_once(self):
        from pro_device import PROFILE
        qt = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as tmp, patch("pro_pages.Tunnel") as worker:
            directory = Path(tmp)
            (directory / PROFILE).touch()
            page = TunnelPage(directory)
            page.show()
            qt.processEvents()
            page.hide()
            page.show()
            qt.processEvents()
            worker.assert_called_once_with(directory, "ssh")
            worker.return_value.start.assert_called_once()
            page.stop()
            page.close()

    def test_pro_channel(self):
        client = ProUpdater("2.3.0")
        asset = {"name": "Omini-Duck-Pro-2.3.1-Setup.exe", "id": 9, "size": 111,
                 "digest": "sha256:" + "0" * 64, "state": "uploaded"}
        releases = [{"tag_name": "v9.0.0"}, {"tag_name": "pro-v3.0.0", "draft": True}]
        with patch.object(client, "_open"), patch.object(client, "_body", side_effect=lambda *_: json.dumps(releases)):
            self.assertIsNone(client.check())
            releases.append({"tag_name": "pro-v2.3.1", "assets": [asset], "prerelease": True})
            self.assertEqual(client.check().version, "2.3.1")
            asset["name"] = "Omini-Toolbox-2.3.1-Setup.exe"
            with self.assertRaises(UpdateError):
                client.check()
