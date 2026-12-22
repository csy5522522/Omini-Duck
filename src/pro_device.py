"""Windows user-bound device credentials for the Pro SSH connection."""
from pathlib import Path
import re
import secrets
from string import digits

from assistant_data import atomic_bytes, decode_protected, encode_protected

PROFILE = "pro-access.bin"
CODES = "pro-codes.bin"
SERVICES = {"ssh": (2222, 22), "docker": (18223, 18223)}


def generate_pair():
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return ["".join(secrets.choice(digits) for _ in range(9)),
            "".join(secrets.choice(alphabet) for _ in range(12))]


def validate(pair):
    device, code = pair
    if not re.fullmatch(r"[a-zA-Z0-9_-]{4,32}", device):
        raise ValueError("设备码需为 4 到 32 位，可使用字母、数字、短横线和下划线。")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{8,32}", code):
        raise ValueError("验证码需为 8 到 32 位，可使用字母、数字、短横线和下划线。")


def load_codes(directory: Path):
    path = directory / CODES
    if not path.exists():
        state = {"pair": generate_pair(), "register": True}
        save_codes(directory, state)
        return state
    state = decode_protected(path.read_bytes())
    validate(state["pair"])
    return state


def save_codes(directory, state):
    validate(state["pair"])
    atomic_bytes(directory / CODES, encode_protected(state))


def stage_codes(directory, pair):
    state = load_codes(directory)
    if state["pair"] != pair:
        if not state.get("register"):
            state.setdefault("previous", state["pair"])
        state["pair"] = pair
        save_codes(directory, state)
    return state
