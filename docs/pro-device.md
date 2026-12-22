# 专业版设备授权

## 连接和改码

已授权的电脑首次打开「端口映射」会自动连接。选择 SSH 命令行时本机监听 127.0.0.1:2222，选择 Docker 测试页时监听 127.0.0.1:18223。两项互斥，切换后需要重新打开原来的终端连接。

点击「编辑」，手动输入或分别重新生成两项内容。点击「保存并连接」会断开现有映射。等到显示「已连接」再使用新码。连接失败时可点「连接」重试。手动断开后在界面间切换不会再次连接。

- 设备码默认是 9 位数字，允许 4 至 32 位。
- 验证码默认是 12 位随机字符，允许 8 至 32 位，区分大小写。
- 可用字符包括英文字母、数字、短横线和下划线。请勿将验证码或授权文件发给他人。

## 新电脑的首次授权

管理员在目标 Windows 用户的会话中操作。安装 Python 3.11 和项目依赖，先通过已核验的服务器指纹建立 OpenSSH known_hosts 记录。在仓库根目录运行以下命令，将 server.example.org 换成实际主机名。

```powershell
python scripts/provision_pro_device.py server.example.org
```

脚本通过交互式提示读取服务器管理员密码，在 Windows 本地生成 Ed25519 密钥，只上传公钥。把脚本输出的设备标识记入管理台账。该标识与界面里可修改的设备码相互独立。管理员密码无需交给使用者。重复执行会复用当前设备密钥。

服务器需要 Linux、Python 3.9+、OpenSSH 和可用的 22 端口。专用系统用户 omini-duck 使用受限公钥。每把公钥只能运行 /opt/omini-duck-pro/bridge.py，访问服务器回环地址的 SSH 或 Docker 测试页。用户登录 SSH 终端时仍需目标账号身份验证。Docker 测试页由 server/pro/compose.yaml 提供。

设备私钥、服务器地址与主机指纹存放在 %APPDATA%\Omini Duck Pro\pro-access.bin。设备码和验证码存放在同目录的 pro-codes.bin。这两个文件使用当前 Windows 用户的 DPAPI 加密。服务器将两项码的加盐校验值保存在 /var/lib/omini-duck/state 下。不需要把设备文件放进安装目录或提交到仓库。

## 移除设备

在服务器 /var/lib/omini-duck/.ssh/authorized_keys 中核对行末的 omini-设备标识，仅移除对应设备的那一行。新的 SSH 登录将失效。已建立的会话需要断开后才会结束。卸载 Windows 软件会保留用户配置，卸载本身不会撤销授权。
