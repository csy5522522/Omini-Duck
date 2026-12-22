"""Client for the restricted SSH service. No server administrator login in the app."""
import io
import json
import select
import socket
from threading import Event, Thread

import paramiko
from PySide6.QtCore import QThread, Signal

from assistant_data import decode_protected
from pro_device import PROFILE, SERVICES, load_codes, save_codes


def connect_service(transport, service, state, *, check=False):
    channel = transport.open_session(timeout=10)
    try:
        channel.settimeout(12)
        channel.exec_command("omini-v1")
        request = {"service": service, "op": "check" if check else "open", "pair": state["pair"]}
        if check:
            request.update(register=state.get("register", False), previous=state.get("previous"))
        channel.sendall(json.dumps(request).encode() + b"\n")
        response = bytearray()
        while len(response) < 6:
            chunk = channel.recv(1)
            if not chunk or chunk == b"\n":
                break
            response.extend(chunk)
        if response == b"NO":
            raise ValueError("设备码或验证码未通过验证，请恢复上次保存的两项内容。")
        if response == b"DOWN":
            raise ValueError("服务器已连接，目标服务暂时不可用。")
        if response != b"OK":
            raise ValueError("服务器未确认映射，请检查设备授权。")
        return channel
    except Exception:
        channel.close()
        raise


def relay(client, transport, service, state, stop):
    with client:
        try:
            with connect_service(transport, service, state) as channel:
                client.settimeout(10)
                while not stop.is_set() and transport.is_active():
                    readable, _, _ = select.select([client, channel], [], [], 0.5)
                    for src in readable:
                        data = src.recv(65536)
                        if not data:
                            return
                        (channel if src is client else client).sendall(data)
        except (OSError, EOFError, ValueError, paramiko.SSHException):
            return


def authenticate(transport, profile):
    transport.auth_timeout = 12
    transport.start_client(timeout=10)
    if transport.get_remote_server_key().fingerprint != profile["pin"]:
        raise ValueError("服务器身份已变化，已停止连接。请联系管理员核对。")
    key = paramiko.Ed25519Key.from_private_key(io.StringIO(profile["private"]))
    transport.auth_publickey("omini-duck", key)
    if not transport.is_authenticated():
        raise paramiko.AuthenticationException()


class Tunnel(QThread):
    connected = Signal(str)

    def __init__(self, directory, service):
        super().__init__()
        self.directory, self.service = directory, service
        self.local, self.target = SERVICES[service]
        self.cancel = Event()
        self.result = "已断开连接。"

    def stop(self):
        self.cancel.set()

    def run(self):
        try:
            profile = decode_protected((self.directory / PROFILE).read_bytes())
            state = load_codes(self.directory)
            host = profile["host"]
        except (OSError, ValueError, KeyError, RuntimeError, TypeError):
            self.result = "此 Windows 用户尚未配置设备授权，请联系管理员。"
            return
        try:
            with socket.socket() as listener:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                try:
                    listener.bind(("127.0.0.1", self.local))
                except OSError:
                    self.result = f"本机端口 {self.local} 已被占用，请关闭占用程序后重连。"
                    return
                with socket.create_connection((host, 22), timeout=8) as sock:
                    with paramiko.Transport(sock) as transport:
                        authenticate(transport, profile)
                        if not self.cancel.is_set():
                            self.serve(listener, transport, state)
        except paramiko.AuthenticationException:
            self.result = "本机授权已失效，请联系管理员。"
        except ValueError as exc:
            self.result = str(exc)
        except (OSError, EOFError, paramiko.SSHException):
            self.result = "连接中断，请检查网络并重试。"
        except (KeyError, RuntimeError, TypeError):
            self.result = "读取或保存设备授权失败，请检查 Windows 用户配置。"
        finally:
            if self.cancel.is_set():
                self.result = "已断开连接。"

    def serve(self, listener, transport, state):
        transport.set_keepalive(20)
        with connect_service(transport, self.service, state, check=True):
            pass
        if "previous" in state or state.get("register"):
            # Save only after acknowledgement. Retrying a lost acknowledgement is idempotent.
            if load_codes(self.directory) != state:
                raise ValueError("设备码已更新，请重新连接。")
            state = {"pair": state["pair"]}
            save_codes(self.directory, state)
        listener.listen(16)
        listener.settimeout(0.3)
        self.connected.emit(f"已连接   127.0.0.1:{self.local}  →  服务器端口 {self.target}")
        workers = []
        while not self.cancel.is_set() and transport.is_active():
            try:
                client, _ = listener.accept()
            except socket.timeout:
                continue
            workers = [t for t in workers if t.is_alive()]
            if len(workers) >= 16:
                client.close()
                continue
            thread = Thread(target=relay, args=(client, transport, self.service, state, self.cancel), daemon=True)
            thread.start()
            workers.append(thread)
        if not self.cancel.is_set():
            self.result = "连接已断开，请点击连接重试。"
