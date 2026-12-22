"""Provision this Windows user on a Linux SSH server. Run once as its administrator."""
import argparse
from getpass import getpass
import hashlib
import io
import os
from pathlib import Path
import sys

import paramiko
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from assistant_data import atomic_bytes, decode_protected, encode_protected
from pro_device import PROFILE, load_codes

HOME = "/var/lib/omini-duck"
BASE = "/opt/omini-duck-pro"


def execute(client, command):
    _, out, err = client.exec_command(command, timeout=20)
    data = out.read().decode()
    error = err.read().decode()
    if out.channel.recv_exit_status():
        raise RuntimeError(error or data or "Server provisioning failed")
    return data


def provision(host, password, directory):
    path = directory / PROFILE
    load_codes(directory)
    with paramiko.SSHClient() as client:
        client.load_system_host_keys()
        client.connect(host, username="root", password=password, allow_agent=False, look_for_keys=False, timeout=10)
        pin = client.get_transport().get_remote_server_key().fingerprint
        if path.exists():
            profile = decode_protected(path.read_bytes())
            if profile["host"] != host or profile["pin"] != pin:
                raise ValueError("The existing device is provisioned for a different server")
        else:
            key = Ed25519PrivateKey.generate()
            private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
                                        serialization.NoEncryption()).decode("ascii")
            profile = {"host": host, "pin": pin, "private": private}
            atomic_bytes(path, encode_protected(profile))
        public = paramiko.Ed25519Key.from_private_key(io.StringIO(profile["private"])).get_base64()
        device = hashlib.sha256(public.encode("ascii")).hexdigest()[:32]
        state = f"{HOME}/state/{device}"
        execute(client, f"""set -eu
if id omini-duck >/dev/null 2>&1; then
    test "$(getent passwd omini-duck | cut -d: -f6)" = "{HOME}"
    test -f {HOME}/.omini-managed
else
    test ! -e {HOME}
    useradd --system --user-group --no-create-home --home-dir {HOME} --shell /bin/sh omini-duck
    install -d -m 755 -o root -g root {HOME}
    touch {HOME}/.omini-managed
fi
install -d -m 755 -o root -g root {HOME}/.ssh {HOME}/state {BASE}
install -d -m 700 -o omini-duck -g omini-duck {state}
""")
        auth = f'restrict,command="/usr/bin/python3 -I {BASE}/bridge.py {state}" ssh-ed25519 {public} omini-{device}\n'
        with client.open_sftp() as sftp:
            sftp.put(str(ROOT / "server/pro/bridge.py"), BASE + "/bridge.py.new")
            sftp.chmod(BASE + "/bridge.py.new", 0o644)
            sftp.posix_rename(BASE + "/bridge.py.new", BASE + "/bridge.py")
            filename = HOME + "/.ssh/authorized_keys"
            try:
                with sftp.open(filename) as keys:
                    lines = keys.read().decode().splitlines()
            except FileNotFoundError:
                lines = []
            if auth.strip() not in lines:
                with sftp.open(filename, "a") as keys:
                    keys.write(auth)
                sftp.chmod(filename, 0o644)
        print("Provisioned Windows device", device)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("host")
    args = parser.parse_args()
    provision(args.host, getpass("SSH administrator password: "), Path(os.environ["APPDATA"]) / "Omini Duck Pro")
