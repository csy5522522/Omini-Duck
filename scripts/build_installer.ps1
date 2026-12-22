param(
    [string]$Version = '',
    [string]$Compiler = '',
    [string]$ReleaseDir = '',
    [string]$Python = '',
    [string]$OutputDirectory = ''
)

$ErrorActionPreference = 'Stop'
$installerRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
if (-not $Python) {
    $localPython = Join-Path $installerRoot '.venv/Scripts/python.exe'
    if (Test-Path -LiteralPath $localPython -PathType Leaf) { $Python = $localPython }
}
$versionScript = Join-Path $installerRoot 'app_version.py'
if ($Python) { $sourceVersion = & $Python $versionScript }
else { $sourceVersion = & py -3.11 $versionScript }
if ($LASTEXITCODE -ne 0) { throw 'Application version could not be read.' }
$sourceVersion = $sourceVersion.Trim()
if (-not $Version) { $Version = $sourceVersion }
if ($Version -ne $sourceVersion) { throw 'Installer version must match app_version.py. Check out the corresponding tag to build an earlier release.' }
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw 'Version must have three numeric components.' }
$releasePath = $ReleaseDir
if (-not $releasePath) {
    $releasePath = Join-Path $installerRoot ("artifacts/releases/$Version/Omini工具箱")
}
$releasePath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($releasePath)
if (-not (Test-Path -LiteralPath (Join-Path $releasePath 'tools/cli-proxy-api.exe'))) {
    throw "Complete release is missing: $releasePath"
}
if (-not $Compiler) {
    $compilerCandidates = @(
        (Join-Path $installerRoot '.cache/installer-tools/inno-compiler/ISCC.exe'),
        (Join-Path $installerRoot '.cache/installer-tools/inno-setup/ISCC.exe'),
        "${env:ProgramFiles(x86)}/Inno Setup 6/ISCC.exe",
        "$env:ProgramFiles/Inno Setup 6/ISCC.exe",
        "$env:LOCALAPPDATA/Programs/Inno Setup 6/ISCC.exe"
    )
    $Compiler = $compilerCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
}
if (-not $Compiler) { throw 'Install Inno Setup 6.7.3+ or pass -Compiler with the path to ISCC.exe.' }
if (-not $OutputDirectory) {
    $OutputDirectory = Join-Path $installerRoot "artifacts/installers/$Version"
}
$outputPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
New-Item -ItemType Directory -Path $outputPath -Force | Out-Null
& $Compiler '/Qp' "/O$outputPath" "/DAppVersion=$Version" "/DReleaseDir=$releasePath" (Join-Path $installerRoot 'installer/OminiToolbox.iss')
if ($LASTEXITCODE -ne 0) { throw 'Installer compilation failed.' }
$setupFile = Join-Path $outputPath "Omini-Duck-Pro-$Version-Setup.exe"
$checksum = Get-FileHash -LiteralPath $setupFile -Algorithm SHA256
$checksum.Hash.ToLower() + '  ' + (Split-Path -Leaf $setupFile) | Set-Content -LiteralPath ($setupFile + '.sha256') -Encoding utf8
Write-Output "Installer ready: $setupFile"
