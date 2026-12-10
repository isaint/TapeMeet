<#
.SYNOPSIS
  Build the TapeMeet for Windows installer and portable package.

.DESCRIPTION
  Produces dist\TapeMeet-<version>\{Windows-x64-Installer,Windows-x64-Portable} from a clean publish of the tray app,
  the shared transcription runtime, embedded Python, and an LGPL FFmpeg build.

  Python and FFmpeg are cached under build\vendor and reused. Pass -RefreshPython or
  -RefreshFFmpeg to rebuild either payload deliberately.
#>
[CmdletBinding()]
param(
    [string] $Configuration = 'Release',
    # BtbN Auto-Build 2026-12-09 12:43, FFmpeg 9.1 release branch (LGPL, shared).
    # BtbN prunes dated autobuild tags after a few weeks (the previous 2026-08-24 pin
    # now returns 404). The digest stays pinned: a fresh machine needs the cached
    # build\vendor\ffmpeg-lgpl, or a deliberate re-pin to a current tag + digest.
    [string] $FFmpegUrl = 'https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-12-09-12-43/ffmpeg-n9.1-16-gc287508b84-win64-lgpl-shared-9.1.zip',
    [string] $FFmpegSha256 = 'f280b79cf82dc5a0ef661843c986b74058b17574513b9f0fb10e694feed67e19',
    [switch] $RefreshPython,
    [switch] $RefreshFFmpeg,
    [switch] $SkipTests,
    [switch] $SkipInstaller
)

$ErrorActionPreference = 'Stop'
# Windows PowerShell 5.1 defaults to TLS 1.0/1.1; modern hosts (PyPI / python.org / GitHub) require TLS 1.2+.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$windowsRoot = Split-Path -Parent $PSScriptRoot
$repositoryRoot = (Resolve-Path (Join-Path $windowsRoot '..\..')).Path
$runtimeSource = Join-Path $repositoryRoot 'packages\transcription-runtime'
$build = Join-Path $windowsRoot 'build'
$dist = Join-Path $windowsRoot 'dist'
$vendor = Join-Path $build 'vendor'
$downloads = Join-Path $vendor 'downloads'

function Step($message) { Write-Host "==> $message" -ForegroundColor Cyan }

$PythonVersion = '3.12.8'
$PythonUrl = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip"
$PythonSha256 = '8d3f33be9eb810f23c102f08475af2854e50484b8e4e06275e937be61ce3d2fb'
$PipVersion = '26.2.1'
$PipWheelName = "pip-$PipVersion-py3-none-any.whl"
$PipWheelUrl = 'https://files.pythonhosted.org/packages/f3/6e/1736e5b4ae2b778ef2f81c47d797de9f891d4d8acb047a24ca37a60294dd/pip-26.2.1-py3-none-any.whl'
$PipWheelSha256 = '71138adf1f4ca900cdb7d289c21b7494329f2332b6d85f0e1c42108c0384ed3e'
$requirementsLock = Join-Path $runtimeSource 'requirements-windows.lock'
$wheelSourcesLock = Join-Path $runtimeSource 'requirements-windows-wheelhouse.lock'

function Assert-Sha256($Path, $Expected, $Label) {
    if ($Expected -notmatch '^[0-9a-f]{64}$') { throw "$Label SHA-256 is invalid: $Expected" }
    $actual = (Get-FileHash -Path $Path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $Expected.ToLowerInvariant()) { throw "$Label SHA-256 mismatch: $actual" }
    return $actual
}

$versionFile = Join-Path $repositoryRoot 'VERSION'
$version = (Get-Content -Raw $versionFile).Trim()
if ($version -notmatch '^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$') {
    throw "Root VERSION is not plain semver: $version"
}
Step "Building TapeMeet $version ($Configuration)"

# Fail before the expensive work rather than after it. Tests, a self-contained publish, and
# the FFmpeg/Python downloads take 10-20 minutes on a cold machine, and discovering a missing
# Inno Setup only at the compile step at the end wastes all of it.
if (-not $SkipInstaller) {
    $isccPreflight = & (Join-Path $PSScriptRoot 'find_iscc.ps1')
    Step "Found Inno Setup: $isccPreflight"
}

if (-not $SkipTests) {
    Step 'Running tests'
    dotnet test (Join-Path $windowsRoot 'src\AIMeetings.Win.sln') -c $Configuration --nologo
    if ($LASTEXITCODE -ne 0) { throw 'dotnet test failed.' }

    Push-Location $runtimeSource
    try {
        py -3.12 -m unittest discover -s tests
        if ($LASTEXITCODE -ne 0) { throw 'transcription runtime tests failed.' }
    } finally { Pop-Location }
}

Step 'Publishing the tray app'
$appOut = Join-Path $build 'app'
if (Test-Path $appOut) { Remove-Item -Recurse -Force $appOut }
dotnet publish (Join-Path $windowsRoot 'src\App\AIMeetings.App.csproj') `
    -c $Configuration -r win-x64 --self-contained true `
    -p:PublishSingleFile=false -p:DebugType=none `
    -o $appOut --nologo
if ($LASTEXITCODE -ne 0) { throw 'dotnet publish failed.' }

Step 'Staging the shared transcription runtime'
$runtimeOut = Join-Path $build 'runtime'
if (Test-Path $runtimeOut) { Remove-Item -Recurse -Force $runtimeOut }
New-Item -ItemType Directory -Path $runtimeOut | Out-Null
# Stage only the canonical tracked runtime. Test scratch and __pycache__ are build residue,
# and shipping stale bytecode ahead of its source is a debugging trap.
# Source zip without .git: fall back to copying the folder, skipping build residue.
$runtimeSource = (Resolve-Path (Join-Path $repositoryRoot 'packages\transcription-runtime')).Path
$tracked = @()
if ((Test-Path (Join-Path $repositoryRoot '.git')) -and (Get-Command git -ErrorAction SilentlyContinue)) {
    $tracked = @(git -C $repositoryRoot ls-files --cached --others --exclude-standard -- 'packages/transcription-runtime')
}
if ($tracked.Count -gt 0) {
    $tracked | ForEach-Object {
        $relative = $_ -replace '^packages/transcription-runtime[/\\]', ''
        $target = Join-Path $runtimeOut $relative
        New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
        Copy-Item (Join-Path $repositoryRoot $_) $target
    }
} else {
    Get-ChildItem -Path $runtimeSource -Recurse -File | Where-Object {
        $_.FullName -notmatch '[\\/](__pycache__|\.pytest_cache|\.venv|\.mypy_cache)[\\/]' -and $_.Extension -ne '.pyc'
    } | ForEach-Object {
        $relative = $_.FullName.Substring($runtimeSource.Length).TrimStart([char]'\', [char]'/')
        $target = Join-Path $runtimeOut $relative
        New-Item -ItemType Directory -Path (Split-Path -Parent $target) -Force | Out-Null
        Copy-Item $_.FullName $target
    }
}

# New installs are App-supervised. Ship only the precise legacy uninstaller,
# never helpers that can register a Task Scheduler or Run-key worker.
Remove-Item (Join-Path $runtimeOut 'scripts\install_windows_autostart.py') -Force
Remove-Item (Join-Path $runtimeOut 'scripts\install_windows_task.py') -Force
Remove-Item (Join-Path $runtimeOut 'scripts\uninstall_windows_task.py') -Force

$ffmpegCache = Join-Path $vendor 'ffmpeg-lgpl'
$ffmpegCacheDigest = Join-Path $ffmpegCache 'archive.sha256'
if ($RefreshFFmpeg -and (Test-Path $ffmpegCache)) { Remove-Item -Recurse -Force $ffmpegCache }
if ($FFmpegSha256 -and (Test-Path $ffmpegCache)) {
    $cachedDigest = if (Test-Path $ffmpegCacheDigest) { (Get-Content -Raw $ffmpegCacheDigest).Trim() } else { '' }
    if ($cachedDigest -ne $FFmpegSha256.ToLowerInvariant()) { Remove-Item -Recurse -Force $ffmpegCache }
}
if (-not (Test-Path (Join-Path $ffmpegCache 'bin\ffmpeg.exe'))) {
    Step 'Staging bundled LGPL FFmpeg'
    New-Item -ItemType Directory -Path $downloads -Force | Out-Null
    $ffmpegZip = Join-Path $downloads 'ffmpeg-win64-lgpl-shared.zip'
    Invoke-WebRequest -Uri $FFmpegUrl -OutFile $ffmpegZip
    $actual = Assert-Sha256 $ffmpegZip $FFmpegSha256 'FFmpeg archive'
    $ffmpegExtract = Join-Path $vendor 'ffmpeg-extract'
    if (Test-Path $ffmpegExtract) { Remove-Item -Recurse -Force $ffmpegExtract }
    Expand-Archive -Path $ffmpegZip -DestinationPath $ffmpegExtract -Force
    $ffmpegExe = Get-ChildItem $ffmpegExtract -Filter 'ffmpeg.exe' -Recurse | Select-Object -First 1
    if (-not $ffmpegExe) { throw 'Downloaded FFmpeg archive has no ffmpeg.exe.' }
    $ffmpegBin = Split-Path -Parent $ffmpegExe.FullName
    $ffmpegCacheBin = Join-Path $ffmpegCache 'bin'
    $ffmpegCacheLicenses = Join-Path $ffmpegCache 'licenses'
    New-Item -ItemType Directory -Path $ffmpegCacheBin -Force | Out-Null
    New-Item -ItemType Directory -Path $ffmpegCacheLicenses -Force | Out-Null
    Copy-Item (Join-Path $ffmpegBin '*') $ffmpegCacheBin -Recurse -Force
    Get-ChildItem $ffmpegExtract -File -Recurse |
        Where-Object { $_.Name -match '^(LICENSE|COPYING|README)' } |
        ForEach-Object { Copy-Item $_.FullName (Join-Path $ffmpegCacheLicenses $_.Name) -Force }
    Set-Content -Path $ffmpegCacheDigest -Value $actual -Encoding ascii
    Remove-Item -Recurse -Force $ffmpegExtract
}
$runtimeBin = Join-Path $runtimeOut 'bin'
$runtimeFFmpegLicenses = Join-Path $runtimeOut 'licenses\ffmpeg-windows'
New-Item -ItemType Directory -Path $runtimeBin -Force | Out-Null
New-Item -ItemType Directory -Path $runtimeFFmpegLicenses -Force | Out-Null
Copy-Item (Join-Path $ffmpegCache 'bin\*') $runtimeBin -Recurse -Force
Copy-Item (Join-Path $ffmpegCache 'licenses\*') $runtimeFFmpegLicenses -Force
$bundledFFmpeg = Join-Path $runtimeBin 'ffmpeg.exe'
$bundledFFprobe = Join-Path $runtimeBin 'ffprobe.exe'
if (-not (Test-Path $bundledFFprobe)) { throw 'Bundled FFmpeg payload has no ffprobe.exe.' }
$previousErrorAction = $ErrorActionPreference
try {
    $ErrorActionPreference = 'Continue'
    $buildConfiguration = (& $bundledFFmpeg -buildconf 2>&1 | Out-String)
} finally {
    $ErrorActionPreference = $previousErrorAction
}
if ($LASTEXITCODE -ne 0) { throw 'Bundled ffmpeg.exe does not run.' }
if ($buildConfiguration -match '--enable-(gpl|nonfree)') { throw 'Bundled FFmpeg is not LGPL-only.' }

$pythonOut = Join-Path $build 'python'
$pythonStamp = Join-Path $pythonOut '.supply-chain.sha256'
$lockSha256 = (Get-FileHash -Path $requirementsLock -Algorithm SHA256).Hash.ToLowerInvariant()
$wheelSourcesSha256 = (Get-FileHash -Path $wheelSourcesLock -Algorithm SHA256).Hash.ToLowerInvariant()
$wantedPythonStamp = "$PythonSha256|$PipWheelSha256|$lockSha256|$wheelSourcesSha256"
if ($RefreshPython -and (Test-Path $pythonOut)) { Remove-Item -Recurse -Force $pythonOut }
if (Test-Path $pythonOut) {
    $cachedPythonStamp = if (Test-Path $pythonStamp) { (Get-Content -Raw $pythonStamp).Trim() } else { '' }
    if ($cachedPythonStamp -ne $wantedPythonStamp) { Remove-Item -Recurse -Force $pythonOut }
}

$wheelhouse = Join-Path $vendor 'python-wheels'
$wheelStamp = Join-Path $wheelhouse 'requirements.sha256'
$wantedWheelStamp = "$PipWheelSha256|$lockSha256|$wheelSourcesSha256"
if (Test-Path $wheelhouse) {
    $cachedWheelStamp = if (Test-Path $wheelStamp) { (Get-Content -Raw $wheelStamp).Trim() } else { '' }
    if ($cachedWheelStamp -ne $wantedWheelStamp) { Remove-Item -Recurse -Force $wheelhouse }
}
if (-not (Test-Path $wheelhouse)) {
    Step 'Downloading direct hash-locked Windows Python wheels'
    New-Item -ItemType Directory -Path $wheelhouse -Force | Out-Null
    $pipWheel = Join-Path $wheelhouse $PipWheelName
    try {
        Invoke-WebRequest -Uri $PipWheelUrl -OutFile $pipWheel
    } catch {
        # Corporate networks / mirrors that block files.pythonhosted.org still serve the exact
        # same hash-verified wheel through the user's configured pip index.
        py -3.12 -m pip download --no-deps --only-binary=:all: --dest $wheelhouse "pip==$PipVersion"
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $pipWheel)) { throw }
    }
    Assert-Sha256 $pipWheel $PipWheelSha256 'pip bootstrap wheel' | Out-Null
    # Try explicit URLs first; fall back to the hash-locked requirements file on networks
    # where files.pythonhosted.org is blocked and pip is routed through a mirror/proxy.
    $prevEA = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        py -3.12 -m pip download --no-deps --require-hashes --only-binary=:all: `
          --dest $wheelhouse --requirement $wheelSourcesLock
    } finally {
        $ErrorActionPreference = $prevEA
    }
    if ($LASTEXITCODE -ne 0) {
        Step 'Direct PyPI host unreachable; falling back to configured pip index (still hash-verified)'
        py -3.12 -m pip download --no-deps --require-hashes --only-binary=:all: `
          --platform win_amd64 --python-version 312 --implementation cp `
          --dest $wheelhouse --requirement $requirementsLock
        if ($LASTEXITCODE -ne 0) { throw 'downloading hash-locked Windows wheels failed.' }
    }
    Set-Content -Path $wheelStamp -Value $wantedWheelStamp -Encoding ascii
}
$pipWheel = Join-Path $wheelhouse $PipWheelName
Assert-Sha256 $pipWheel $PipWheelSha256 'cached pip bootstrap wheel' | Out-Null

if (-not (Test-Path (Join-Path $pythonOut 'python.exe'))) {
    Step "Staging hash-verified embedded Python $PythonVersion"
    New-Item -ItemType Directory -Path $pythonOut -Force | Out-Null
    New-Item -ItemType Directory -Path $downloads -Force | Out-Null
    $zip = Join-Path $downloads "python-$PythonVersion-embed-amd64.zip"
    Invoke-WebRequest -Uri $PythonUrl -OutFile $zip
    Assert-Sha256 $zip $PythonSha256 'Embedded Python archive' | Out-Null
    Expand-Archive -Path $zip -DestinationPath $pythonOut -Force

    # Enable site-packages and the sibling read-only runtime in the embeddable distribution.
    $pth = Get-ChildItem $pythonOut -Filter 'python*._pth' | Select-Object -First 1
    if (-not $pth) { throw 'Embedded Python _pth file was not found.' }
    @(
        'python' + ($PythonVersion -replace '^(\d+)\.(\d+).*$', '$1$2') + '.zip'
        '.'
        'Lib\site-packages'
        '..\runtime'
        ''
        'import site'
    ) | Set-Content -Path $pth.FullName -Encoding ascii

    $pipBootstrap = Join-Path $vendor 'pip-bootstrap'
    if (Test-Path $pipBootstrap) { Remove-Item -Recurse -Force $pipBootstrap }
    $previousPipNoIndex = $env:PIP_NO_INDEX
    $previousPipVersionCheck = $env:PIP_DISABLE_PIP_VERSION_CHECK
    try {
        $env:PIP_NO_INDEX = '1'
        $env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
        New-Item -ItemType Directory -Path $pipBootstrap -Force | Out-Null
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory($pipWheel, $pipBootstrap)
        # Embeddable Python ignores PYTHONPATH while its _pth file is active.
        # Insert only the verified temporary wheel extraction, then execute pip locally.
        $bootstrapCode = "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('pip',run_name='__main__')"
        & (Join-Path $pythonOut 'python.exe') -c $bootstrapCode $pipBootstrap install `
          --no-warn-script-location --no-index --find-links $wheelhouse `
          --require-hashes --requirement $requirementsLock
        if ($LASTEXITCODE -ne 0) { throw 'offline installation of hash-locked Windows dependencies failed.' }
    }
    finally {
        if ($null -eq $previousPipNoIndex) { Remove-Item Env:PIP_NO_INDEX -ErrorAction SilentlyContinue }
        else { $env:PIP_NO_INDEX = $previousPipNoIndex }
        if ($null -eq $previousPipVersionCheck) { Remove-Item Env:PIP_DISABLE_PIP_VERSION_CHECK -ErrorAction SilentlyContinue }
        else { $env:PIP_DISABLE_PIP_VERSION_CHECK = $previousPipVersionCheck }
        if (Test-Path $pipBootstrap) { Remove-Item -Recurse -Force $pipBootstrap }
    }
    Set-Content -Path $pythonStamp -Value $wantedPythonStamp -Encoding ascii
}

# Catches the failure mode this staging exists to prevent: a runtime that starts but cannot
# reach Credential Manager, which surfaces much later as "the key you stored is missing".
Step 'Verifying the staged runtime'
& (Join-Path $pythonOut 'python.exe') -c "import keyring, transcription_queue"
if ($LASTEXITCODE -ne 0) { throw 'the staged Python runtime cannot import keyring or transcription_queue.' }

if ($SkipInstaller) {
    Step 'Installer compilation skipped; staged payload is ready for Authenticode signing'
    exit 0
}
Step 'Compiling the installer'
New-Item -ItemType Directory -Path $dist -Force | Out-Null
& (Join-Path $PSScriptRoot 'compile_installer.ps1')
if ($LASTEXITCODE -ne 0) { throw 'installer compilation failed.' }
Step 'Sorting the release into installer / portable categories'
& (Join-Path $PSScriptRoot 'package_release.ps1')
if (-not $?) { throw 'release packaging failed.' }
Step ("Done: {0}" -f (Join-Path $dist "TapeMeet-$version"))
