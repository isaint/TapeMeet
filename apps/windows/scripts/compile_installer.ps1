[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$windowsRoot = Split-Path -Parent $PSScriptRoot
$repositoryRoot = (Resolve-Path (Join-Path $windowsRoot '..\..')).Path
$version = (Get-Content -Raw (Join-Path $repositoryRoot 'VERSION')).Trim()
if ($version -notmatch '^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$') {
    throw "Root VERSION is not plain semver: $version"
}
$iscc = & (Join-Path $PSScriptRoot 'find_iscc.ps1')
$issPath = Join-Path $windowsRoot 'installer\AIMeetings.iss'
& $iscc "/DAppVersion=$version" $issPath
if ($LASTEXITCODE -ne 0) { throw 'ISCC failed.' }
$setup = Join-Path $windowsRoot "dist\AIMeetings-Setup-$version-x64.exe"
if (-not (Test-Path $setup)) { throw "Installer not found after ISCC: $setup" }
Write-Host "Compiled: $setup"
