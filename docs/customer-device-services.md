# 客户版配对服务

同一批客户安装包应连接同一套配对服务和 OminiDesk 远控网络。发布者在构建时提供连接信息。文件夹配对使用短 ID 和验证码，OminiDesk 使用固定设备 ID 以及 RustDesk 一次性验证码或本机批准。

## 运行配对服务

在 HTTPS 反向代理所在的主机上，从项目根目录运行一个服务进程，使用 Python 3.11 或更高版本。

```sh
python3 -m server.pairing_invites --port 8765 --trust-proxy
```

将配对域名的 `/v1/invites` 及其子路径转发到本机 `127.0.0.1:8765`。代理应覆盖 `X-Real-IP` 为实际来源地址，以便按来源限流。关闭接口缓存和请求、响应正文日志。公网入口使用 HTTPS，保持后台进程只监听回环地址。

使用 systemd 时，可将服务程序放在 `/opt/omini-pairing/pairing_invites.py` 并使用仓库的 [omini-pairing.service](../server/omini-pairing.service)。服务以独立的临时系统用户运行。

邀请只在内存中保留 5 分钟，重启会作废当前邀请码。多个独立进程各有自己的邀请码，当前部署使用单进程、多线程。配对接口传送设备标识和临时凭据。文件内容通过 Syncthing 在配对设备间传输，远程桌面由单独的远控引擎传输。

## 构建客户安装包

在发布工作目录准备 `device-services.json`，将示例值换为本次部署的正式配对入口、远控主机和上游服务公钥。示例中的占位符需替换。

```json
{
  "pairing_url": "https://pair.example.com",
  "remote_desktop": {
    "id_server": "access.example.com",
    "relay_server": "relay.example.com",
    "public_key": "<远控服务的公开 Ed25519 密钥，Base64>"
  }
}
```

公网 CA 签发的 HTTPS 证书使用默认信任库。若由自有 CA 签发，在 JSON 顶层添加 `"pairing_ca": "pairing-ca.pem"` 并把公开 CA 证书放在 JSON 旁。服务端私钥由服务器保管。

同一套远控服务更换域名时，可以在 `remote_desktop` 中添加 `"receiver_aliases": [{"id_server": "old-access.example.com", "relay_server": "old-relay.example.com"}]`。发布者应确认每对旧地址仍指向同一套 ID 和中继服务，且使用当前公钥。接收端的地址组合、公钥和接收方式都匹配时，可继续使用原配置和运行中的引擎。应用新接收方式需要本机确认。新接收端和发起连接的一方使用主地址。

```powershell
.\scripts\build_release.ps1 -DeviceServicesFile $deviceServicesFile -RequirePinnedEngine
.\scripts\build_installer.ps1
```

安装包会包含公共连接信息。向客户分发前，在两个独立网络上的设备间验证文件夹配对和同步，再分别验证经验证码连接和经接收方批准的远控会话。
