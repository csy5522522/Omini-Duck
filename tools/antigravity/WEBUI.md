# Gemini 反重力内嵌界面

`dist/` 由 lbjlaq 和项目贡献者的 [Antigravity Tools v5.0.7](https://github.com/lbjlaq/Antigravity-Manager/tree/v5.0.7) 前端构建，适配内容沿用 [CC BY-NC-SA 4.0](LICENSE.txt)。上游版本为 `811ab836aed13981466039b0403707dde0186d0c`。服务程序和 WebView2 组件的来源见 [NOTICE.txt](NOTICE.txt)。

## 运行方式

- Omini 在 WebView2 中显示本机服务提供的静态页面。静态文件和 `/api/` 同源，页面导航使用哈希路由，首次运行无需下载源码或安装 Node.js。
- 宿主在加载页面前将临时管理密钥放入 `sessionStorage.abv_admin_api_key`。管理接口仍校验身份，密钥失效后页面提示重新连接。界面默认简体中文，读取 `sessionStorage.omini_theme` 的 `light` 或 `dark`，收到窗口事件 `omini-theme` 后立即切换，保留上游主题配置。
- 顶部保留九个页面的入口，窄窗口下调整图表、账号筛选和设置布局。移除独立窗口控件、桌面更新、推广入口和独立管理密码设置。仅提供本机管理。
- 点击 OAuth 授权后由宿主处理外部登录请求，回调由本机服务接收。保留令牌、JSON、默认数据库等导入方式。Web 模式缺少桌面原生接口，隐藏自选数据库路径、原生客户端补丁等操作。停止代理转发后仍可使用管理界面。

## 切换账号

账号列表和卡片的「切换」主按钮默认切换 Antigravity 桌面版。右侧箭头可选 IDE、JetBrains 插件或 AGY CLI。从概览的「当前账号」进入时，主按钮沿用选中的客户端。「更多」和概览推荐账号也走同一条切换流程。

前端通过 WebView2 向 Omini 发送 `status` 或 `switch` 消息。切换请求只携带请求 ID、账号 ID 和目标客户端，宿主负责确认、执行和核验。页面只接受请求 ID 匹配的 `omini-account-result`，核对目标客户端返回的账号 ID 后更新登录标记，并重新加载账号列表。切换期间禁止重复提交，过期查询不会覆盖新状态。没有宿主连接时会提示重新打开内嵌页面。管理器的 HTTP 切换接口和上次选择记录均不参与客户端登录状态判定。

## 使用已有开发缓存重新构建

本次构建使用 Node.js 26.13.1、Vite 7.3.6 和上游锁文件。开发机的 `.cache/antigravity-upstream` 为现有的只读版本快照，`.cache/omini-webui507` 为独立前端副本，包含本次适配脚本和样式。这两个缓存目录均不随安装包和仓库发布。以下命令仅适用于已保留该缓存的开发机。

账号切换的源码增量保存在 [webui-accounts.patch](../../scripts/webui-accounts.patch)。现有开发缓存已应用补丁，使用缓存里的依赖直接构建即可。请勿在已适配的目录再次运行 `adapt.py`，它会覆盖部分修改。

```powershell
Push-Location .cache/omini-webui507
node --max-old-space-size=6144 node_modules/vite/bin/vite.js build
Pop-Location
```

如果从仅完成原有 Omini 界面适配的 v5.0.7 前端副本重建，先在仓库根目录执行以下命令，再执行上述构建命令。

```powershell
git apply --no-index --ignore-space-change --check --directory=.cache/omini-webui507 scripts/webui-accounts.patch
git apply --no-index --ignore-space-change --directory=.cache/omini-webui507 scripts/webui-accounts.patch
```

缓存中的 `check.py` 通过 Playwright 在临时数据目录和随机端口验证本机服务、页面导航、主题切换和授权入口。`check-accounts.py` 使用模拟账号和 WebView2 回包验证各个切换入口、取消、状态不一致、重复操作和宿主缺失。构建关闭源码映射，只保留静态资源、图标和许可文件。验证后整体替换 `tools/antigravity/dist`，再使用 `src/antigravity_runtime.py` 的 `web_digest` 核对并更新静态资源摘要。
