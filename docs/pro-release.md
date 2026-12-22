# Omini Duck Pro 发布流程

专业版使用独立的 `pro-vX.Y.Z` 标签和完整安装包。普通版的发布脚本和增量清单不适用于专业版。

在 `pro` 分支更新 app_version.py、CHANGELOG.md、README.md、安装说明与 server/pro/www 中的版本，提交后在仓库根目录的 PowerShell 执行。需要 Windows x64、Python 3.11、requirements.txt 依赖及 Inno Setup 6.7.3+。

```powershell
$python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$version = & $python app_version.py
& $python -m unittest discover -v
.\scripts\build_release.ps1 -Python $python -RequirePinnedEngine
.\scripts\build_installer.ps1 -Python $python
& $python scripts/verify_compact_release.py "artifacts/releases/$version/Omini工具箱" --expected-version $version --report "artifacts/verification/pro-compact-$version.json"
& $python scripts/verify_installer.py "artifacts/installers/$version/Omini-Duck-Pro-$version-Setup.exe" --isolated-registration --report-dir "artifacts/verification/pro-$version"
& $python scripts/verify_pro_release.py
```

每一步成功后再继续。最后一步会校验 Windows 产品名、版本、组件与安装包哈希、安装测试结果和 Git 提交，生成 `artifacts/installers/<版本>/release-manifest.json`。核对清单后再打标签。若需要分发安装包，使用对应标签创建 GitHub Pre-release，上传 EXE 和同名 .sha256，保留普通版的 Latest。

可选的 Docker 连通性测试服务只需部署 server/pro 的内容。进入服务器上对应目录后执行 `docker compose up -d --wait`，再经 SSH 本地转发访问 18223 端口的 /version.json。
