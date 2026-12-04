"""Local OminiDesk address book containing device IDs and display names."""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QLockFile

from assistant_data import atomic_bytes
from remote_desktop import normalize_remote_device_id

MAX_DEVICE_NAME_LENGTH = 80


def _device_name(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("请输入设备名称。")
    name = value.strip()
    if len(name) > MAX_DEVICE_NAME_LENGTH or (name and not name.isprintable()):
        raise ValueError(f"设备名称请使用 {MAX_DEVICE_NAME_LENGTH} 个字符以内的单行文本。")
    return name


class RemoteDevices:
    def __init__(self, data_dir: Path):
        self.path = Path(data_dir) / "remote-devices.json"

    def load(self) -> dict[str, str]:
        try:
            devices = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(devices, dict):
                raise TypeError
            if any(device_id != normalize_remote_device_id(device_id) or not device_id
                   or name != _device_name(name) for device_id, name in devices.items()):
                raise ValueError
        except FileNotFoundError:
            return {}
        except (OSError, TypeError, ValueError, RecursionError):
            raise ValueError("设备列表读取失败，原文件已保留。") from None
        return devices

    def update(self, device_id: str, name: str | None) -> dict[str, str]:
        """Save a name for a device ID, or remove the device when name is None."""
        device_id = normalize_remote_device_id(device_id)
        if not device_id:
            raise ValueError("请输入对方的 OminiDesk 设备 ID。")
        if name is not None:
            name = _device_name(name)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(self.path.with_suffix(".lock")))
        if not lock.tryLock(250):
            raise OSError("设备列表正在保存，请稍后重试。")
        try:
            devices = self.load()
            if name is None:
                devices.pop(device_id, None)
            else:
                devices[device_id] = name
            atomic_bytes(self.path, json.dumps(devices, ensure_ascii=False, indent=2).encode("utf-8"))
        finally:
            lock.unlock()
        return devices
