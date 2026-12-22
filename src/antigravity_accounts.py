"""Use the bundled manager CLI for desktop switches and independent client status."""
from __future__ import annotations

import json
import re
import socket
import subprocess
import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

from antigravity_client import desktop_client, parse_user_data_dir
from antigravity_server import ManagerServer, ServerSession, _environment, _settings

CLIENT_NAMES = {
    "classic": "Antigravity 经典版",
    "ide": "Antigravity IDE",
    "agy": "Antigravity CLI",
    "acp": "Antigravity IDE 插件",
}
_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def _index(directory: Path) -> tuple[dict[str, str], bool]:
    """Only consult the account summary. The manager owns all account files."""
    try:
        data = json.loads((directory / "accounts.json").read_text(encoding="utf-8-sig"))
        accounts = {}
        for item in data["accounts"]:
            key, email = item["id"], item["email"]
            if (not _ID.fullmatch(key) or key in accounts or not isinstance(email, str)
                    or not email.isprintable() or not 1 <= len(email) <= 320):
                raise ValueError
            accounts[key] = email
        # Avoid attributing classic's shared system login to a CLI which
        # hasn't been selected in this profile.
        return accounts, bool(data.get("current_agy_account_id") or data.get("current_target_ide") == "agy")
    except FileNotFoundError:
        return {}, False
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        raise RuntimeError("读取账号列表失败，请刷新账号后重试。") from None


@contextmanager
def _local_profile(directory: Path, accounts: dict[str, str], *, agy=False, paths=None):
    """Point the CLI at the manager's accounts without inheriting its current markers.

    v5.0.7 tries the configured HTTP port before its native switch. Reserve a
    non-listening loopback port so that this invocation uses the local client,
    leaving the live proxy and the user's settings alone. The index for
    'current' must never contain a fallback ID, even after 'switch'.
    """
    import _winapi

    source = directory / "accounts"
    if not source.is_dir() or source.resolve() != source:
        raise RuntimeError("请检查本地账号目录后重试。")
    with tempfile.TemporaryDirectory(prefix=".omini-client-", dir=directory) as tmp, socket.socket() as reserved:
        reserved.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        reserved.bind(("127.0.0.1", 0))
        profile = Path(tmp)
        settings = {
            "language": "zh", "theme": "system", "auto_refresh": False, "refresh_interval": 15,
            "auto_sync": False, "sync_interval": 15, "wsl_sync_enabled": False,
            "proxy": {"port": reserved.getsockname()[1], "api_key": "", "enabled": False, "auto_start": False},
            **(paths or {}),
        }
        index = {
            "version": "2.0",
            "accounts": [{"id": key, "email": email, "created_at": 0, "last_used": 0}
                         for key, email in accounts.items()],
            "current_target_ide": "agy" if agy else None,
        }
        (profile / "gui_config.json").write_text(json.dumps(settings), encoding="utf-8")
        (profile / "accounts.json").write_text(json.dumps(index), encoding="utf-8")
        # The CLI must see the original accounts, including any refresh it saves.
        # Never copy account files into a temporary directory.
        link = profile / "accounts"
        _winapi.CreateJunction(str(source), str(link))
        try:
            yield profile
        finally:
            link.rmdir()  # remove the junction itself before temporary cleanup


class ClientAccounts:
    """Called serially by the same worker that owns and monitors the server."""

    def __init__(self, server: ManagerServer, session: ServerSession):
        self.server = server
        self.directory = server.directory
        self.session = session

    def _cli(self, profile: Path, *args: str) -> str:
        reading = args == ("current",)
        env = _environment(profile, self.server.dist, "unused", "unused")
        env.pop("ABV_DATA_DIR_POINTER_FILE", None)
        try:
            result = subprocess.run(
                [str(self.server.executable), *args], cwd=self.server.executable.parent,
                env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                stdout=subprocess.PIPE if reading else subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW, timeout=12 if reading else 45, check=True,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError("客户端响应超时，请检查网络和登录状态后重试。") from None
        except (subprocess.CalledProcessError, OSError):
            if reading:
                raise RuntimeError("读取客户端账号失败，请稍后重试。") from None
            raise RuntimeError("客户端切换失败，请刷新目标账号，检查登录是否过期后重试。") from None
        return result.stdout.decode("utf-8", "replace") if reading else ""

    def _user_data_dir(self):
        settings = json.loads((self.directory / "gui_config.json").read_text(encoding="utf-8"))
        return parse_user_data_dir(settings.get("antigravity_args") or [])

    def status(self, paths=None) -> dict[str, str]:
        accounts, check_cli = _index(self.directory)
        if not accounts:
            return {}
        if paths is None and (directory := self._user_data_dir()):
            paths = {"antigravity_args": [f"--user-data-dir={directory}"]}
        # Duplicate email addresses cannot uniquely identify a selected ID.
        by_email = {}
        for key, email in accounts.items():
            name = email.casefold()
            by_email[name] = key if name not in by_email else None
        active = {}
        # v5.0.7 resolves the CLI and classic client separately when the
        # platform shares client state. Never use the manager's last-selected ID.
        for agy in ((False, True) if check_cli else (False,)):
            with _local_profile(self.directory, accounts, agy=agy, paths=paths) as profile:
                lines = self._cli(profile, "current").splitlines()
            for line in lines:
                target, _, value = line.partition(": ")
                if target not in CLIENT_NAMES or (target == "agy") != agy:
                    continue
                if key := by_email.get(value.strip().casefold()):
                    active[target + "_account_id"] = key
                    active[target + "_email"] = accounts[key]
        return active

    def switch(self, key: str, target: str, confirm: Callable[[str, str, bool], bool]) -> dict[str, str]:
        accounts, _ = _index(self.directory)
        if target not in CLIENT_NAMES or key not in accounts:
            raise RuntimeError("目标账号或客户端已变更，请刷新列表。")
        desktop = desktop_client(target, self._user_data_dir()) if target in ("classic", "ide") else None
        running = bool(desktop and desktop.running)
        if not confirm(CLIENT_NAMES[target], accounts[key], running):
            raise RuntimeError("已取消切换。")
        if not self.server.running() or _index(self.directory)[0].get(key) != accounts[key]:
            raise RuntimeError("服务或账号已变更，请刷新列表后重试。")

        paths = {}
        if desktop:
            field = "antigravity_executable" if target == "classic" else "antigravity_ide_executable"
            paths[field] = str(desktop.executable)
            if desktop.user_data_dir:
                paths["antigravity_args"] = [f"--user-data-dir={desktop.user_data_dir}"]
            with _local_profile(self.directory, accounts, paths=paths) as profile:
                desktop.close()
                try:
                    self._cli(profile, "switch", key, "--target", target)
                finally:
                    desktop.reopen()
        elif target == "acp":
            # The manager implements this target natively, without terminating plugins.
            self.server.sync_account(self.session, key, target)
        else:
            # For agy the manager explicitly requests CLI fallback. The CLI
            # updates its own index in this mode, so use the live data directory.
            port, _, _ = _settings(self.directory)
            if self.session.url != f"http://127.0.0.1:{port}/":
                raise RuntimeError("本地服务端口已变更，请重新启动账号与代理。")
            self._cli(self.directory, "switch", key, "--target", target)

        active = self.status(paths)
        if active.get(target + "_account_id") != key:
            raise RuntimeError(f"未能确认{CLIENT_NAMES[target]}已切换到目标账号。请检查客户端登录状态后重试。")
        if desktop:
            self.server.sync_account(self.session, key, target)
        return active
