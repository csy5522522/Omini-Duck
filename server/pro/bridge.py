"""Forced command for a single, key-authenticated Omini Duck Pro device (Linux)."""
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
import socket
import sys
import tempfile

TARGETS = {"ssh": 22, "docker": 18223}


def verifier(pair, salt):
    device, code = pair
    if not (re.fullmatch(r"[a-zA-Z0-9_-]{4,32}", device) and re.fullmatch(r"[a-zA-Z0-9_-]{8,32}", code)):
        raise ValueError("Invalid device codes")
    return hashlib.scrypt(f"{device}:{code}".encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def authorize(root, pair, previous, register):
    path = root / "verifier.json"
    with (root / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            record = json.loads(path.read_text())
            if hmac.compare_digest(record["hash"], verifier(pair, record["salt"])):
                return True
            if not previous or not hmac.compare_digest(record["hash"], verifier(previous, record["salt"])):
                return False
        elif not register:
            return False
        salt = secrets.token_hex(16)
        digest = verifier(pair, salt)
        with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as tmp:
            json.dump({"salt": salt, "hash": digest}, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
        return True


def serve(root):
    signal.alarm(12)
    if os.environ.get("SSH_ORIGINAL_COMMAND") != "omini-v1":
        return
    header = bytearray()
    while len(header) < 512:
        ch = os.read(0, 1)
        if ch == b"\n":
            break
        if not ch:
            return
        header.extend(ch)
    else:
        return
    req = json.loads(header)
    op = req["op"]
    if op not in ("check", "open") or req["service"] not in TARGETS:
        return
    if not authorize(root, req["pair"], req.get("previous") if op == "check" else None,
                     op == "check" and req.get("register") is True):
        os.write(1, b"NO\n")
        return
    try:
        upstream = socket.create_connection(("127.0.0.1", TARGETS[req["service"]]), timeout=6)
    except OSError:
        os.write(1, b"DOWN\n")
        return
    with upstream:
        os.write(1, b"OK\n")
        if op == "check":
            return
        signal.alarm(0)
        upstream.settimeout(30)
        while True:
            readable, _, _ = select.select([0, upstream], [], [])
            if 0 in readable:
                data = os.read(0, 65536)
                if not data:
                    return
                upstream.sendall(data)
            if upstream in readable:
                data = upstream.recv(65536)
                if not data:
                    return
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()


if __name__ == "__main__":
    try:
        serve(Path(sys.argv[1]))
    except (KeyError, TypeError, ValueError, OSError):
        sys.exit(1)
