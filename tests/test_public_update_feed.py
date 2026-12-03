"""Online update discovery and downloads when GitHub's REST quota is exhausted."""
import io
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import requests
from requests.adapters import BaseAdapter

from scripts.build_update_feed import build
from public_update_feed import FEED_NAME
from updater import Delta, GitHubUpdater, Installer, REPOSITORY, UpdateCancelled, UpdateError


FULL = "Omini-Toolbox-2.1.5-Setup.exe"
PATCH = "Omini-Toolbox-2.1.4-to-2.1.5-Delta.zip"
WEB = f"https://github.com/{REPOSITORY}/releases"
API = f"https://api.github.com/repos/{REPOSITORY}/releases"
CDN = "https://release-assets.githubusercontent.com/test/"


class OfflineTransport(BaseAdapter):
    """Serve exact HTTPS endpoints through requests' normal header/redirect machinery."""

    def __init__(self):
        self.routes = {}
        self.calls = []

    def send(self, request, **kwargs):
        self.calls.append(request)
        status, headers, body = self.routes[request.url]
        response = requests.Response()
        response.status_code = status
        response.headers.update(headers)
        response.url = request.url
        response.request = request
        response.raw = io.BytesIO(body)
        return response

    def close(self):
        pass


class PublicUpdateFeedTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.assets = self.root / "assets"
        self.assets.mkdir()
        self.data = {FULL: b"MZ" + b"F" * 99, PATCH: b"PK\x03\x04" + b"P" * 400000}
        self.transport = OfflineTransport()
        self.routes = self.transport.routes
        self.api_assets = []
        for i, (name, content) in enumerate(self.data.items(), 1):
            digest = hashlib.sha256(content).hexdigest()
            sidecar = (digest + "  " + name + "\n").encode()
            for n, b in ((name, content), (name + ".sha256", sidecar)):
                (self.assets / n).write_bytes(b)
                self.routes[f"{WEB}/download/v2.1.5/{n}"] = (302, {"Location": CDN + n}, b"")
                self.routes[CDN + n] = (200, {}, b)
            self.api_assets += [{"id": i, "state": "uploaded", "name": name, "size": len(content),
                                 "digest": "sha256:" + digest},
                                {"id": i + 10, "state": "uploaded", "name": name + ".sha256", "size": len(sidecar)}]
            self.routes[f"{API}/assets/{i}"] = (200, {}, content)
            self.routes[f"{API}/assets/{i+10}"] = (200, {}, sidecar)
        build(self.assets, "2.1.5")
        self.feed = (self.assets / FEED_NAME).read_bytes()
        self.routes[f"{WEB}/latest/download/{FEED_NAME}"] = (302, {"Location": f"{WEB}/download/v2.1.5/{FEED_NAME}"}, b"")
        self.routes[f"{WEB}/download/v2.1.5/{FEED_NAME}"] = (302, {"Location": CDN + FEED_NAME}, b"")
        self.routes[CDN + FEED_NAME] = (200, {}, self.feed)
        self.metadata = json.dumps({"tag_name": "v2.1.5", "assets": self.api_assets}).encode()
        self.anon_quota = patch.object(GitHubUpdater, "_anonymous_api_retry", 0)
        self.anon_quota.start()
        self.addCleanup(self.anon_quota.stop)

    def client(self, version="2.1.4", token=""):
        u = GitHubUpdater(version, token)
        u.session.mount("https://", self.transport)
        self.addCleanup(u.close)
        return u

    def test_primary_rate_limit_then_separate_confirmation_client_downloads_only_delta(self):
        self.routes[API + "/latest"] = (403, {"X-RateLimit-Remaining": "0"}, b"")
        release = self.client().check()
        self.assertEqual(release.asset_name, PATCH)
        self.assertFalse(any(r.url.endswith((".exe", ".zip", ".sha256")) for r in self.transport.calls))
        fetched = self.client().download(release, self.root / "downloads")
        self.assertIsInstance(fetched, Delta)
        self.assertEqual(fetched.path.read_bytes(), self.data[PATCH])
        self.assertIsNone(self.client("2.1.5").check())
        self.assertEqual(sum(r.url.startswith(API) for r in self.transport.calls), 1)
        self.assertFalse(any(r.url.endswith(".exe") for r in self.transport.calls))

    def test_secondary_limit_detected_and_older_client_uses_full(self):
        self.routes[API + "/latest"] = (403, {}, b'{"message":"You have exceeded a secondary rate limit."}')
        u = self.client("2.1.0", "example-token")
        release = u.check()
        downloaded = u.download(release, self.root / "downloads")
        self.assertIsInstance(downloaded, Installer)
        self.assertEqual(downloaded.path.read_bytes(), self.data[FULL])
        self.assertEqual([r.url for r in self.transport.calls if r.headers.get("Authorization")], [API + "/latest"])

    def test_429_during_checksum_or_binary_switches_to_pinned_public_asset(self):
        for limited in (12, 2):
            with self.subTest(limited=limited):
                with patch.dict(self.routes, {API + "/latest": (200, {}, self.metadata),
                        f"{API}/assets/{limited}": (429, {"Retry-After": "60"}, b"")}):
                    u = self.client(token="example-token")
                    patch_release = u.check()
                    result = u.download(patch_release, self.root / str(limited))
                    self.assertEqual(result.path.read_bytes(), self.data[PATCH])
                    self.assertTrue(any(r.url == CDN + PATCH for r in self.transport.calls))
                    self.assertFalse(any(r.headers.get("Authorization") for r in self.transport.calls
                                         if urlsplit(r.url).hostname != "api.github.com"))
                self.transport.calls.clear()

    def test_other_errors_reported_without_using_fallback(self):
        for status in (401, 403, 404, 500):
            with self.subTest(status=status):
                self.transport.calls.clear()
                self.routes[API + "/latest"] = (status, {}, b'{"message":"forbidden"}')
                with self.assertRaises(UpdateError):
                    self.client().check()
                self.assertEqual([r.url for r in self.transport.calls], [API + "/latest"])

    def test_public_redirect_stays_on_official_repository_and_pinned_tag(self):
        self.routes[API + "/latest"] = (429, {}, b"")
        u = self.client(token="secret-for-test")
        for target in ("https://example.com/file", f"{WEB}/download/v2.1.6/{FEED_NAME}",
                       f"https://github.com/other/project/releases/download/v2.1.5/{FEED_NAME}"):
            self.routes[f"{WEB}/latest/download/{FEED_NAME}"] = (302, {"Location": target}, b"")
            if "v2.1.6" in target:
                self.routes[target] = (200, {}, self.feed)
            with self.subTest(target=target), self.assertRaises(UpdateError):
                u.check()

    def test_feed_metadata_hashes_and_cancel_are_checked(self):
        self.routes[API + "/latest"] = (429, {}, b"")
        u = self.client()
        for field, value in (("name", "../file"), ("name", FULL), ("sha256", "1"),
                             ("size", -5), ("url", "https://other.example/alt")):
            invalid = json.loads(self.feed)
            entry = next(a for a in invalid["assets"] if a["name"] == PATCH)
            entry[field] = value
            with self.subTest(field=field), patch.dict(self.routes, {CDN + FEED_NAME: (200, {}, json.dumps(invalid).encode())}):
                with self.assertRaises(UpdateError):
                    u.check()
        rel = u.check()
        target = self.root / "downloads"
        for n, content in ((PATCH + ".sha256", b"a" * 64), (PATCH, b"PK\x03\x04" + b"X" * 400000)):
            with patch.dict(self.routes, {CDN + n: (200, {}, content)}), self.assertRaises(UpdateError):
                u.download(rel, target)
        cancel = threading.Event()
        with self.assertRaises(UpdateCancelled):
            u.download(rel, target, cancel, lambda *_: cancel.set())
        self.assertFalse(any(p.is_file() for p in target.rglob("*")))

    def test_generate_rejects_wrong_sidecar_and_name(self):
        (self.assets / (PATCH + ".sha256")).write_text("incorrect")
        with self.assertRaises(ValueError):
            build(self.assets, "2.1.5")
        (self.assets / PATCH).unlink()
        with self.assertRaises(ValueError):
            build(self.assets, "2.1.6")
