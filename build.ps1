param(
    [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
Push-Location $root
try {
    if (-not $Python) {
        $localPython = Join-Path $root '.venv/Scripts/python.exe'
        if (Test-Path -LiteralPath $localPython -PathType Leaf) { $Python = $localPython }
    }
    if ($Python) {
        $Python = (Resolve-Path -LiteralPath $Python).Path
        & $Python -m pip install -r requirements.txt
    } else {
        & py -3.11 -m pip install -r requirements.txt
    }
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the build dependencies.' }
    & (Join-Path $root 'scripts/build_release.ps1') -Python $Python
} finally {
    Pop-Location
}
