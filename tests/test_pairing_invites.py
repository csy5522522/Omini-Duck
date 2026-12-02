"""Exercise the short-code broker with one isolated loopback listener per test."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection
import json
from threading import Thread
import unittest
from unittest.mock import patch

from server.pairing_invites import InviteServer, InviteStore


_FOLDER = "P56IOI7-MZJNU2Y-IQGDREY-DM2MGTI-MGL3BXN-PQ6W5BM-TBBZ4TJ-XZWICQ2"
_FOLDER_PEER = "2CYF2WQ-AKZO2QZ-JAKWLYD-AGHMQUM-BGXUOIS-GYILW34-HJG3DUK-LRRYQAR"
_REMOTE = "012345678"


class PairingInviteTests(unittest.TestCase):
    @contextmanager
    def listener(self, **options):
        with InviteServer(0, **options) as server:
            self.assertEqual(server.server_address[0], "127.0.0.1")
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            thread.start()
            try:
                yield server
            finally:
                server.shutdown()
                thread.join(2)

    def post(self, server, path, payload, *, extra_headers=None):
        headers = {"Content-Type": "application/json", **(extra_headers or {})}
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        client = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
        try:
            client.request("POST", path, body=body, headers=headers)
            response = client.getresponse()
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            return response.status, json.loads(response.read()), response.getheader("Retry-After")
        finally:
            client.close()

    def issue(self, server, kind="remote", device_id=_REMOTE, **options):
        response, invitation, _ = self.post(server, "/v1/invites", {"kind": kind, "device_id": device_id}, **options)
        self.assertEqual(response, 201)
        self.assertRegex(invitation["id"], r"^[0-9]{6}$")
        self.assertRegex(invitation["code"], r"^[0-9]{6}$")
        self.assertRegex(invitation["revoke_token"], r"^[A-Za-z0-9_-]{43}$")
        return invitation

    def redeem(self, server, invite, kind="remote", *, requester=_FOLDER_PEER, **options):
        payload = {"kind": kind, "id": invite["id"], "code": invite["code"]}
        if kind == "folder":
            payload["requester_device_id"] = requester
        return self.post(server, "/v1/invites/redeem", payload, **options)

    def revoke(self, server, invite, kind="remote"):
        payload = {"kind": kind, "id": invite["id"], "revoke_token": invite["revoke_token"]}
        return self.post(server, "/v1/invites/revoke", payload)

    def claim(self, server, invite, kind="folder"):
        payload = {"kind": kind, "id": invite["id"], "revoke_token": invite["revoke_token"]}
        return self.post(server, "/v1/invites/claim", payload)

    def test_invites_preserve_zeroes_and_one_concurrent_redemption(self):
        with self.listener() as server:
            with patch("server.pairing_invites._digits", side_effect=["000017", "000004"]):
                invitation = self.issue(server, "folder", _FOLDER.replace("-", "").lower())
            self.assertEqual((invitation["id"], invitation["code"], invitation["expires_in"]), ("000017", "000004", 300))
            for _ in range(6):
                self.assertEqual(self.redeem(server, invitation)[:2], (404, {"error": "invalid_invite"}))
            with ThreadPoolExecutor(max_workers=10) as workers:
                outcomes = list(workers.map(lambda _: self.redeem(server, invitation, "folder")[:2], range(10)))
            self.assertEqual(outcomes.count((200, {"device_id": _FOLDER})), 1)
            self.assertEqual(outcomes.count((404, {"error": "invalid_invite"})), 9)
            self.assertEqual(self.claim(server, invitation)[:2], (200, {"device_id": _FOLDER_PEER}))

    def test_folder_issuer_can_reclaim_peer_until_revocation_or_expiry(self):
        now = [0]
        pending = (200, {"device_id": None})
        found = (200, {"device_id": _FOLDER_PEER})
        with self.listener(store=InviteStore(ttl=5, clock=lambda: now[0])) as server:
            invitation = self.issue(server, "folder", _FOLDER)
            missing_peer = {"kind": "folder", "id": invitation["id"], "code": invitation["code"]}
            self.assertEqual(self.post(server, "/v1/invites/redeem", missing_peer)[:2],
                             (400, {"error": "malformed_request"}))
            self.assertEqual(self.redeem(server, invitation, "folder", requester=_FOLDER)[:2],
                             (404, {"error": "invalid_invite"}))
            self.assertEqual(self.claim(server, invitation)[:2], pending)
            compact_peer = _FOLDER_PEER.replace("-", "").lower()
            self.assertEqual(self.redeem(server, invitation, "folder", requester=compact_peer)[:2],
                             (200, {"device_id": _FOLDER}))
            self.assertEqual(self.claim(server, invitation)[:2], found)
            self.assertEqual(self.claim(server, invitation)[:2], found)
            wrong_token = {**invitation, "revoke_token": "_" * 43}
            self.assertEqual(self.claim(server, wrong_token)[:2], pending)
            self.assertEqual(self.revoke(server, invitation, "folder")[:2], (200, {"ok": True}))
            self.assertEqual(self.claim(server, invitation)[:2], pending)
            self.assertEqual(self.redeem(server, invitation, "folder")[:2], (404, {"error": "invalid_invite"}))

            invitation = self.issue(server, "folder", _FOLDER)
            self.assertEqual(self.redeem(server, invitation, "folder")[:2], (200, {"device_id": _FOLDER}))
            now[0] = 4.9
            self.assertEqual(self.claim(server, invitation)[:2], found)
            now[0] = 5
            self.assertEqual(self.claim(server, invitation)[:2], pending)
            remote = self.issue(server)
            self.assertEqual(self.claim(server, remote)[:2], pending)
            self.assertEqual(self.claim(server, remote, "remote")[:2], (400, {"error": "malformed_request"}))

    def test_revocation_has_indistinguishable_results_and_reserves_spent_ids(self):
        with self.listener() as server:
            with patch("server.pairing_invites._digits", side_effect=["111000", "333000"]):
                first = self.issue(server)
            expected = (200, {"ok": True}, None)
            wrong_token = {**first, "revoke_token": "_" * 43}
            self.assertEqual(self.revoke(server, wrong_token), expected)
            self.assertEqual(self.revoke(server, first, "folder"), expected)
            self.assertEqual(self.redeem(server, first)[:2], (200, {"device_id": _REMOTE}))
            self.assertEqual(self.revoke(server, first), expected)
            with patch("server.pairing_invites._digits", side_effect=["111000", "111001", "333000"]):
                second = self.issue(server)
            self.assertEqual(second["id"], "111001")
            self.assertNotEqual(first["revoke_token"], second["revoke_token"])
            self.assertEqual(self.revoke(server, second), expected)
            self.assertEqual(self.revoke(server, second), expected)
            self.assertEqual(self.redeem(server, second)[:2], (404, {"error": "invalid_invite"}))

    def test_expiry_capacity_and_five_wrong_codes(self):
        now = [0]
        store = InviteStore(ttl=5, capacity=1, clock=lambda: now[0])
        with self.listener(store=store) as server:
            invitation = self.issue(server)
            payload = {"kind": "remote", "device_id": _REMOTE}
            wrong = {**invitation, "code": "999999" if invitation["code"] != "999999" else "888888"}
            for _ in range(5):
                self.assertEqual(self.redeem(server, wrong)[:2], (404, {"error": "invalid_invite"}))
            self.assertEqual(self.redeem(server, invitation)[:2], (404, {"error": "invalid_invite"}))
            self.assertEqual(self.post(server, "/v1/invites", payload)[:2], (503, {"error": "temporarily_unavailable"}))
            now[0] += 5
            invitation = self.issue(server)
            now[0] += 5
            self.assertEqual(self.redeem(server, invitation)[:2], (404, {"error": "invalid_invite"}))
            self.issue(server)

    def test_proxy_headers_are_ignored_by_default_and_trusted_only_with_opt_in(self):
        now = [0]
        with self.listener(store=InviteStore(clock=lambda: now[0])) as server:
            for index in range(12):
                self.issue(server, extra_headers={"X-Real-IP": f"192.0.2.{index + 1}"})
            payload = {"kind": "remote", "device_id": _REMOTE}
            self.assertEqual(self.post(server, "/v1/invites", payload), (429, {"error": "rate_limited"}, "60"))
            now[0] += 60
            self.issue(server)
        with self.listener(trust_proxy=True) as server:
            for _ in range(12):
                self.issue(server, extra_headers={"X-Real-IP": "192.0.2.1"})
            alias = {"X-Real-IP": "::ffff:192.0.2.1"}
            self.assertEqual(self.post(server, "/v1/invites", payload, extra_headers=alias)[:2],
                             (429, {"error": "rate_limited"}))
            self.issue(server, extra_headers={"X-Real-IP": "192.0.2.2"})

    def test_broker_applies_global_limit_across_distinct_clients(self):
        now = [0]
        with self.listener(trust_proxy=True, store=InviteStore(clock=lambda: now[0])) as server:
            for host in range(1, 241):
                self.issue(server, extra_headers={"X-Real-IP": f"198.51.100.{host}"})
            headers = {"X-Real-IP": "198.51.100.241"}
            payload = {"kind": "remote", "device_id": _REMOTE}
            self.assertEqual(self.post(server, "/v1/invites", payload, extra_headers=headers),
                             (429, {"error": "rate_limited"}, "60"))
            now[0] += 60
            self.issue(server, extra_headers=headers)

    def test_malformed_bodies_are_rejected_and_worker_capacity_is_bounded(self):
        with self.listener() as server:
            for payload in (b"[1]", b"\xff", b"x" * 513, {"kind": "unknown", "device_id": _REMOTE},
                            b'{"kind":"folder","kind":"remote","device_id":"123456"}',
                            {"kind": "remote", "device_id": "full://url"}):
                with self.subTest(payload=payload):
                    self.assertEqual(self.post(server, "/v1/invites", payload)[:2], (400, {"error": "malformed_request"}))
            for _ in range(32):
                server._workers.acquire()
            try:
                self.assertEqual(self.post(server, "/v1/invites", {})[:2], (503, {"error": "temporarily_unavailable"}))
            finally:
                for _ in range(32):
                    server._workers.release()
            self.issue(server)
