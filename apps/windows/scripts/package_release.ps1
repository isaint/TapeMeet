<#
.SYNOPSIS
  Sort the build output into release categories.

.DESCRIPTION
  dist\TapeMeet-<version>\
    Windows-x64-Installer\TapeMeet-Setup-<version>-x64.exe   standard installer (recommended)
    Windows-x64-Portable\TapeMeet-<version>-x64-Portable.zip  no-install zip (TapeMeet\app, runtime, python)
    SHA256SUMS.txt
    README.txt

  Run after build_installer.ps1 (which calls it), or on its own once build\ and the
  compiled setup exist. -SkipPortable keeps only the installer category.
#>
[CmdletBinding()]
param(
    [switch] $SkipPortable
)

$ErrorActionPreference = 'Stop'
$windowsRoot = Split-Path -Parent $PSScriptRoot
$repositoryRoot = (Resolve-Path (Join-Path $windowsRoot '..\..')).Path
$version = (Get-Content -Raw (Join-Path $repositoryRoot 'VERSION')).Trim()
$dist = Join-Path $windowsRoot 'dist'
$build = Join-Path $windowsRoot 'build'
$release = Join-Path $dist "TapeMeet-$version"
$installerDir = Join-Path $release 'Windows-x64-Installer'
$portableDir = Join-Path $release 'Windows-x64-Portable'

$setupName = "TapeMeet-Setup-$version-x64.exe"
$setup = Join-Path $dist $setupName
if (-not (Test-Path $setup)) { $setup = Join-Path $installerDir $setupName }
if (-not (Test-Path $setup)) { throw "Installer not found: $setupName (run build_installer.ps1 first)" }

New-Item -ItemType Directory -Force -Path $installerDir | Out-Null
Get-ChildItem $installerDir -File | Where-Object { $_.Name -ne $setupName } | Remove-Item -Force
if (-not $SkipPortable) {
    if (Test-Path $portableDir) { Get-ChildItem $portableDir -File | Remove-Item -Force }
    New-Item -ItemType Directory -Force -Path $portableDir | Out-Null
}
if ((Split-Path -Parent $setup) -ne $installerDir) {
    Move-Item -Force $setup (Join-Path $installerDir $setupName)
}
# Flat leftovers from older layouts (AIMeetings-Setup-*.exe in dist\) are not part of this release.
Get-ChildItem $dist -File -Filter '*-Setup-*.exe' -ErrorAction SilentlyContinue | Remove-Item -Force

if (-not $SkipPortable) {
    foreach ($part in 'app', 'runtime', 'python') {
        if (-not (Test-Path (Join-Path $build $part))) { throw "build\$part is missing; run build_installer.ps1 first." }
    }
    if (-not (Test-Path (Join-Path $build 'app\TapeMeet.exe'))) { throw 'build\app\TapeMeet.exe is missing.' }
    $stage = Join-Path $dist '.portable-stage'
    if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
    $root = Join-Path $stage 'TapeMeet'
    New-Item -ItemType Directory -Force -Path $root | Out-Null
    foreach ($part in 'app', 'runtime', 'python') {
        Copy-Item -Recurse -Force (Join-Path $build $part) (Join-Path $root $part)
    }
    Get-ChildItem $root -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
    Copy-Item (Join-Path $windowsRoot 'installer\README-release.txt') (Join-Path $root 'README.txt')
    $zip = Join-Path $portableDir "TapeMeet-$version-x64-Portable.zip"
    if (Test-Path $zip) { Remove-Item -Force $zip }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($root, $zip, [System.IO.Compression.CompressionLevel]::Optimal, $true)
    Remove-Item -Recurse -Force $stage
}

$template = Get-Content -Raw -Encoding UTF8 (Join-Path $windowsRoot 'installer\README-release.txt')
$utf8 = New-Object System.Text.UTF8Encoding($true)
[System.IO.File]::WriteAllText((Join-Path $release 'README.txt'), $template.Replace('{VERSION}', $version), $utf8)

$lines = Get-ChildItem $release -Recurse -File | Where-Object { $_.Name -ne 'SHA256SUMS.txt' -and $_.Extension -in '.exe', '.zip' } |
    Sort-Object FullName | ForEach-Object {
        $hash = (Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        $relative = $_.FullName.Substring($release.Length + 1).Replace('\', '/')
        "$hash  $relative"
    }
[System.IO.File]::WriteAllText((Join-Path $release 'SHA256SUMS.txt'), (($lines -join "`n") + "`n"), (New-Object System.Text.UTF8Encoding($false)))

Write-Host "Release layout: $release"
Get-ChildItem $release -Recurse -File | ForEach-Object {
    Write-Host ("  {0,-60} {1,8:N1} MB" -f $_.FullName.Substring($release.Length + 1), ($_.Length / 1MB))
}
