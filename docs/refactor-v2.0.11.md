# v2.0.11 代码梳理与重构验证

本次以 v2.0.11 的 `3ae3d30` 为行为基线，开始时工作区干净。Omini Duck 是一个 Windows 桌面工具箱，用于启动四种 AI 客户端、管理 Codex 账号池与 API 线路、分别查看各客户端的 Token 用量，以及保存本地提示词。

源码启动脚本默认使用 Python 3.11，界面使用 PySide6 Essentials 6.8.3，带代理的 HTTP 请求使用 Requests 和 PySocks。Windows 构建用 PyInstaller 生成便携目录，再由 Inno Setup 制作安装包。

## 从哪里启动

| 入口 | 实际调用 |
| --- | --- |
| 双击 `Start-Omini-Desktop.cmd` | 优先使用项目虚拟环境，否则使用 Python 3.11，通过根目录 `app.py` 执行 `src/app.py`。测试中的 `import app` 也由根入口转发到同一个模块。 |
| 双击打包的 EXE | `Omini工具箱.spec` 直接打包 `src/app.py`，加载 `src/runtime_hook.py`。资源位置由 `src/project_paths.py` 解析。 |
| 普通启动 | `src/app.py::main` 创建 Qt 应用和 `MainWindow`，装配侧栏、助手页、提示词、设置、托盘和更新控制器，再进入 Qt 事件循环。退出时处理编辑器保存、后台线程结束及待安装更新。 |
| 自检入口 | `--self-test-desktop`、`--self-test-ai-assistants`、`--self-test-update` 分别装入 `src/self_tests/` 下的同名功能模块。发布校验脚本通过生成的 EXE 调用这三个入口。 |

## 模块和调用关系

| 职责 | 涉及文件及调用方向 |
| --- | --- |
| 窗口、主题和设置 | `src/app.py` 将侧栏选择传给各页面。`desktop_settings.py` 管理本机设置和开机启动，`welcome_page.py`、`desktop_theme.py`、`window_caption.py`、`ui_layout.py` 处理外观与布局。下列模块名均位于 `src/`。 |
| 客户端启动和代理 | `ai_assistants_page.py` 接收用户操作、保存启动选项、调度后台工作，`ai_assistants.py` 检测程序、校验代理、构造子进程环境并启动客户端。Codex 的官方、API 预设和账号池启动环境由 `codex_environments.py` 区分。 |
| 本地账号池与线路 | `ai_assistants.py::PoolClient` 管理本地 CLIProxyAPI 进程、成员及其调度。`api_members.py` 处理多协议 API 线路，`codex_quota.py` 整理额度结果，再由页面展示。`cli_proxy_engine.py` 处理从 GitHub 获取引擎版本、校验下载及安装。 |
| Antigravity | `antigravity_panel.py` 提供插件设置和上下文轮询，`antigravity_plugin.py` 读取配置、检查宿主、安装和还原插件。`ai_assistants_page.py` 负责按启动选项串起以上操作。 |
| 四个客户端的统计 | `token_stats_panel.py` 负责筛选、后台读取和导出。`token_stats.py` 分别扫描 Codex 会话和 Antigravity 日志、台账。`extra_token_stats.py` 预览、校验和导入 Claude Desktop、DeepSeek Harness 各自的数据，分文件保存到工作区的 `token-usage/claude_desktop.json` 与 `token-usage/deepseek.json`。 |
| 提示词、历史和兼容 | `prompt_library.py` 负责卡片的增删改、自动保存及冲突副本。`assistant_data.py` 管理加密写入、备份恢复与 24 小时操作历史，底层使用 `desktop_credentials.py` 调用 Windows DPAPI。`app.py::assistant_workspace` 用 `account_client.py` 读取旧身份并定位已有本地工作区。 |
| 工具箱更新、构建、测试 | `updater_page.py` 驱动 `updater.py` 校验工具箱安装包。构建依赖位于 `requirements.txt`，版本取自 `app_version.py`。PyInstaller、`release_packaging.py`、`tools/` 提供便携包及固定版本的引擎，`scripts/build_installer.ps1` 和 `installer/OminiToolbox.iss` 生成安装包。`tests/` 为 unittest 回归用例。 |

## 一次 Codex 用量刷新

1. 用户打开 Codex 的 Token 统计页，或改变时间范围和来源。`TokenStatsPanel.showEvent` 或控件信号触发 `refresh`，`_start_scan` 读取当前筛选条件。
2. `_start_work` 启动 `_StatsScanWorker`，在后台调用 `scan_codex_usage`。该函数按来源读取本机或隔离环境的 JSONL 会话，识别重复快照和复制的事件，按现有规则区分输入、缓存、输出和推理 Token。
3. 每个有效事件计入所在日期的热力图。属于所选日期范围的事件同时计入报表的会话、模型、工作区、费用及汇总。返回时按日期倒序构建明细，每行各自持有一份数据。
4. 线程结束后，`_on_worker_finished` 核对线程身份和停止状态，再由 `_on_report` 更新卡片和图表。失败时保留上次成功结果。导出还会核对当前筛选条件，避免把上一次筛选的结果当成新数据导出。

## 具体修改及兼容性

| 修改 | 核对的基线行为 |
| --- | --- |
| `src/token_stats.py` 合并 Codex 重复的逐日累加 | 每个事件只累加一次每日计数。日期范围外仍可出现在热力图，费用仍按原时间范围统计。`daily` 与 `heatmap` 各自的行可独立修改。对应断言位于 `tests/test_token_stats_and_antigravity.py`。 |
| `src/ai_assistants_page.py` 集中插件后台操作的重复代码 | 自动安装、启动前还原、手动安装和手动还原保留各自的触发条件、下载选项和状态栏。成功时先刷新状态，再执行原回调。失败时显示错误并写入原类型的日志。 |
| `src/ui_layout.py` 复用父滚动区查找 | `src/ai_assistants_page.py` 和 `src/token_stats_panel.py` 保留原 Qt 类、方法签名和事件入口。下拉列表打开时仍走 Qt 原行为，关闭时滚动外层表单。 |
| `src/account_client.py` 合并旧会话读取 | 两个读取接口复用解密、解析和服务地址匹配，分别校验自己的字段。损坏或服务不匹配时，令牌返回空字符串，身份返回 `None`。`tests/test_desktop_settings.py` 补充覆盖同一文件中一个字段有效而另一个无效的情形。 |
| 清理测试中的闲置名字 | 删除 `tests/test_pool_scheduling.py` 的未使用导入及 `tests/test_ai_assistants.py` 的未使用赋值。模拟网关仍读取并解析整个请求体。 |

静态引用核对覆盖了导入、字符串方法名、Qt 信号连接和事件覆写、命令行入口及 PyInstaller 配置。例如 `TokenStore` 仍由历史兼容测试引用，`apply_cloud` 是可导入类上的公开方法，因此这两个入口都予以保留。

## 验证记录

本轮日志和差分脚本位于本机的 `artifacts/verification/refactor-20261202-094843/`，该目录由 Git 忽略。

| 检查 | 实测结果 | 本机记录 |
| --- | --- | --- |
| 全量 unittest | 基线 195 项通过，51.067 秒。修改后 196 项通过，51.914 秒。两次均无跳过。新增 1 项旧会话回归，并在原有用量测试中补充每日数据独立性的断言。 | `baseline-tests.log`、`final-tests.log` |
| 静态与接口 | Ruff 的 F 类检查由 2 项降为 0。57 个 Python/spec 文件编译检查及 4 个 PowerShell 脚本语法检查通过。基线的 30 个模块全部可导入，原有 902 个模块级名字仍在，核对的函数签名、类结构与 217 项 Qt 回调、连接和对象名均一致。 | `baseline-lint.log`、`static-check.log`、`interface-comparison.json` |
| 用量 | 144 组 Codex 基线与修改后的完整报告一致，CSV/JSON 逐字节一致。另对四个面板做了四个阶段的导入与筛选，共对比 16 份报告及其导出。Claude 导入 79 Token、DeepSeek 导入 139 Token，切换 Codex 或 Antigravity 的来源后，两份导入数据各自保留。 | `stats-differential-expanded.log`、`stats-differential.py` |
| 旧数据与 UI | 使用 Windows DPAPI 实测 392 组会话内容与地址组合，两个读取接口的新旧结果相同。原版和新版能够互读对方保存的文件。另验证了两个下拉框、滚动转发和四条插件路径的进度、成功与失败回调。 | `session-comparison.log`、`compare_session.py`、`ui-verification.md` |
| Windows 构建 | PyInstaller 便携包和 Inno Setup 安装包均构建成功。打包前后校验了固定 CLIProxyAPI 8.1.11 x64 的 SHA-256。便携版通过桌面、助手、更新三个自检入口，版本为 2.0.11。 | `portable-final-build.log`、`compact-release.json`、`installer-build.log` |
| 安装、升级、卸载 | 使用单独的注册项和临时目录，从 v2.0.10 安装包原位升级到此次构建，再执行卸载。37 项检查通过，覆盖提示词库、导入的 Token、旧身份、成员和日志的保留，以及原有安装注册项。 | `installer-verification/installer-report.json` |

从项目根目录可用 `py -3.11 -X utf8 -B -m unittest discover -v` 复跑全量测试。各组改动可在本地分支 `codex/refactor-v2.0.11` 分开查看或回滚。统计、旧会话和插件的额外差分验证使用合成数据。本次未验证真实第三方账号的 OAuth 登录、付费模型调用或生产客户端上的插件安装。构建验证针对 Windows x64。
