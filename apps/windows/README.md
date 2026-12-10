# TapeMeet for Windows

The native Windows application in the TapeMeet monorepo. Platform-specific
applications live under `apps/` (`apps/recorder/` for macOS, `apps/windows/` for
Windows, `apps/android/` for the planned Android client).
TapeMeet is a local-first meeting recorder, live captioner, and AI transcription pipeline.

It captures both sides of a meeting — the audio your conferencing app plays and
the audio your microphone hears — transcribes it with speaker diarization, and
files the result into your notes vault. Recording and file handling stay on your
machine; only the transcription request leaves it, to a speech endpoint you
configure and control.

## Why Windows has a native implementation

The macOS capture app in `apps/recorder/` is built on AppKit, SwiftUI, CoreAudio
process taps, ScreenCaptureKit and IOKit. None of those exist on Windows, so the
capture half was implemented natively. The shared Python transcription engine was already portable enough to run as an
App-owned child process while preserving shared behaviour.
Its canonical source lives in `packages/transcription-runtime/`; Windows packages
that shared runtime and must not maintain a fork under `apps/windows/`.

The platform implementations use the same contracts, so a recording made on
Windows is indistinguishable to the transcription engine from one made on a Mac:

| Contract | Detail |
| --- | --- |
| Recording sidecar | `<stem>_meta.json`, schema version 2, alphabetically sorted keys, ISO-8601 UTC timestamps |
| Audio tracks | `<stem>_mix.flac`, `<stem>_app.flac`, `<stem>_mic.flac` — 16 kHz mono FLAC |
| Control API | `http://127.0.0.1:9877`, bearer token from `control-api.token` |

## How it fits together

```mermaid
flowchart LR
    A["AIMeetings.App<br/>tray app (.NET 9)"] -->|"FLAC + _meta.json"| B["recordings directory"]
    B --> C["built-in transcription engine<br/>App-supervised Python child"]
    C -->|"audio"| D["speech provider<br/>Azure / AOAI / LiteLLM"]
    D -->|"diarized transcript"| C
    C --> E["notes vault<br/>(Markdown)"]
    C <-->|"control API :9877"| A
```

The tray app starts, monitors, and stops the engine. If it is temporarily unavailable,
recordings remain safely in the recordings directory and drain after restart.

## Platform mapping

| macOS | Windows |
| --- | --- |
| CoreAudio process tap | WASAPI loopback on the default render endpoint |
| `AVAudioEngine` microphone | WASAPI capture on the default capture endpoint |
| `CGWindowListCopyWindowInfo` | `EnumWindows` + `GetWindowText` (no permission prompt needed) |
| IOKit power assertions | Capability Access Manager microphone-usage state |
| Keychain | Windows Credential Manager |
| `AzureRealtimeCaptionSession` (Swift) | `RealtimeCaptionSession` (`ClientWebSocket`), same USP wire protocol |
| `LiveCaptionsWindowController` | `CaptionsOverlayForm`, a borderless topmost strip |
| `UserDefaults` | `%LOCALAPPDATA%\AIMeetings\config\settings.json` |
| App child-process supervisor | Named mutex + owned process tree |
| `NSStatusItem` menu bar | `NotifyIcon` system tray |
| Screen Recording permission | not required |

## Install

Run `TapeMeet-Setup-<version>-x64.exe`. It is a per-user install and needs no
administrator rights, so it works on managed devices.

The build sorts its output by category under `dist/TapeMeet-<version>/`:
`Windows-x64-Installer/` (the setup above, recommended), `Windows-x64-Portable/`
(`TapeMeet-<version>-x64-Portable.zip`, unzip and run `TapeMeet/app/TapeMeet.exe`), plus
`SHA256SUMS.txt` and a Chinese `README.txt`. The product was renamed from AIMeetings / AIMeet to
TapeMeet in 1.4.0; the installer keeps the same AppId and upgrades in place, and internal
identifiers (`%LOCALAPPDATA%\AIMeetings`, `aimeetings-*` credentials) keep their names.

The installer is self-contained:

- the tray app and .NET runtime;
- `packages/transcription-runtime` staged read-only as `{app}\runtime`;
- embedded Python 3.12 with `keyring`;
- an LGPL-only FFmpeg/ffprobe shared build under `{app}\runtime\bin`, with
  its notices under `{app}\runtime\licenses\ffmpeg-windows`.

Users do not install Python, ffmpeg, a queue service, or a scheduled task. The app
prepares mutable config/state, launches one hidden child, checks its loopback API,
and stops only the process tree it owns. The packaging default uses BtbN's
`win64-lgpl-shared` FFmpeg artifact and rejects GPL/nonfree build flags.

## Where things live

| Path | Contents |
| --- | --- |
| `%LOCALAPPDATA%\AIMeetings\config\settings.json` | tray app settings |
| `%LOCALAPPDATA%\AIMeetings\config\queue.json` | App-managed engine/provider configuration |
| `%LOCALAPPDATA%\AIMeetings\recordings\` | captured audio and sidecars (the intake directory) |
| `%LOCALAPPDATA%\AIMeetings\state\` | engine database, stop signal and control-API token |
| `%LOCALAPPDATA%\AIMeetings\logs\` | app log plus engine stdout/stderr |

Uninstalling removes program files and the exact legacy task/Run-key entries if
present. It deliberately leaves recordings, vault content, configuration and logs alone.

## Configure a provider

Choose the notes vault under **Settings → Storage**, then configure a provider under
**Settings → AI & Keys**. The app writes and hot-reloads the engine configuration.
New installations select `litellm_speech`; existing configurations keep their
explicit provider.

| `provider` | Service |
| --- | --- |
| `azure_speech` | Azure AI Speech fast transcription with diarization |
| `aoai_transcription` | Azure OpenAI `gpt-4o-transcribe-diarize` |
| `litellm_speech` | Any LiteLLM-fronted speech endpoint |

Paths in this file may use `%LOCALAPPDATA%`-style environment variables; the daemon
expands them.

Each provider takes an `auth_mode`:

- `api_key` — the secret is read from Windows Credential Manager, located by
  `key_service` and `key_account`. Nothing sensitive is stored in the config file.
- `aad` — `token_command` is run to mint a bearer token; the default uses
  `az account get-access-token`.

### AI & Keys

**Settings → AI & Keys** administers all of this without editing JSON. It lists every
provider with the credential it would actually use, and lets you set the endpoint, the
model, and the authentication mode, then test the result.

**Set key…** writes the secret into Windows Credential Manager through the transcription engine — it never
touches `settings.json`, is never echoed, and is never read back out over the control API.
A provider that has never held a key is given a Credential Manager entry
(`aimeetings-<provider>` / `default`) on the spot, so this works on a fresh install.

**Test connection** reports the credential and the endpoint separately, because they fail
for unrelated reasons: a key that Azure rejects and a hostname that does not resolve
produce the same "it doesn't work" otherwise.

If you would rather script it:

```powershell
& "$env:LOCALAPPDATA\Programs\AIMeetings\python\python.exe" -c "import keyring; keyring.set_password('meeting-transcription','litellm','sk-...')"
```

## Live captions

**Settings → Captions** turns on subtitles while a meeting is recording. They come from
Azure Speech's realtime endpoint over a WebSocket, using the same USP wire protocol as the
macOS client, with speaker diarization requested per socket.

- The app holds no Azure credential. It asks the queue for a short-lived Speech token
  (`POST /v1/providers/azure_speech/realtime-token`), which expires on its own in minutes.
- Captions ride the recording's own capture buffers, already normalized to 16 kHz mono.
  Nothing opens a second microphone or loopback client, so captions cannot drift away from
  what was recorded.
- The microphone and the meeting audio get one socket each, labelled `Me` and `Meeting`.
  Either can be switched off.
- Language follows the transcription engine's configured locale unless you override it, so
  captions and the finished transcript agree.
- Captions are **off by default**. A recording is uploaded once, at the end; captions
  stream audio continuously while the meeting runs, which is a different privacy posture
  and so is opted into rather than out of.

The overlay is a borderless always-on-top strip along the bottom of the primary screen.
Drag it anywhere; it never takes focus, so it cannot swallow keystrokes meant for the
conferencing app. If captions fail — no credential, a wrong region, a dropped socket — the
tray says so rather than leaving an empty bar, and the recording continues regardless.

## Meeting detection

Recording starts when a watched app shows a window whose title matches a meeting
pattern. Built-in support: Microsoft Teams, Zoom, Webex, 飞书/Lark, 钉钉/DingTalk,
微信/WeChat, 腾讯会议/Tencent Meeting, plus opt-in support for browser meetings and
Obsidian.

Two safeguards, both carried over from the macOS design:

- **Idle patterns win over meeting patterns.** Recording a chat window is a privacy
  incident; a missed recording is not. Anything that looks like a navigation surface
  is never recorded.
- **A meeting must be seen twice before recording starts, and missed three times
  before it stops.** Conferencing apps retitle their windows constantly while
  joining and while screen sharing, and a spurious stop truncates a recording
  irrecoverably.

Teams detection is stricter here than on macOS. The macOS idle list is English-only,
so on a localized client a chat window titled
`聊天 | Someone | Contoso | someone@contoso.com | Microsoft Teams` matches the
meeting pattern and matches no idle pattern. This port additionally treats any
Teams title containing an email address or more than one `|` separator as idle, and
carries localized navigation names for ten languages.

WeChat's call windows have titles too weak to trust, so — as on macOS, where power
assertions fill the same role — it is detected by whether it currently holds the
microphone open. That fallback is restricted to an allow-list so ordinary dictation
never triggers a recording.

## Verifying an installation

```powershell
# plumbing only: synthetic audio through the real mixing/FLAC/sidecar path
& "$env:LOCALAPPDATA\Programs\TapeMeet\app\TapeMeet.exe" --selftest

# the real thing: opens the actual WASAPI endpoints, plays a tone, and fails
# if the loopback captured silence
& "$env:LOCALAPPDATA\Programs\TapeMeet\app\TapeMeet.exe" --selftest-live
```

`--selftest-live` prints `APP_RMS_DBFS`. A value near -24 dBFS means loopback is
capturing real audio; silence (or a failure exit code) points at a muted default
playback device, an exclusive-mode device, or no active endpoint.

Because it is a windowed app, redirect output to see it:

```powershell
Start-Process "...\TapeMeet.exe" -ArgumentList "--selftest-live" `
  -NoNewWindow -Wait -RedirectStandardOutput out.txt
```

## Build from source

From the repository root, use .NET 9 SDK, Python 3.11+, and Inno Setup 6.
The installer build downloads and verifies that FFmpeg is LGPL-only.

On a machine that has none of them yet:

```powershell
winget install --id Microsoft.DotNet.SDK.9 -e
winget install --id Python.Python.3.12 -e
winget install --id JRSoftware.InnoSetup -e
```

Reopen the terminal afterwards so the new PATH applies, then confirm
`dotnet --version` reports 9.x and `python --version` reports 3.11 or newer.

```powershell
dotnet build .\apps\windows\src\AIMeetings.Win.sln -c Release
dotnet test  .\apps\windows\src\AIMeetings.Win.sln -c Release
Push-Location .\packages\transcription-runtime
python -m unittest discover -s tests
Pop-Location
```

To produce the installer:

```powershell
powershell -ExecutionPolicy Bypass -File .\apps\windows\scripts\build_installer.ps1
```

`-ExecutionPolicy Bypass` is needed on a default Windows install, which blocks
scripts that arrived over the network. The build needs no administrator rights.

A cold run takes roughly 10-20 minutes. It checks for Inno Setup first and fails
immediately when it is missing, rather than after the tests, the publish, and the
downloads have already run. The result is:

```
apps\windows\dist\TapeMeet-Setup-<version>-x64.exe
```

Expect it to be **over 40 MB**. A smaller file means the self-contained payload did
not make it in; a stub installer compiles perfectly happily and only reveals the
missing runtime on the machine that installs it.

It runs both suites, publishes the app self-contained, stages the canonical runtime,
Python, and FFmpeg under `apps\windows\build\`, then compiles Inno Setup.
Cached payloads are reused; pass `-RefreshPython` or `-RefreshFFmpeg` to rebuild them.
Embedded Python 3.12.8, the pinned pip 26.2.1 wheel, FFmpeg, and the complete Windows keyring
wheel set are SHA-256 pinned. A direct-URL wheelhouse manifest downloads with
`--no-deps`; `requirements-windows.lock` then installs offline with
`--no-index --require-hashes`. No floating package is executed or shipped.

Formal GitHub releases additionally require the Windows signing certificate and
allowlisted timestamp variables documented in `docs/UNIFIED_RELEASE.md`. The workflow
signs/verifies all application PE files before Inno compilation and signs/verifies
the final installer before upload. PR CI remains unsigned.

### Getting an installer without a Windows machine or signing certificate

`release.yml` deliberately refuses to build unless the formal Authenticode secrets are
present, and the PR CI job only runs `dotnet test`. When you just need a runnable
installer — an internal test build, or a local install — dispatch the dedicated
workflow instead, which needs no secrets and no repository variables:

```bash
gh workflow run windows-installer.yml --ref <branch>
gh run watch "$(gh run list --workflow=windows-installer.yml --limit 1 --json databaseId -q '.[0].databaseId')"
gh run download "$(gh run list --workflow=windows-installer.yml --limit 1 --json databaseId -q '.[0].databaseId')"
```

It runs `build_installer.ps1` end to end on `windows-latest`, installs Inno Setup,
refuses to finish if the compiled `Setup.exe` is missing or too small to contain the
self-contained payload, and uploads the installer plus its SHA-256 as an artifact.

The result is **unsigned**, so SmartScreen shows "Windows protected your PC" on first
run — choose **More info → Run anyway**. This is the Windows counterpart to the
Gatekeeper prompt on the locally signed macOS build. Use `release.yml` when you need a
SmartScreen-clean installer.

### Building and testing without a Windows machine

`Directory.Build.props` sets `EnableWindowsTargeting`, so everything up to the
installer works from macOS or Linux with the .NET 9 SDK alone:

```sh
dotnet build   apps/windows/src/AIMeetings.Win.sln -c Release
dotnet test    apps/windows/src/AIMeetings.Captions.Tests/AIMeetings.Captions.Tests.csproj -c Release
dotnet test    apps/windows/src/AIMeetings.Detection.Tests/AIMeetings.Detection.Tests.csproj -c Release
dotnet publish apps/windows/src/App/AIMeetings.App.csproj -c Release -r win-x64 --self-contained true
```

All eight projects compile, and the publish produces the real, self-contained
`TapeMeet.exe` payload the installer packages — a PE32+ binary carrying its
own CoreCLR and WindowsForms, which is what lets the installed app run on a
machine with no .NET installed.

Two things still need Windows and cannot be faked:

- **`AIMeetings.Audio.Tests` and `AIMeetings.App.Tests` cannot run off Windows.** They load
  WindowsForms at runtime, and there is no WindowsDesktop *runtime* off Windows —
  only the targeting packs used to compile against it. They build; they will not
  start. `Captions` and `Detection` do run on macOS/Linux (243 tests pass, 2
  `[WindowsOnlyFact]` tests skipped).
- **Inno Setup does not exist off Windows**, so `Setup.exe` itself must be
  compiled there.

Inside `AIMeetings.Detection.Tests`, a handful of tests call the live OS —
`EnumWindows` via `user32.dll`, the Capability Access Manager hive — and are
marked `[WindowsOnlyFact]` so they skip rather than fail elsewhere. A green run
off Windows therefore means what it says.

GitHub Actions CI (`.github/workflows/ci.yml`) runs the full Windows build and
all four test assemblies on `windows-latest` (excluding live WASAPI audio hardware
smoke tests); cross-compiling on macOS remains the fastest local pre-push check.

## Transcription engine lifecycle

There is no supported hand-run queue. `RuntimeSupervisor` resolves the installed
Python/runtime/FFmpeg layout, prepares per-user paths, and starts the engine with
`UseShellExecute=false`, an argument list, a hidden window, and an explicit PATH.
It uses the existing App singleton plus a named runtime mutex and loopback health
checks to prevent duplicate workers. The Python tree is assigned to a Win32
`KILL_ON_JOB_CLOSE` Job Object. Before initialization it also opens the App's
process HANDLE and verifies its creation FILETIME, closing the Start→Assign crash
window without trusting a reusable PID. Unexpected exits restart with capped
backoff; normal shutdown remains graceful before any owned-tree kill.

First launch idempotently ends/deletes the exact legacy task
`\AIMeetings\Transcription Queue` and removes only the old
`AIMeetingsTranscriptionQueue` Run value. Uninstall repeats that compatibility
cleanup but never removes recordings, vault files, config, state, or logs.

## Not included in this port

On-device diarization and speaker recognition (FluidAudio / WeSpeaker embeddings) and
voice enrollment are macOS-only: they depend on bundled CoreML models.
Diarization is still performed — by the speech provider, via `azure_speech` or
`gpt-4o-transcribe-diarize` — so transcripts are still speaker-attributed, and live
captions request per-socket diarization from Azure Speech.

The macOS client can also fall back to a *local* captions model when the cloud is
unavailable. This port has no local fallback: captions either come from Azure Speech or
are reported as unavailable.

## License

`apps/macos/` began as a fork of
[pasrom/meeting-transcriber](https://github.com/pasrom/meeting-transcriber) and
remains MIT licensed. The transcription queue and Windows implementation are
original work in this repository.
