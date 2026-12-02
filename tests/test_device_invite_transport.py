"""Exercise the actual desktop invitation client against the local broker over TLS."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
from threading import Thread
import traceback
import unittest
from unittest.mock import patch

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
except ImportError:
    x509 = None

from device_invites import DeviceInvites
from server.pairing_invites import InviteServer


_DEVICE_A = "P56IOI7-MZJNU2Y-IQGDREY-DM2MGTI-MGL3BXN-PQ6W5BM-TBBZ4TJ-XZWICQ2"
_DEVICE_B = "2CYF2WQ-AKZO2QZ-JAKWLYD-AGHMQUM-BGXUOIS-GYILW34-HJG3DUK-LRRYQAR"
_REMOTE = "012345678"


def _certificate_builder(name, issuer, key):
    now = datetime.now(timezone.utc)
    return (x509.CertificateBuilder().subject_name(name).issuer_name(issuer)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=1)))


def _localhost_tls(root: Path) -> tuple[ssl.SSLContext, bytes]:
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Omini isolated test CA")])
    ca_usage = x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                             data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
                             encipher_only=False, decipher_only=False)
    ca_cert = (_certificate_builder(ca_name, ca_name, ca_key)
               .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
               .add_extension(ca_usage, critical=True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
               .sign(ca_key, hashes.SHA256()))

    server_key = ec.generate_private_key(ec.SECP256R1())
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    server_cert = (_certificate_builder(server_name, ca_name, server_key)
                   .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                   .sign(ca_key, hashes.SHA256()))

    cert_path, key_path = root / "server.pem", root / "server-key.pem"
    cert_path.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(server_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption()))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert_path, key_path)
    return tls, ca_cert.public_bytes(serialization.Encoding.PEM)


@unittest.skipIf(x509 is None, "the optional cryptography package generates the isolated TLS fixture")
class DeviceInviteTransportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix="omini-invite-https-")))
        tls, self.ca_pem = _localhost_tls(self.root)
        self.server = self.enterContext(InviteServer(0))
        self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.thread.join(2)

    def _client(self, name, *, trust_ca=True, hostname="localhost"):
        data_dir = self.root / name
        data_dir.mkdir()
        profile = {"pairing_url": f"https://{hostname}:{self.server.server_port}"}
        if trust_ca:
            profile["pairing_ca"] = "pairing-ca.pem"
            (data_dir / "pairing-ca.pem").write_bytes(self.ca_pem)
        (data_dir / "device-services.json").write_text(json.dumps(profile), encoding="utf-8")
        return DeviceInvites(data_dir)

    def test_folder_peers_exchange_ids_and_issuer_can_revoke(self):
        issuer, peer = self._client("issuer"), self._client("peer")
        with patch("server.pairing_invites._digits", side_effect=["000042", "000009"]):
            invite = issuer.issue("folder", _DEVICE_A)
        self.assertEqual((invite["id"], invite["code"], invite["expires_in"]), ("000042", "000009", 300))
        self.assertIsNone(issuer.claim(invite))
        with self.assertRaisesRegex(ValueError, "ID 或验证码不正确"):
            peer.redeem("remote", invite["id"], invite["code"])
        with self.assertRaisesRegex(ValueError, "ID 或验证码不正确"):
            peer.redeem("folder", invite["id"], "000008", requester_device_id=_DEVICE_B)
        self.assertIsNone(issuer.claim(invite))
        device_id = peer.redeem("folder", invite["id"], invite["code"], requester_device_id=_DEVICE_B)
        self.assertEqual(device_id, _DEVICE_A)
        self.assertEqual(issuer.claim(invite), _DEVICE_B)
        self.assertEqual(issuer.claim(invite), _DEVICE_B)
        issuer.revoke("folder", invite)
        self.assertIsNone(issuer.claim(invite))

    def test_remote_invites_work_once_and_revocation_invalidates_an_unused_invite(self):
        issuer, peer = self._client("issuer"), self._client("peer")
        invite = issuer.issue("remote", _REMOTE)
        self.assertEqual(peer.redeem("remote", invite["id"], invite["code"]), _REMOTE)
        with self.assertRaisesRegex(ValueError, "ID 或验证码不正确"):
            peer.redeem("remote", invite["id"], invite["code"])
        invite = issuer.issue("remote", _REMOTE)
        issuer.revoke("remote", invite)
        with self.assertRaisesRegex(ValueError, "ID 或验证码不正确"):
            peer.redeem("remote", invite["id"], invite["code"])

    def test_tls_requires_the_configured_ca_and_correct_hostname(self):
        untrusted = self._client("untrusted", trust_ca=False)
        wrong_hostname = self._client("wrong-hostname", hostname="127.0.0.1")
        for client in (untrusted, wrong_hostname):
            with self.subTest(client=client.data_dir.name), self.assertRaises(ValueError) as caught:
                client.issue("remote", _REMOTE)
            self.assertEqual(str(caught.exception), "连接配对服务失败，请检查网络后重试。")
            rendered = "".join(traceback.format_exception(caught.exception))
            for fragment in ("localhost", "127.0.0.1", f":{self.server.server_port}", _REMOTE):
                self.assertNotIn(fragment, rendered)
        trusted = self._client("trusted")
        self.assertIn("revoke_token", trusted.issue("remote", _REMOTE))
