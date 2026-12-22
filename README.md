<div align="center">

<img src="assets/omini_icon_128.png" alt="Omini Duck 图标" width="76">

# Omini Duck Pro

**Windows 桌面工具箱 · AI 助手、短视频下载与 SSH 端口映射**

[![版本](https://img.shields.io/badge/版本-v2.3.1-F5B655)](https://github.com/csy5522522/Omini-Duck/releases?q=pro-v)
![平台](https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-173947)
[![更新日志](https://img.shields.io/badge/更新日志-Changelog-247565)](CHANGELOG.md)

[下载安装](https://github.com/csy5522522/Omini-Duck/releases?q=pro-v) · [快速上手](#快速上手) · [从源码运行](#从源码运行)

</div>

<img src="assets/desktop-welcome-duck.png" alt="Omini Duck 黑金首页与橡皮鸭调试说明" width="100%">

Omini 延续原名，Duck 取自程序员的「橡皮鸭调试」。遇到问题时，先像对小鸭一样把思路说清楚，再选一个 AI 助手一起解决。

## 快速上手

1. 首次安装时，在发布页下载所选版本的 `Omini-Duck-Pro-<版本>-Setup.exe` 和同名 `.sha256` 文件，放在同一目录后运行安装包。系统要求为 Windows 10 或 11，x64。请使用独立目录安装专业版，保留普通版。
2. 打开 Omini Duck，在左侧选中助手。首次进入 Codex、Claude 或 Antigravity 页面时，工具箱会查找对应的桌面程序，自动补齐空白或失效的程序位置。也可点击「检测程序」或手动选择可执行文件。
3. Codex 可点击「打开 Codex 主程序」，沿用现有登录和历史。其他助手按需设置代理，再点击「启动应用」。工作目录、附加参数和直连地址在「高级设置」里。
4. 按 `Alt+1` 到 `Alt+8` 可按侧栏顺序切换页面。比如 `Alt+3` 打开 Gemini 反重力，`Alt+8` 打开设置。

工具箱管理 **Codex 桌面版、Gemini 反重力、Claude 桌面端、DeepSeek Harness** 的启动配置。各助手需要分别安装。

## 专业工具

### 短视频下载 · Alt+9

粘贴抖音或 B 站单条视频分享文字、短链接或完整网址，选择目录，点击「开始下载」。B 站网址带 ?p=2 时下载第 2 分 P。请只保存有权下载的内容。

抖音公开分享视频保留水印。平台调整或登录要求可能影响可用性。需要登录时可手动选择本站的 Netscape 格式 cookies.txt。程序仅读取本站条目，任务结束后清理临时副本。不要将 Cookie 文件发送给他人。

安装版内置 [yt-dlp](https://github.com/yt-dlp/yt-dlp) 和 FFmpeg，用于视频解析和音视频合并。详见[组件说明](docs/media-notice.md)。

![短视频下载](docs/images/pro-video.png)

### 端口映射 · Alt+0

本机已授权后，按 Alt+0 打开「端口映射」会自动连接，无需输入服务器地址、密码或端口。每次启动后首次进入页面时连接。手动断开后点「连接」恢复，退出程序会关闭映射。

默认选择「SSH 命令行」，将本机 2222 映射到服务器 22。连接后可在终端执行 ssh -p 2222 用户名@127.0.0.1，终端登录仍需自己的 SSH 凭据。选择「Docker 测试页」会自动切换到 18223，可打开 http://127.0.0.1:18223/ 查看状态。切换服务会断开原来的会话。

设备码默认 9 位数字，验证码默认 12 位随机字符。点击「编辑」后可手动输入或分别「重新生成」，点击「保存并连接」生效。设备码为 4 到 32 位，验证码为 8 到 32 位，均允许英文字母、数字、短横线和下划线。修改后需等连接成功，服务器才会确认新码。请妥善保管验证码。

授权绑定当前 Windows 用户。新电脑需单独授权，单靠这两个码无法接入。安装包不包含服务器管理员凭据和设备私钥。

[设备授权与撤销说明](docs/pro-device.md)

![端口映射](docs/images/pro-tunnel.png)

## Codex 桌面版

| 页面 | 用途 |
| --- | --- |
| 程序启动 | 打开现有 Codex 主程序。也可选择官方登录、API 登录或本地账号池档案，设置所需网络和工作目录后点击「启动所选配置」。 |
| API 配置 | 点击「添加配置」，选择 API 登录或官方登录并输入名称。选择已添加的配置，即可编辑对应的登录设置或模型。 |
| Token 统计 | 汇总官方 `~/.codex` 与 Omini 隔离环境的 Token 消耗、缓存命中率、推理 Token、20 周活跃热力图、按模型/会话/日期/工作区明细与 CSV/JSON 导出。 |
| 账号池 | 启动或停止服务，添加成员或 API 线路，查看额度。展开设置可调整连接与调度；「检查引擎更新」会查询 CLIProxyAPI 的 GitHub 正式版。 |

停用 API 线路时，「待停用」表示选择已保存，引擎尚待确认。「已停用」表示运行中的引擎已确认。服务停止时保存的选择会在下次启动时核对。

## Gemini 反重力

在侧栏点击「Gemini 反重力 → 账号与代理」就会进入内置管理页。首次使用和以后一样，不用下载管理器、拉取源码、安装 Node.js 或运行独立应用。页面使用 Windows 的 Microsoft Edge WebView2 运行时。

<img src="docs/images/gemini.png" alt="Omini Duck 内嵌的反重力管理页" width="100%">

| 页面 | 用途 |
| --- | --- |
| 账号与代理 | 概览、账号、API 代理、中转站、请求记录、用量统计、用户令牌、安全与设置。用量统计对应代理流量。 |
| 程序启动 | 检测或选择 Antigravity 客户端，设置网络和端口，测试线路并启动。工作目录、附加参数和插件位于「高级设置」。 |
| Token 统计 | 查看本地桌面端或 CLI 的用量、近 20 周热力图、按模型和日期汇总的明细，也可导出数据。 |

- 在「账号」页找到目标账号，点击「切换」可切换 Antigravity 桌面版。用旁边的菜单选择 IDE、CLI 或 IDE 插件。桌面客户端正在运行时，请先保存工作，再确认重启。核对成功后，目标账号旁会显示对应的客户端标记。
- 管理界面直接在工具箱里显示。切换页面时本地服务继续运行。右上角「停止服务」会关闭内置管理页和本地代理，退出 Omini 也会停止服务。Google 登录可复制授权链接，在浏览器完成后回到这里。
- 沿用 Antigravity Tools 的账号与设置，默认数据目录为 `~/.antigravity_tools/`。旧版管理器仍在托盘时请先退出，避免两个程序同时使用同一份数据。
- 后台服务仅监听 `127.0.0.1`，默认端口为 `8045`。会沿用已有端口和 API Key。上游服务会将关闭或自动认证的配置改为除健康检查外均需认证，原先未带密钥的代理客户端需要填写 API Key。

内置组件来自 [lbjlaq/Antigravity-Manager v5.0.7](https://github.com/lbjlaq/Antigravity-Manager/tree/v5.0.7)。使用其预编译的 Windows 后端和适配 Omini 的构建版界面，保留 [CC BY-NC-SA 4.0 许可](tools/antigravity/LICENSE.txt) 和[组件说明](tools/antigravity/NOTICE.txt)。

## Claude 桌面端与 DeepSeek Harness

各自提供「程序启动」和「Token 统计」页。两款桌面端的用量通过各自的 JSON 导入，不读取 Claude Code 或无法区分桌面端和 CLI 的 Harness 记录。可在对应页面点击「保存导入模板」，把该客户端的实际用量填入 `records`，再点「导入用量 JSON」。`client` 字段由模板指定，导入前会预览客户端、记录数和日期范围。可以追加记录或明确替换该客户端账本。空文件会被拦截。

每条记录对应一次调用，包含带时区的 ISO 8601 时间 `timestamp`、模型 ID `model`、总输入 `input_tokens` 和总输出 `output_tokens`。缓存命中的输入 `cached_input_tokens` 已包含在总输入中。推理 Token `reasoning_tokens` 已包含在总输出中。两个明细字段可省略，省略时按零计。给每次调用提供稳定且唯一的 `call_id`，可以在多份文件间识别重复记录，并区分用量恰好相同的不同调用。

## 提示词工程

从左侧打开「提示词工程」。新建时直接写正文，卡片默认显示正文第一行，也可以在编辑页点击「重命名」。已有标题的卡片会显示原来的标题。点击正方形卡片即可编辑，停笔后自动保存，返回卡片库时也会立即保存。右键卡片可编辑、重命名或删除，删除前会弹出确认。搜索支持名称和正文。文档加密保存在本机，两个窗口的编辑发生冲突时会保留副本。

## 使用自己的 Codex API

1. 在「API 配置」点击「添加配置」，选择「API 登录」并输入名称。选中该配置后，填写服务商提供的基础地址（通常以 `/v1` 结尾）和 API Key。
2. 点击「检测模型」查询模型目录，从列表中选中 ID 后点击「填入模型」，也可以手动填写模型 ID。点击「发送 Hi 测试」可调用当前模型，查看 HTTP 状态和测试结果。
3. 点击「保存 API 配置」，回到「程序启动」，选择「API 登录」和这次要用的档案，再点「启动所选配置」。服务商需支持 OpenAI Responses API。

测试和检测模型沿用 Codex 的启动代理。「发送 Hi 测试」通过 Responses 接口发起一次推理，可能消耗额度。「检测模型」只读取模型目录。API Key 由 Windows 加密后保存在本机。可参阅 [Codex 网关配置](https://learn.chatgpt.com/docs/enterprise/connect-to-a-gateway#configure-the-provider)。

## 使用多个 Codex 官方账号

点击「添加配置」，选择「官方登录」并输入名称。首次添加官方档案默认沿用现有登录，也可取消勾选创建独立档案。选中该配置后打开官方登录，在 Codex 桌面端完成登录。切换独立配置前请通过系统托盘或应用菜单完整退出已打开的 Codex。Microsoft Store 版可通过「检测程序」找到注册的执行别名，用于启动 API 登录、独立官方登录和本地账号池。 [Codex 本地状态目录和登录存储](https://learn.chatgpt.com/docs/config-file/config-advanced#config-and-state-locations)

<img src="docs/images/codex-api.png" alt="Codex API 配置页，展示添加配置、命名后的配置按钮、线路测试和模型选择" width="900">

## 更新与设置

- **软件更新**：点击左上角版本号，再点「检查更新」。找到新版后，窗口会显示两个版本号。选「立即更新」开始下载，选「稍后」继续使用当前版本。
- 专业版只检查 `pro-v` 标签的完整安装包。GitHub API 限流时请稍后重试。
- **外观**在「设置」里调整。新用户默认使用浅色，已有主题和侧栏状态会保留。左下角的按钮也能快速折叠侧栏或切换明暗主题。
- **启动**可以为当前 Windows 用户开启「开机自启」。需要安静启动时，可同时勾选登录后最小化到系统托盘。
- **系统托盘**提供上次使用的配置、收藏预设和运行日志入口。在助手的启动页点击「收藏启动」即可添加当前配置。
- **运行日志**打开时定位到最新一条。停在底部时会跟随新日志，向上滚动时可以继续查看当前内容。应用在本机加密保留最近 24 小时的记录，也可将这段时间的日志导出为 TXT。

<img src="docs/images/settings.png" alt="设置页，展示界面主题、侧边栏、开机自启和登录时最小化到系统托盘" width="900">

## 从源码运行

在 Windows x64 上安装 Python 3.11，然后运行以下命令。

```powershell
git clone --branch pro https://github.com/csy5522522/Omini-Duck.git
Set-Location Omini-Duck
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts/pro_media.py
.\.venv\Scripts\python.exe app.py
```

安装依赖后也可双击 `Start-Omini-Desktop.cmd`。安装包自带经过校验的 CLIProxyAPI v8.1.11。运行中修改调度时，引擎会在后台加载新策略。在「Codex 桌面版 → 账号池」点击「检查引擎更新」，有新版时再次点击版本按钮下载。下载会校验官方 SHA-256；账号池运行期间更新，下次启动服务时使用新版。引擎来源与许可证位于 [tools](tools/)。

### 构建与验证

```powershell
.\scripts\build_release.ps1 -RequirePinnedEngine
.\scripts\build_installer.ps1
.\.venv\Scripts\python.exe -m unittest discover -v
$version = .\.venv\Scripts\python.exe app_version.py
.\.venv\Scripts\python.exe scripts/verify_compact_release.py "artifacts/releases/$version/Omini工具箱" --report "artifacts/verification/compact-release.json"
.\.venv\Scripts\python.exe scripts/verify_installer.py "artifacts/installers/$version/Omini-Duck-Pro-$version-Setup.exe" --isolated-registration --report-dir "artifacts/verification/installer"
```

安装包需要 Inno Setup 6.7.3 或更新版本，脚本可用 `-Compiler` 指定 `ISCC.exe`。安装包和 SHA-256 校验文件生成在 `artifacts/installers/` 下对应版本的目录。便携版需要保留 EXE、`_internal` 和 `tools` 的配套结构。Windows 自检支持 `--self-test-desktop`、`--self-test-ai-assistants` 和 `--self-test-update`。

## 目录结构

```text
Omini Duck/
├─ app.py                     # 源码运行入口（转发至 src/app.py）
├─ app_version.py             # 当前版本号定义
├─ build.ps1                  # 一键安装依赖并打包便携发布目录
├─ Omini工具箱.spec           # PyInstaller 打包配置
├─ Start-Omini-Desktop.cmd    # Windows 双击启动脚本
├─ requirements.txt           # Python 依赖声明
├─ src/                       # 桌面界面、助手启动、Token 统计、提示词库和更新
│  └─ self_tests/              # 应用入口调用的桌面、助手和更新自检
├─ tests/                     # 单元测试与 Qt UI 回归测试（unittest）
├─ scripts/                   # 发布构建、Inno Setup 编译、引擎拉取与发布包/安装器校验脚本
├─ installer/                 # Inno Setup 安装脚本、简体中文语言包与安装版使用说明
├─ assets/                    # 应用图标（.ico / 多尺寸 .png）与首页黑金鸭插画
├─ docs/images/               # README 文档配图
├─ tools/                     # CLIProxyAPI 引擎、许可证和版本说明
├─ .cache/                    # 本地构建缓存
└─ artifacts/                 # 本地构建、验证与发布材料
   ├─ windows-release/        # 完整流程按版本和运行编号保存的产物
   ├─ installers/             # 单独打包生成的安装程序及 SHA-256 文件
   ├─ releases/               # 单独打包生成的便携版
   ├─ verification/           # 单独执行的验证报告和截图
   ├─ screenshots/            # 按版本保存的界面截图
   └─ github/                 # 历史 GitHub 发布附件副本
```

## 版本和数据

- 普通版使用 `main` 和 `vX.Y.Z`。专业版使用 `pro` 和 `pro-vX.Y.Z`，发布时标为 GitHub Pre-release，保留普通版 Latest。构建版本来自 app_version.py。
- 使用上面的构建步骤生成专业版完整包，保留同名 .sha256 校验文件。旧版 release_windows.ps1 用于普通版发布流程。
- 专业版个人配置保存在 `%APPDATA%\Omini Duck Pro\`。助手自身的账号目录和后台服务仍可能与普通版共享，建议轮流启动两个版本。
- [更新日志](CHANGELOG.md)
