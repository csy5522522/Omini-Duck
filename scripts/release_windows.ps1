param(
    [Parameter(Mandatory)]
    [string]$PreviousInstaller,
    [string]$Compiler = '',
    [string]$Python = '',
    [string]$ExpectedTag = '',
    [string]$OutputDirectory = '',
    [string]$DeviceServicesFile = '',
    [switch]$FullInstallerOnly
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot

function Invoke-ReleasePython {
    param([string[]]$Arguments)
    & $Python '-X' 'utf8' @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Python command failed: $($Arguments -join ' ')" }
}

function Invoke-ReleaseGit {
    param([string[]]$Arguments)
    & git @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Git command failed: $($Arguments -join ' ')" }
}

function Get-CleanCommit {
    param([switch]$TrackedOnly)
    $untracked = if ($TrackedOnly) { 'no' } else { 'normal' }
    $status = Invoke-ReleaseGit @('status', '--porcelain', "--untracked-files=$untracked")
    if ($status) { throw 'Commit the Windows release source before building. The worktree must be clean.' }
    return Invoke-ReleaseGit @('rev-parse', 'HEAD')
}

if ($env:OS -ne 'Windows_NT') { throw 'Build the Windows release on Windows.' }
$previous = (Resolve-Path -LiteralPath $PreviousInstaller).Path
if ($Compiler) { $Compiler = (Resolve-Path -LiteralPath $Compiler).Path }
if ($Python) {
    $Python = (Resolve-Path -LiteralPath $Python).Path
} else {
    $venv = Join-Path $root '.venv/Scripts/python.exe'
    if (Test-Path -LiteralPath $venv -PathType Leaf) {
        $Python = $venv
    } else {
        $Python = & py -3.11 -B -c 'import sys; print(sys.executable)'
        if ($LASTEXITCODE -ne 0 -or -not $Python) { throw 'Install 64-bit Python 3.11 or pass -Python.' }
    }
}

if ($OutputDirectory) {
    $out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
} else {
    $out = Join-Path $root 'artifacts/windows-release'
}

Push-Location $root
try {
    $commit = Get-CleanCommit
    $version = Invoke-ReleasePython @('-B', 'app_version.py')
    if ($version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$') { throw 'Expected a three-part formal application version.' }
    $tag = "v$version"
    if ($ExpectedTag -and $ExpectedTag -cne $tag) { throw "Expected tag $ExpectedTag does not match source version $tag." }

    $tagAtHead = $false
    if (Invoke-ReleaseGit @('tag', '--list', $tag)) {
        $tagCommit = Invoke-ReleaseGit @('rev-parse', "${tag}^{commit}")
        if ($commit -ne $tagCommit) { throw "Existing tag $tag does not point to HEAD." }
        $tagAtHead = $true
    }

    $olderTags = Invoke-ReleaseGit @('tag', '--merged', $commit, '--list', 'v*')
    $previousTag = $olderTags |
        Where-Object { $_ -cmatch '^v[0-9]+\.[0-9]+\.[0-9]+$' -and [version]$_.Substring(1) -lt [version]$version } |
        Sort-Object { [version]$_.Substring(1) } -Descending |
        Select-Object -First 1
    if (-not $previousTag) { throw 'No previous formal Git tag is reachable from this commit.' }
    $previousVersion = $previousTag.Substring(1)
    $previousSource = (Invoke-ReleaseGit @('show', "${previousTag}:app_version.py")) -join [Environment]::NewLine
    $previousAssignment = [regex]::Match($previousSource, '(?m)^APP_VERSION\s*=\s*"([^"]+)"')
    if ($previousAssignment.Groups[1].Value -cne $previousVersion) {
        throw "Previous Git tag $previousTag does not match its source version."
    }

    $checkPrevious = 'import sys; from pathlib import Path; sys.path.insert(0, str(Path.cwd() / "src")); from updater import local_installer; candidate = local_installer(sys.argv[1], sys.argv[2]); sys.exit(0 if candidate.version == sys.argv[2] else f"Expected previous installer v{sys.argv[2]}")'
    Invoke-ReleasePython @('-B', '-c', $checkPrevious, $previous, $previousVersion)
    $previousHash = (Get-FileHash -LiteralPath $previous -Algorithm SHA256).Hash.ToLowerInvariant()

    $checkPython = 'import json, platform, sys; from importlib.metadata import version; assert sys.version_info[:2] == (3, 11) and platform.machine().lower() in ("amd64", "x86_64"), "Windows release requires 64-bit Python 3.11"; print(json.dumps({"python": platform.python_version(), **{name: version(name) for name in ("PySide6-Essentials", "PyInstaller", "requests", "PySocks")}}))'
    $runtime = Invoke-ReleasePython @('-B', '-c', $checkPython) | ConvertFrom-Json

    $runId = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
    $staging = Join-Path (Join-Path $out $tag) $runId
    $dist = Join-Path $staging 'portable'
    $work = Join-Path $staging 'build'
    $installers = Join-Path $staging 'installers'
    $reports = Join-Path $staging 'verification'
    $assets = Join-Path $staging 'assets'
    $deltaName = "Omini-Toolbox-$previousVersion-to-$version-Delta.zip"
    $delta = Join-Path $reports $deltaName
    $appName = 'Omini' + [char]0x5DE5 + [char]0x5177 + [char]0x7BB1
    $release = Join-Path $dist $appName
    $setup = Join-Path $installers "$appName-$version-Setup.exe"
    New-Item -ItemType Directory -Path $staging | Out-Null
    Write-Host "Building $tag from $commit in $staging"

    Invoke-ReleasePython @('-B', '-m', 'unittest', 'discover', '-v')
    & (Join-Path $PSScriptRoot 'build_release.ps1') -DistDir $dist -WorkDir $work -Python $Python -RequirePinnedEngine -DeviceServicesFile $DeviceServicesFile
    $installerOptions = @{
        Version = $version
        Compiler = $Compiler
        ReleaseDir = $release
        Python = $Python
        OutputDirectory = $installers
    }
    & (Join-Path $PSScriptRoot 'build_installer.ps1') @installerOptions
    $setupHash = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash.ToLowerInvariant()
    Invoke-ReleasePython @('-B', 'scripts/verify_compact_release.py', $release, '--expected-version', $version,
                          '--report', (Join-Path $reports 'compact-release.json'))
    $verifyArgs = @('-B', 'scripts/verify_installer.py', $setup, '--release-dir', $release,
                    '--previous-installer', $previous, '--isolated-registration',
                    '--report-dir', (Join-Path $reports 'installer'))
    if (-not $FullInstallerOnly) { $verifyArgs += @('--delta-output', $delta) }
    Invoke-ReleasePython $verifyArgs

    if ((Get-CleanCommit -TrackedOnly) -ne $commit) { throw 'The source commit changed during the release build.' }
    if ((Get-FileHash -LiteralPath $previous -Algorithm SHA256).Hash -ne $previousHash) {
        throw 'The previous installer changed during the release build.'
    }
    New-Item -ItemType Directory -Path $assets | Out-Null
    $assetName = "Omini-Toolbox-$version-Setup.exe"
    $assetPath = Join-Path $assets $assetName
    Copy-Item -LiteralPath $setup -Destination $assetPath
    $sha = (Get-FileHash -LiteralPath $assetPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($setupHash -cne $sha) {
        throw 'The staged release asset differs from the installer that was verified.'
    }
    "$sha  $assetName" | Set-Content -LiteralPath "$assetPath.sha256" -Encoding ascii
    $manifest = [ordered]@{
        version = $version
        expected_tag = $tag
        tag_at_head = $tagAtHead
        commit = $commit
        previous_tag = $previousTag
        previous_installer_sha256 = $previousHash
        runtime = $runtime
        engine_sha256 = (Get-FileHash -LiteralPath (Join-Path $release 'tools/cli-proxy-api.exe') -Algorithm SHA256).Hash.ToLowerInvariant()
        asset = $assetName
        asset_sha256 = $sha
    }
    if (-not $FullInstallerOnly) {
        Copy-Item -LiteralPath $delta -Destination $assets
        Copy-Item -LiteralPath "$delta.sha256" -Destination $assets
        $manifest['delta_asset'] = $deltaName
        $manifest['delta_sha256'] = (Get-FileHash -LiteralPath $delta -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    Invoke-ReleasePython @('-B', 'scripts/build_update_feed.py', '--assets', $assets, '--version', $version)
    $manifest | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $staging 'release-manifest.json') -Encoding utf8
    Write-Output "Release assets: $assets"
} finally {
    Pop-Location
}
