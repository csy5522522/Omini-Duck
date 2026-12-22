import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import paramiko

from pro_tunnel import trusted_host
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

    def test_host_pin(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "hosts"
            key = paramiko.RSAKey.generate(2048)
            self.assertFalse(trusted_host("server", key, [path]))
            path.write_text(f"server {key.get_name()} {key.get_base64()}\n")
            self.assertTrue(trusted_host("server", key, [path]))
            with self.assertRaises(ValueError):
                trusted_host("server", paramiko.RSAKey.generate(2048), [path])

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
