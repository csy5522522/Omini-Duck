param(
    [string]$DistDir = '',
    [string]$WorkDir = '',
    [string]$Python = '',
    [switch]$RequirePinnedEngine
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$originalEpoch = $env:SOURCE_DATE_EPOCH
$originalSeed = $env:PYTHONHASHSEED
Push-Location $root
try {
    # Stable archive ordering and PE timestamps keep unchanged binaries out of small patches.
    if (-not $env:SOURCE_DATE_EPOCH) { $env:SOURCE_DATE_EPOCH = '1577836800' }
    $env:PYTHONHASHSEED = '0'
    if (-not $Python) {
        $localPython = Join-Path $root '.venv/Scripts/python.exe'
        if (Test-Path -LiteralPath $localPython -PathType Leaf) { $Python = $localPython }
    }
    if ($Python) { $Python = (Resolve-Path -LiteralPath $Python).Path }

    function Invoke-DesktopPython {
        param([string[]]$Arguments)
        if ($Python) { & $Python @Arguments }
        else { & py -3.11 @Arguments }
        if ($LASTEXITCODE -ne 0) { throw "Python command failed: $Arguments" }
    }

    $version = (Invoke-DesktopPython @('app_version.py')).Trim()
    if (-not $DistDir) { $DistDir = "artifacts/releases/$version" }
    if (-not $WorkDir) { $WorkDir = ".cache/build/$version" }
    $dist = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DistDir)
    $work = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($WorkDir)
    $appName = 'Omini' + [char]0x5DE5 + [char]0x5177 + [char]0x7BB1
    $spec = Join-Path $root ($appName + '.spec')

    Invoke-DesktopPython @('-c', 'import socks')
    Invoke-DesktopPython @('src/antigravity_runtime.py', $root)
    if (-not (Test-Path -LiteralPath (Join-Path $root 'tools/cli-proxy-api.exe') -PathType Leaf)) {
        Invoke-DesktopPython @('scripts/fetch_cliproxyapi.py')
    }
    if ($RequirePinnedEngine) {
        Invoke-DesktopPython @('scripts/fetch_cliproxyapi.py', '--verify', (Join-Path $root 'tools/cli-proxy-api.exe'))
    }
    Invoke-DesktopPython @('-m', 'PyInstaller', '--noconfirm', '--distpath', $dist, '--workpath', $work, $spec)
    $release = Join-Path $dist $appName
    Invoke-DesktopPython @('src/release_packaging.py', '--copy-tools', (Join-Path $release 'tools'))
    Invoke-DesktopPython @('src/antigravity_runtime.py', $release)
    if ($RequirePinnedEngine) {
        Invoke-DesktopPython @('scripts/fetch_cliproxyapi.py', '--verify', (Join-Path $release 'tools/cli-proxy-api.exe'))
    }
    Copy-Item -LiteralPath (Join-Path $root 'README.md') -Destination (Join-Path $release 'README.md') -Force
    Invoke-DesktopPython @('scripts/pro_media.py', (Join-Path $release 'tools/media'))
    $guide = Get-Item -LiteralPath (Join-Path $root 'installer/安装版使用说明.txt')
    Copy-Item -LiteralPath $guide.FullName -Destination (Join-Path $release $guide.Name) -Force
    Write-Output ('Built: ' + (Join-Path $release ($appName + '.exe')))
} finally {
    $env:SOURCE_DATE_EPOCH = $originalEpoch
    $env:PYTHONHASHSEED = $originalSeed
    Pop-Location
}
