<div align="center">

<img src="assets/omini_icon_128.png" alt="Omini Duck 图标" width="76">

# Omini Duck

**把 AI 助手放进同一个 Windows 桌面工具箱**

[![版本](https://img.shields.io/badge/版本-v2.1.8-F5B655)](https://github.com/csy5522522/Omini-Duck/releases/latest)
![平台](https://img.shields.io/badge/Windows-10%20%2F%2011%20x64-173947)
[![更新日志](https://img.shields.io/badge/更新日志-Changelog-247565)](CHANGELOG.md)

[下载安装](https://github.com/csy5522522/Omini-Duck/releases/latest) · [快速上手](#快速上手) · [从源码运行](#从源码运行)

</div>

<img src="assets/desktop-welcome-duck.png" alt="Omini Duck 黑金首页与橡皮鸭调试说明" width="100%">

Omini 延续原名，Duck 取自程序员的「橡皮鸭调试」。遇到问题时，先像对小鸭一样把思路说清楚，再选一个 AI 助手一起解决。

## 快速上手

1. 首次安装时，在发布页下载所选版本的 `Omini-Toolbox-<版本>-Setup.exe` 和同名 `.sha256` 文件，放在同一目录后运行安装包。系统要求为 Windows 10 或 11，x64。v2.1.3 及更早版本也可使用完整安装包直接升级。
2. 打开 Omini Duck，在左侧选中助手。首次进入 Codex、Claude 或 Antigravity 页面时，工具箱会查找对应的桌面程序，自动补齐空白或失效的程序位置。也可点击「检测程序」或手动选择可执行文件。
3. Codex 可点击「打开 Codex 主程序」，沿用现有登录和历史。其他助手按需设置代理和工作目录，再点击「启动应用」。侧栏底部的图标用来折叠侧栏和切换明暗主题。

工具箱管理 **Codex 桌面版、Antigravity 反重力、Claude 桌面端、DeepSeek Harness** 的启动配置。各助手需要分别安装。

## 文件夹和远程控制

### 文件夹同步

1. 双方打开「文件夹 → 添加文件夹」。接收方切到「接收文件夹」，把 6 位 ID 和 6 位验证码发给分享者。分享者在「分享文件夹」输入这两组数字，选择要共享的目录。
2. 接收方点击「允许配对」，再接受文件夹邀请并选择保存位置。默认会预览并新建一个空子目录。主动选择已有目录时，需要再次确认，因为目录中已有的文件也会发给对方。此后直接选择要共享的目录，有多台已配对设备时再选接收方。
3. 两台电脑在线且允许同步时，任一方的修改和删除都会传到对方。待传输的修改可在重连后继续同步。同步引擎使用 [Syncthing](https://github.com/syncthing/syncthing)，文件副本保存在配对电脑上。[Syncthing 中继说明](https://docs.syncthing.net/users/relaying.html)

在「设置 → 文件夹同步」可选择自动同步、按分钟间隔同步或每天定时同步。自动模式会检测变更并定期补扫。双方使用定时模式时，请让同步窗口重叠。已有共享时可点击「立即同步」，引擎按需启动，并保留下次启动偏好。关闭窗口时可以在托盘继续运行，彻底退出后暂停，下次打开工具箱会恢复已启用的同步。

### OminiDesk 远程控制

1. 接收方打开「远程控制」，把本机固定设备 ID 发给对方。需要用验证码连接时，点「在 RustDesk 查看或更换」，将当前一次性验证码发给对方。
2. 发起方先填设备 ID，再填 6 位验证码，让工具箱自动连接。只填 ID 时，点「请求对方确认」，由接收方点击批准。
3. 「我的设备」可保存对方的 ID 和名称。选中设备可填入连接栏。
4. 会话默认适应窗口，可用工具栏放大、缩小或全屏。放大后用滚动条移动查看区域。工具栏有焦点时，按 `Ctrl+Alt+=` 放大、`Ctrl+Alt+-` 缩小、`Ctrl+Alt+0` 恢复适应窗口。

点「断开连接」后，工具箱会等待本次远控窗口所属的引擎进程退出。若其他会话仍共用该进程，页面会提示继续确认。此时可重试，或交由 RustDesk 查看会话状态。

OminiDesk 使用按需准备的 RustDesk 开源引擎。RustDesk 客户端使用 AGPL-3.0 许可证。[RustDesk 源码](https://github.com/rustdesk/rustdesk) · [许可证](https://github.com/rustdesk/rustdesk/blob/master/LICENCE) · [开源服务端配置](https://github.com/rustdesk/rustdesk-server/blob/master/docs/environment-variables.md)

## Codex 桌面版

| 页面 | 用途 |
| --- | --- |
| 程序启动 | 打开现有 Codex 主程序。也可选择官方登录、API 登录或本地账号池档案，设置所需网络和工作目录后点击「启动所选配置」。 |
| API 配置 | 点击「添加配置」，选择 API 登录或官方登录并输入名称。选择已添加的配置，即可编辑对应的登录设置或模型。 |
| Token 统计 | 汇总官方 `~/.codex` 与 Omini 隔离环境的 Token 消耗、缓存命中率、推理 Token、20 周活跃热力图、按模型/会话/日期/工作区明细与 CSV/JSON 导出。 |
| 账号池 | 启动或停止服务，添加成员或 API 线路，查看额度。展开设置可调整连接与调度；「检查引擎更新」会查询 CLIProxyAPI 的 GitHub 正式版。 |

停用 API 线路时，「待停用」表示选择已保存，引擎尚待确认。「已停用」表示运行中的引擎已确认。服务停止时保存的选择会在下次启动时核对。

## Antigravity 反重力

| 页面 | 用途 |
| --- | --- |
| 程序启动 | 直接选择连接方式、编辑代理地址和端口、检测或选择程序、测试线路和启动应用。有可识别的桌面端日志时显示最近会话上下文。「高级设置」收纳工作目录、附加参数、直连例外和插件操作。 |
| Token 统计 | 默认查看 Antigravity 桌面端，可切换到 CLI 或全部来源。首页显示选中时段的总用量和近 20 周活跃热力图。展开「明细和导出」查看模型、会话、按日汇总并导出。 |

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
- **增量更新**从 v2.1.4 安装版开始支持。同意更新后，工具箱会优先下载变更文件，校验后保存内容并重启。远控会话进行中时会等到会话结束。新版启动失败会恢复旧版。
- GitHub API 暂时限流时，工具箱会通过公开发布页继续检查和下载。缺少适用补丁或安装文件与基线不符时，将使用完整安装包。手动重装可直接运行正式发布的安装程序。
- **设置**可以为当前 Windows 用户开启「开机自启」。需要安静启动时，可同时勾选登录后最小化到系统托盘。
- **系统托盘**提供上次使用的配置、收藏预设和运行日志入口。在助手的启动页点击「收藏启动」即可添加当前配置。
- **运行日志**打开时定位到最新一条。停在底部时会跟随新日志，向上滚动时可以继续查看当前内容。应用在本机加密保留最近 24 小时的记录，也可将这段时间的日志导出为 TXT。

<img src="docs/images/settings.png" alt="设置页，展示开机自启和登录时最小化到系统托盘" width="900">

## 从源码运行

在 Windows x64 上安装 Python 3.11，然后运行以下命令。

```powershell
git clone https://github.com/csy5522522/Omini-Duck.git
Set-Location Omini-Duck
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

安装依赖后也可双击 `Start-Omini-Desktop.cmd`。安装包自带经过校验的 CLIProxyAPI v8.1.11。运行中修改调度时，引擎会在后台加载新策略。在「Codex 桌面版 → 账号池」点击「检查引擎更新」，有新版时再次点击版本按钮下载。下载会校验官方 SHA-256；账号池运行期间更新，下次启动服务时使用新版。引擎来源与许可证位于 [tools](tools/)。

### 构建与验证

从干净 Git 提交运行完整发布流程。先把 `$previousInstaller` 设为上一正式版安装包路径，并将其 SHA-256 文件放在旁边。客户版使用发布者预置的配对服务，构建时传入公共配置文件。[配对服务部署与打包](docs/customer-device-services.md)

```powershell
.\scripts\release_windows.ps1 -PreviousInstaller $previousInstaller -ExpectedTag v2.1.8 -DeviceServicesFile $deviceServicesFile
```

该命令会运行测试、构建并核验包内版本，从上一版实际安装的程序文件生成差量。将 `assets/` 内的完整安装包、增量 ZIP、各自的 `.sha256` 文件和 `Omini-Update.json` 一起上传至 GitHub 最新正式 Release。结果保存在 `artifacts/windows-release/` 的版本目录。

首次发布 v2.1.4 或需要更换安装路径、快捷方式等安装规则时，添加 `-FullInstallerOnly`，发布完整安装包和它的校验文件。已有 v2.1.4 的用户从下一次有匹配增量包的正式发布开始使用一键更新。

```powershell
.\build.ps1
.\scripts\build_installer.ps1
.\.venv\Scripts\python.exe -m unittest discover -v
$version = .\.venv\Scripts\python.exe app_version.py
.\.venv\Scripts\python.exe scripts/verify_compact_release.py "artifacts/releases/$version/Omini工具箱" --report "artifacts/verification/compact-release.json"
.\.venv\Scripts\python.exe scripts/verify_installer.py "artifacts/installers/$version/Omini工具箱-$version-Setup.exe" --isolated-registration --report-dir "artifacts/verification/installer"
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

要找完整流程生成的安装包，先在 `artifacts/windows-release/<版本>/<运行编号>/` 找含有 `release-manifest.json` 的运行记录。`assets/` 内有可分发的安装包和同名 SHA-256 文件，`verification/` 内有自检和升级报告。使用上一版做升级验证时，将该版安装包和同名校验文件放在同一目录。Git 忽略 `artifacts/`、`.cache/` 和本机引擎二进制。

## 版本和数据

- 默认分支为 `main`。正式版本使用 `v主版本.次版本.修订号` 标签，并在 GitHub Releases 提供安装包和对应的 `.sha256` 文件。构建版本号来自 [app_version.py](app_version.py)。
- 用户数据保存在 `%APPDATA%\Omini工具箱\`。旧版已启用的本地工作区会继续读取，覆盖安装和卸载会保留个人配置。
- 版本变更见 [CHANGELOG.md](CHANGELOG.md)。
