"""Ephemeral pairing invites for Syncthing and RustDesk.

Run `python -m server.pairing_invites --port 8765` on the HTTPS reverse proxy's host.
The origin listens only on IPv4 loopback. Use one origin process per deployment.
To rate-limit by public client IP, pass `--trust-proxy` and configure the proxy
to replace X-Real-IP with its verified client address. Avoid logging request and
response bodies. Restarting the process invalidates outstanding invitations.
"""

from __future__ import annotations

import argparse
from collections import OrderedDict, deque
from dataclasses import dataclass
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import json
from math import ceil
import re
import secrets
from threading import BoundedSemaphore, Lock, Thread
from time import monotonic


_CREATE = "/v1/invites"
_REDEEM = "/v1/invites/redeem"
_REVOKE = "/v1/invites/revoke"
_CLAIM = "/v1/invites/claim"
_LIMITS = {_CREATE: (12, 240), _REDEEM: (20, 600), _REVOKE: (20, 600), _CLAIM: (30, 900)}
_RATE_PERIOD = 60
_MAX_WRONG_CODES = 5
_MAX_BODY = 512
_SHORT_NUMBER = re.compile(r"[0-9]{6}")
_REVOKE_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_FOLDER_DEVICE = re.compile(r"(?:[A-Z2-7]{56}|(?:[A-Z2-7]{7}-){7}[A-Z2-7]{7})", re.ASCII | re.IGNORECASE)
_REMOTE_DEVICE = re.compile(r"(?:[0-9]{6,16}|[A-Za-z][A-Za-z0-9_-]{5,15})")


class _InviteError(Exception):
    def __init__(self, status: int, error: str, retry_after: int | None = None):
        super().__init__(error)
        self.status = status
        self.retry_after = retry_after


@dataclass
class _Invite:
    kind: str
    device_id: str
    code_digest: bytes
    revoke_digest: bytes
    expires_at: float
    failures: int = 0
    requester_device_id: str | None = None

    def retire(self, requester_device_id: str | None = None) -> None:
        self.device_id = ""
        self.code_digest = b""
        self.requester_device_id = requester_device_id
        if requester_device_id is None:
            self.revoke_digest = b""


def _digits() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def _protocol_kind(payload: dict) -> str:
    kind = payload.get("kind")
    if kind not in ("folder", "remote"):
        raise _InviteError(400, "malformed_request")
    return kind


def _native_id(kind: str, device_id: str) -> str:
    pattern = _FOLDER_DEVICE if kind == "folder" else _REMOTE_DEVICE
    if not isinstance(device_id, str) or not pattern.fullmatch(device_id):
        raise _InviteError(400, "malformed_request")
    if kind == "folder":
        compact = device_id.replace("-", "").upper()
        return "-".join(compact[index:index + 7] for index in range(0, 56, 7))
    return device_id


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("Repeated JSON key")
    return result


def _issuer_credential(payload: dict) -> tuple[str, str, bytes]:
    if set(payload) != {"kind", "id", "revoke_token"}:
        raise _InviteError(400, "malformed_request")
    kind = _protocol_kind(payload)
    identifier, token = payload["id"], payload["revoke_token"]
    if (not isinstance(identifier, str) or not _SHORT_NUMBER.fullmatch(identifier)
            or not isinstance(token, str) or not _REVOKE_TOKEN.fullmatch(token)):
        raise _InviteError(400, "malformed_request")
    return kind, identifier, hashlib.sha256(token.encode("ascii")).digest()


class InviteStore:
    def __init__(self, *, ttl=300, capacity=2048, clock=monotonic):
        self.ttl = ttl
        self.capacity = capacity
        self._clock = clock
        self._lock = Lock()
        self._invites: OrderedDict[str, _Invite] = OrderedDict()
        self._sources: dict[tuple[str, str], deque[float]] = {}
        self._totals = {action: deque() for action in _LIMITS}
        self._next_cleanup = 0.0
        self._code_key = secrets.token_bytes(32)

    @staticmethod
    def _trim(times: deque[float], now: float) -> None:
        while times and times[0] <= now - _RATE_PERIOD:
            times.popleft()

    def _cleanup(self, now: float) -> None:
        while self._invites:
            identifier, invite = next(iter(self._invites.items()))
            if invite.expires_at > now:
                break
            del self._invites[identifier]
        if now >= self._next_cleanup:
            for key, times in list(self._sources.items()):
                self._trim(times, now)
                if not times:
                    del self._sources[key]
            self._next_cleanup = now + _RATE_PERIOD

    def cleanup(self) -> None:
        with self._lock:
            self._cleanup(self._clock())

    def _charge(self, action: str, source: str, now: float) -> None:
        per_source, total_limit = _LIMITS[action]
        total = self._totals[action]
        self._trim(total, now)
        if len(total) >= total_limit:
            raise _InviteError(429, "rate_limited", ceil(total[0] + _RATE_PERIOD - now))
        recent = self._sources.setdefault((action, source), deque())
        self._trim(recent, now)
        if len(recent) >= per_source:
            raise _InviteError(429, "rate_limited", ceil(recent[0] + _RATE_PERIOD - now))
        total.append(now)
        recent.append(now)

    def create(self, payload: dict, source: str) -> dict:
        if set(payload) != {"kind", "device_id"}:
            raise _InviteError(400, "malformed_request")
        kind = _protocol_kind(payload)
        device_id = _native_id(kind, payload["device_id"])
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            self._charge(_CREATE, source, now)
            if len(self._invites) >= self.capacity:
                raise _InviteError(503, "temporarily_unavailable")
            for _ in range(32):
                identifier = _digits()
                if identifier not in self._invites:
                    code = _digits()
                    revoke_token = secrets.token_urlsafe(32)
                    code_digest = hmac.digest(self._code_key, code.encode("ascii"), "sha256")
                    revoke_digest = hashlib.sha256(revoke_token.encode("ascii")).digest()
                    self._invites[identifier] = _Invite(kind, device_id, code_digest, revoke_digest, now + self.ttl)
                    return {"id": identifier, "code": code, "expires_in": self.ttl, "revoke_token": revoke_token}
            raise _InviteError(503, "temporarily_unavailable")

    def redeem(self, payload: dict, source: str) -> dict:
        kind = _protocol_kind(payload)
        fields = {"kind", "id", "code"}
        if kind == "folder":
            fields.add("requester_device_id")
        if set(payload) != fields:
            raise _InviteError(400, "malformed_request")
        identifier, code = payload["id"], payload["code"]
        if any(not isinstance(value, str) or not _SHORT_NUMBER.fullmatch(value) for value in (identifier, code)):
            raise _InviteError(400, "malformed_request")
        requester = _native_id(kind, payload["requester_device_id"]) if kind == "folder" else None
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            self._charge(_REDEEM, source, now)
            invite = self._invites.get(identifier)
            if invite is None or not invite.device_id or invite.kind != kind:
                raise _InviteError(404, "invalid_invite")
            supplied = hmac.digest(self._code_key, code.encode("ascii"), "sha256")
            if not secrets.compare_digest(invite.code_digest, supplied):
                invite.failures += 1
                if invite.failures >= _MAX_WRONG_CODES:
                    invite.retire()
                raise _InviteError(404, "invalid_invite")
            if invite.device_id == requester:
                raise _InviteError(404, "invalid_invite")
            device_id = invite.device_id
            # Reserve the consumed ID until expiry. For folder invites, the issuer can then claim the peer ID.
            invite.retire(requester)
            return {"device_id": device_id}

    def _issuer_invite(self, kind: str, identifier: str, digest: bytes) -> _Invite | None:
        invite = self._invites.get(identifier)
        if invite is not None and invite.kind == kind and secrets.compare_digest(invite.revoke_digest, digest):
            return invite
        return None

    def revoke(self, payload: dict, source: str) -> dict:
        credential = _issuer_credential(payload)
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            self._charge(_REVOKE, source, now)
            if invite := self._issuer_invite(*credential):
                invite.retire()
            return {"ok": True}

    def claim(self, payload: dict, source: str) -> dict:
        credential = _issuer_credential(payload)
        if credential[0] != "folder":
            raise _InviteError(400, "malformed_request")
        with self._lock:
            now = self._clock()
            self._cleanup(now)
            self._charge(_CLAIM, source, now)
            invite = self._issuer_invite(*credential)
            return {"device_id": invite.requester_device_id if invite is not None else None}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send_error(self, code, message=None, explain=None):
        self._reply(code, {"error": "malformed_request"})

    def _reply(self, status: int, result: dict, retry_after: int | None = None) -> None:
        body = json.dumps(result, separators=(",", ":")).encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _source(self) -> str:
        peer = ip_address(self.client_address[0])
        if self.server.trust_proxy and peer.is_loopback:
            forwarded = self.headers.get_all("X-Real-IP", [])
            if len(forwarded) == 1 and "%" not in forwarded[0]:
                try:
                    peer = ip_address(forwarded[0].strip())
                except ValueError:
                    pass
        return str(getattr(peer, "ipv4_mapped", None) or peer)

    def _read_payload(self) -> dict:
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                or len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"
                or not re.fullmatch(r"[0-9]{1,3}", lengths[0]) or not 0 < int(lengths[0]) <= _MAX_BODY):
            raise _InviteError(400, "malformed_request")
        length = int(lengths[0])
        try:
            body = self.rfile.read(length)
            value = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields) if len(body) == length else None
        except (OSError, ValueError, RecursionError):
            raise _InviteError(400, "malformed_request") from None
        if not isinstance(value, dict):
            raise _InviteError(400, "malformed_request")
        return value

    def do_POST(self):
        try:
            if self.path == _CREATE:
                self._reply(201, self.server.store.create(self._read_payload(), self._source()))
            elif self.path == _REDEEM:
                self._reply(200, self.server.store.redeem(self._read_payload(), self._source()))
            elif self.path == _REVOKE:
                self._reply(200, self.server.store.revoke(self._read_payload(), self._source()))
            elif self.path == _CLAIM:
                self._reply(200, self.server.store.claim(self._read_payload(), self._source()))
            else:
                self._reply(404, {"error": "not_found"})
        except _InviteError as error:
            self._reply(error.status, {"error": str(error)}, error.retry_after)


class _BusyHandler(_Handler):
    def do_POST(self):
        try:
            self._read_payload()  # Consume the normal request body before closing the connection.
        except _InviteError:
            pass
        self._reply(503, {"error": "temporarily_unavailable"})


class InviteServer(ThreadingHTTPServer):
    request_queue_size = 64

    def __init__(self, port: int, *, trust_proxy=False, store: InviteStore | None = None):
        self.store = store if store is not None else InviteStore()
        self.trust_proxy = trust_proxy
        self._workers = BoundedSemaphore(32)
        self._rejection_workers = BoundedSemaphore(4)
        super().__init__(("127.0.0.1", port), _Handler)

    def service_actions(self):
        self.store.cleanup()

    def process_request(self, request, client_address):
        request.settimeout(3)
        if self._workers.acquire(blocking=False):
            try:
                super().process_request(request, client_address)
            except BaseException:
                self._workers.release()
                raise
        elif self._rejection_workers.acquire(blocking=False):
            try:
                Thread(target=self._reject_request, args=(request, client_address), daemon=True).start()
            except BaseException:
                self._rejection_workers.release()
                raise
        else:
            self.shutdown_request(request)

    def _reject_request(self, request, client_address):
        try:
            _BusyHandler(request, client_address, self)
        except OSError:
            pass
        finally:
            self.shutdown_request(request)
            self._rejection_workers.release()

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._workers.release()

    def handle_error(self, request, client_address):
        # The built-in trace and access logs can contain untrusted request data.
        pass


def main():
    parser = argparse.ArgumentParser(description="Run the pairing invite origin on loopback behind an HTTPS proxy.")
    parser.add_argument("--port", type=int, default=8765, help="loopback origin port (default: 8765)")
    parser.add_argument("--trust-proxy", action="store_true", help="accept X-Real-IP overwritten by the local proxy")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    with InviteServer(args.port, trust_proxy=args.trust_proxy) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
