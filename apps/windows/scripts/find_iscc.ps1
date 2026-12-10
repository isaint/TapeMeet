<#
.SYNOPSIS
  Locate the Inno Setup 6 compiler.

.DESCRIPTION
  Single source of truth for where ISCC.exe lives, so the preflight check in
  build_installer.ps1 and the actual invocation in compile_installer.ps1 can never
  disagree. Two copies of this list would drift, and the failure mode of a drifted
  list is the worst kind: the preflight passes and the build still dies at the end.

  Writes the resolved path to the pipeline. Throws when Inno Setup is not installed.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

$candidates = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
)

$iscc = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $iscc) {
    throw @"
Inno Setup 6 was not found. Install it with one of:
    winget install --id JRSoftware.InnoSetup -e
    choco install innosetup --yes
Looked in:
    $($candidates -join "`n    ")
"@
}
$iscc
