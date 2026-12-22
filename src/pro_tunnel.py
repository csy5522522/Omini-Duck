"""SSH forwarding to services published on the server's loopback interface."""
from pathlib import Path
import select
import socket
from threading import Event, Thread

import paramiko
from PySide6.QtCore import QThread, Signal


def relay(client, transport, target, stop):
    with client:
        try:
            channel = transport.open_channel("direct-tcpip", ("127.0.0.1", target),
                                             client.getpeername(), timeout=10)
            with channel:
                client.settimeout(10)
                channel.settimeout(10)
                while not stop.is_set() and transport.is_active():
                    readable, _, _ = select.select([client, channel], [], [], 0.5)
                    for src in readable:
                        data = src.recv(65536)
                        if not data:
                            return
                        (channel if src is client else client).sendall(data)
        except (OSError, EOFError, paramiko.SSHException):
            return


def trusted_host(host, key, paths):
    for path in paths:
        if path.is_file():
            keys = paramiko.HostKeys(str(path))
            if keys.lookup(host):
                if not keys.check(host, key):
                    raise ValueError("服务器密钥与已保存的记录不符，连接已停止。请核对服务器身份。")
                return True
    return False


class Tunnel(QThread):
    confirm = Signal(str)
    connected = Signal(str)

    def __init__(self, host, ssh_port, username, password, local, target, directory):
        super().__init__()
        self.host, self.port, self.user = host, ssh_port, username
        self.password = password
        self.local, self.target = local, target
        self.path = directory / "pro_known_hosts"
        self.cancel, self.confirmed = Event(), Event()
        self.result = "已断开连接。"

    def stop(self):
        self.cancel.set()
        self.confirmed.set()

    def run(self):
        try:
            with socket.socket() as listener:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                try:
                    listener.bind(("127.0.0.1", self.local))
                except OSError:
                    self.result = "本机端口被占用或不可用，请更换端口。"
                    return
                with socket.create_connection((self.host, self.port), timeout=8) as sock:
                    with paramiko.Transport(sock) as transport:
                        self.serve(listener, transport)
        except paramiko.AuthenticationException:
            self.result = "SSH 登录失败，请检查用户名和密码。"
        except ValueError as exc:
            self.result = str(exc)
        except (OSError, EOFError, paramiko.SSHException):
            self.result = "SSH 连接中断，请核对服务器地址、端口和网络。"
        finally:
            self.password = ""
            if self.cancel.is_set():
                self.result = "已断开连接。"

    def serve(self, listener, transport):
        transport.auth_timeout = 12
        transport.start_client(timeout=10)
        key = transport.get_remote_server_key()
        name = self.host if self.port == 22 else f"[{self.host}]:{self.port}"
        known = trusted_host(name, key, (self.path, Path.home() / ".ssh/known_hosts"))
        if not known and not self.cancel.is_set():
            self.confirm.emit(f"{name}\n{key.get_name()}\n{key.fingerprint}")
            if not self.confirmed.wait(90):
                self.result = "确认超时，请重新连接。"
                return
        if self.cancel.is_set():
            return
        transport.auth_password(self.user, self.password)
        self.password = ""
        if not transport.is_authenticated():
            raise paramiko.AuthenticationException()
        if not known:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(f"{name} {key.get_name()} {key.get_base64()}\n")
        transport.set_keepalive(20)
        try:
            with transport.open_channel("direct-tcpip", ("127.0.0.1", self.target),
                                        ("127.0.0.1", self.local), timeout=8):
                pass
        except paramiko.SSHException:
            self.result = "已登录，但目标端口不可达。请检查 Docker 发布的宿主机端口和 SSH 转发权限。"
            return
        listener.listen(16)
        listener.settimeout(0.3)
        self.connected.emit(f"已连接   127.0.0.1:{self.local}  →  服务器 127.0.0.1:{self.target}")
        workers = []
        while not self.cancel.is_set() and transport.is_active():
            try:
                client, _ = listener.accept()
            except socket.timeout:
                continue
            workers = [t for t in workers if t.is_alive()]
            if len(workers) >= 32:
                client.close()
                continue
            thread = Thread(target=relay, args=(client, transport, self.target, self.cancel), daemon=True)
            thread.start()
            workers.append(thread)
        if not self.cancel.is_set():
            self.result = "SSH 会话已断开，请重新连接。"
