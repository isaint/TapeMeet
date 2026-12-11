# Dependency licence audit

> **Upstream attribution**: Early portions of the macOS recorder (`apps/recorder/`) were derived from [`pasrom/meeting-transcriber`](https://github.com/pasrom/meeting-transcriber) (MIT License; copyright notice retained in full in root [`LICENSE`](../LICENSE)). Subsequent modifications and the cross-platform transcription runtime (`packages/transcription-runtime/`), Windows client (`apps/windows/`), and Android client (`apps/android/`) are Copyright (c) 2025-2026 TapeMeet contributors under the MIT License.

This audit covers third-party code and model weights that are bundled into a
TapeMeet build artifact, downloaded by a build script for later bundling, or
downloaded at runtime by the local model path. Code licences and model-weight
licences are tracked separately: a library's source licence does **not** license
model weights hosted elsewhere.

The `license-audit` comments are intentional. `tests/test_dependency_license_audit.py`
uses them as stable keys so a new dependency cannot be added to the build/runtime
surface without adding an audit row here.

Verdicts:

- **Verified**: upstream source identifies the licence and it is a known
  redistributable/runtime-download licence, subject to preserving notices and any
  attribution terms.
- **Verified, legal review still required**: the exact licence is identified, but
  it is not a standard permissive/weak-copyleft software licence.
- **Open question**: the upstream licence could not be determined from the
  checked sources.

## Swift packages

| Audit key | Dependency | How it reaches users | Code licence source | Model-weight licence source | Verdict |
| --- | --- | --- | --- | --- | --- |
| <!-- license-audit: spm-fluidaudio --> `spm-fluidaudio` | FluidAudio (`Package.resolved` 0.15.5 / `19600a4`) | Runtime Swift package linked into the macOS app; it also downloads FluidInference CoreML models at runtime. | Apache-2.0, verified from the pinned repo `LICENSE` via `gh api repos/FluidInference/FluidAudio/contents/LICENSE?ref=19600a485baa4998812e4654b70d2bab8f2c9949` and <https://github.com/FluidInference/FluidAudio/blob/main/LICENSE>. | Not covered by the code licence; see the separate Hugging Face model rows below. | **Verified for code only.** Model weights are separate dependencies. |
| <!-- license-audit: spm-whisperkit --> `spm-whisperkit` | WhisperKit (`Package.resolved` 1.0.0 / `25c6299`) | Runtime Swift package linked into the macOS app; downloads Whisper CoreML weights at runtime. | MIT, verified from the pinned repo `LICENSE` via `gh api repos/argmaxinc/WhisperKit/contents/LICENSE?ref=25c62997041c134b03ca82731ce2f6fd2cae1eb9` and <https://github.com/argmaxinc/WhisperKit/blob/main/LICENSE>. | Not covered by the code licence; see `hf-argmaxinc-whisperkit-coreml`. | **Verified for code only.** |
| <!-- license-audit: spm-swift-argument-parser --> `spm-swift-argument-parser` | swift-argument-parser | Swift CLI/tool dependency in the resolved package graph. | Apache-2.0 from GitHub licence API, <https://github.com/apple/swift-argument-parser/blob/main/LICENSE.txt>. | N/A | **Verified.** |
| <!-- license-audit: spm-viewinspector --> `spm-viewinspector` | ViewInspector | Test-only Swift package. | MIT from GitHub licence API, <https://github.com/nalexn/ViewInspector/blob/0.10.4/LICENSE>. | N/A | **Verified; not shipped in the app executable.** |
| <!-- license-audit: spm-swift-snapshot-testing --> `spm-swift-snapshot-testing` | swift-snapshot-testing | Test-only Swift package. | MIT from GitHub licence API, <https://github.com/pointfreeco/swift-snapshot-testing/blob/main/LICENSE>. | N/A | **Verified; not shipped in the app executable.** |
| <!-- license-audit: spm-swift-custom-dump --> `spm-swift-custom-dump` | swift-custom-dump | Transitive test/build package in the resolved graph. | MIT from GitHub licence API, <https://github.com/pointfreeco/swift-custom-dump/blob/main/LICENSE>. | N/A | **Verified; not a direct runtime dependency.** |
| <!-- license-audit: spm-xctest-dynamic-overlay --> `spm-xctest-dynamic-overlay` | xctest-dynamic-overlay | Transitive test package in the resolved graph. | MIT from GitHub licence API, <https://github.com/pointfreeco/xctest-dynamic-overlay/blob/main/LICENSE>. | N/A | **Verified; test-only.** |
| <!-- license-audit: spm-swift-syntax --> `spm-swift-syntax` | swift-syntax | Transitive build/test package in the resolved graph. | Apache-2.0 from GitHub licence API, <https://github.com/swiftlang/swift-syntax/blob/main/LICENSE.txt>. | N/A | **Verified; not a direct runtime dependency.** |

## Runtime/downloaded model weights

| Audit key | Dependency | How it reaches users | Code licence source | Model-weight licence source | Verdict |
| --- | --- | --- | --- | --- | --- |
| <!-- license-audit: hf-argmaxinc-whisperkit-coreml --> `hf-argmaxinc-whisperkit-coreml` | WhisperKit CoreML model repository (`argmaxinc/whisperkit-coreml`) | Downloaded at runtime by `WhisperKit.download`; default app variant is `openai_whisper-large-v3-v20240930_turbo`. | Loader code is `spm-whisperkit`. | Hugging Face model metadata reports `license: mit`, checked with `https://huggingface.co/api/models/argmaxinc/whisperkit-coreml` and <https://huggingface.co/argmaxinc/whisperkit-coreml>. | **Verified.** Preserve MIT notices for redistributed caches, if any. |
| <!-- license-audit: hf-fluidinference-speaker-diarization-coreml --> `hf-fluidinference-speaker-diarization-coreml` | FluidInference speaker diarization CoreML models, including pyannote segmentation and `wespeaker_v2` embedding weights | Downloaded at runtime by `DiarizerModels.load()` for batch Sortformer post-hoc embeddings and live speaker matching. | Loader code is `spm-fluidaudio`. | The FluidInference model card states `license: cc-by-4.0` and explicitly says the SDK is Apache-2.0 but the parent model is CC-BY-4.0: <https://huggingface.co/FluidInference/speaker-diarization-coreml/raw/main/README.md>. The Hugging Face API for `pyannote/wespeaker-voxceleb-resnet34-LM` and `pyannote/speaker-diarization-community-1` also reports `license: cc-by-4.0`. | **Verified for weights.** This closes the FluidAudio code vs. `wespeaker_v2` weights split: code is Apache-2.0; weights are CC-BY-4.0 and require attribution. |
| <!-- license-audit: hf-fluidinference-diar-streaming-sortformer-coreml --> `hf-fluidinference-diar-streaming-sortformer-coreml` | FluidInference Sortformer diarization CoreML model | Downloaded at runtime by `SortformerModels.loadFromHuggingFace(config: .default)`. | Loader code is `spm-fluidaudio`. | Hugging Face API/model card reports `license: cc-by-4.0`, base model `nvidia/diar_streaming_sortformer_4spk-v2.1`: <https://huggingface.co/FluidInference/diar-streaming-sortformer-coreml>. | **Verified.** Requires CC-BY attribution. |
| <!-- license-audit: hf-fluidinference-parakeet-tdt-0-6b-v3-coreml --> `hf-fluidinference-parakeet-tdt-0.6b-v3-coreml` | FluidInference/NVIDIA Parakeet TDT v3 CoreML ASR weights | Downloaded at runtime by `AsrModels.downloadAndLoad`. | Loader code is `spm-fluidaudio`. | Hugging Face API/model card reports `license: cc-by-4.0`, base model `nvidia/parakeet-tdt-0.6b-v3`: <https://huggingface.co/FluidInference/parakeet-tdt-0.6b-v3-coreml>. | **Verified.** Requires CC-BY attribution. |
| <!-- license-audit: hf-fluidinference-parakeet-ctc-110m-coreml --> `hf-fluidinference-parakeet-ctc-110m-coreml` | FluidInference Parakeet CTC 110M CoreML weights | Downloaded at runtime when custom vocabulary boosting is configured. | Loader code is `spm-fluidaudio`. | Hugging Face API/model card reports `license: cc-by-4.0`: <https://huggingface.co/FluidInference/parakeet-ctc-110m-coreml>. | **Verified.** Requires CC-BY attribution. |
| <!-- license-audit: hf-fluidinference-silero-vad-coreml --> `hf-fluidinference-silero-vad-coreml` | FluidInference Silero VAD CoreML weights | Downloaded at runtime by `VadManager` for optional VAD preprocessing/live segmentation. | Loader code is `spm-fluidaudio`. | Hugging Face API/model card reports `license: mit`, base model `onnx-community/silero-vad`: <https://huggingface.co/FluidInference/silero-vad-coreml>. | **Verified.** |
| <!-- license-audit: hf-fluidinference-parakeet-realtime-eou-120m-coreml --> `hf-fluidinference-parakeet-realtime-eou-120m-coreml` | FluidInference Parakeet realtime EOU CoreML weights | Downloaded at runtime by `StreamingEouAsrManager` for English live captions. | Loader code is `spm-fluidaudio`. | Hugging Face API reports `license: other`, `license_name: nvidia-open-model-license`, `license_link: https://www.nvidia.com/en-us/agreements/enterprise-software/nvidia-open-model-license/`: <https://huggingface.co/FluidInference/parakeet-realtime-eou-120m-coreml>. | **Verified, legal review still required.** Exact model licence identified, but it is not an SPDX permissive software licence. |
| <!-- license-audit: hf-fluidinference-nemotron-speech-streaming-en-0-6b-coreml --> `hf-fluidinference-nemotron-speech-streaming-en-0.6b-coreml` | FluidInference Nemotron English streaming ASR CoreML weights | Downloaded at runtime for English/non-default live caption paths supported by FluidAudio. | Loader code is `spm-fluidaudio`. | Hugging Face API reports `license: other`, `license_name: nvidia-open-model-license`, with the NVIDIA licence link above: <https://huggingface.co/FluidInference/nemotron-speech-streaming-en-0.6b-coreml>. | **Verified, legal review still required.** |
| <!-- license-audit: hf-fluidinference-nemotron-3-5-asr-streaming-multilingual-0-6b-coreml --> `hf-fluidinference-nemotron-3.5-asr-streaming-multilingual-0.6b-coreml` | FluidInference Nemotron 3.5 multilingual streaming ASR CoreML weights | Downloaded at runtime by `StreamingNemotronMultilingualAsrManager.downloadVariant` for explicit non-English live captions. | Loader code is `spm-fluidaudio`. | Hugging Face API reports `license: other`, `license_name: openmdw-1.1`, `license_link: https://openmdw.ai/license/1-1/`: <https://huggingface.co/FluidInference/Nemotron-3.5-ASR-Streaming-Multilingual-0.6b-CoreML>. | **Verified, legal review still required.** Exact licence identified; compatibility/notice obligations need product legal review. |

## Bundled command-line/runtime artifacts

| Audit key | Dependency | How it reaches users | Code licence source | Model-weight licence source | Verdict |
| --- | --- | --- | --- | --- | --- |
| <!-- license-audit: recorder-webrtc-audio-processing --> `recorder-webrtc-audio-processing` | PulseAudio webrtc-audio-processing v2.1 (WebRTC AEC3) + abseil-cpp (meson fallback), prebuilt as `apps/recorder/Vendor/aec3/AimeAECC.xcframework` by `Vendor/aec3/build.sh` | Static library linked into TapeMeet (`apps/recorder`) for the opt-in speaker-echo cancellation (2.44, default off). | WebRTC BSD-3-Clause style licence (+ PATENTS grant) copied to `apps/recorder/Vendor/aec3/LICENSE-webrtc` from the v2.1 source `COPYING`; source <https://gitlab.freedesktop.org/pulseaudio/webrtc-audio-processing/-/tree/v2.1>. abseil-cpp 20240722.0 is Apache-2.0, copied to `apps/recorder/Vendor/aec3/LICENSE-abseil`. | N/A | **Verified.** Preserve the WebRTC notice and abseil Apache-2.0 notice in the app's acknowledgements. |
| <!-- license-audit: runtime-cpython-python-build-standalone --> `runtime-cpython-python-build-standalone` | CPython 3.11.16 archive from `astral-sh/python-build-standalone` | Downloaded by `apps/macos/scripts/fetch_bundled_runtime.sh`, pruned, and bundled inside the macOS app runtime. | CPython licence is the Python Software Foundation licence in the shipped `LICENSE.txt`; GitHub licence API reports CPython as `NOASSERTION` because it is a composite licence: <https://github.com/python/cpython/blob/main/LICENSE>. The packaging/build project is MPL-2.0: <https://github.com/astral-sh/python-build-standalone/blob/main/LICENSE>. | N/A | **Verified.** Preserve the bundled Python licence text. |
| <!-- license-audit: runtime-ffmpeg-source --> `runtime-ffmpeg-source` | FFmpeg 7.1.5 source-built macOS binaries | Downloaded from <https://ffmpeg.org/releases/ffmpeg-7.1.5.tar.xz>, built locally by `fetch_bundled_runtime.sh`, and bundled as `ffmpeg`/`ffprobe`. | FFmpeg's `LICENSE.md` is composite, but this build verifies `configure` reports `License: LGPL version 2.1 or later`; details in `apps/macos/third_party/ffmpeg/README.md`. | N/A | **Verified.** Build guard rejects GPL/nonfree configurations; ship LGPL text and source/digest references. |
| <!-- license-audit: windows-ffmpeg-btbn --> `windows-ffmpeg-btbn` | BtbN FFmpeg Windows `win64-lgpl-shared` archive | Downloaded by `apps/windows/scripts/build_installer.ps1` and bundled in the Windows installer runtime. | BtbN build scripts are MIT (<https://github.com/BtbN/FFmpeg-Builds/blob/master/LICENSE>), but the artifact is FFmpeg. The script pins an immutable `win64-lgpl-shared` asset and rejects `--enable-gpl`/`--enable-nonfree` from `ffmpeg.exe -buildconf`. | N/A | **Verified for the pinned artifact shape.** Preserve FFmpeg notices copied from the archive. |
| <!-- license-audit: windows-cpython-embed --> `windows-cpython-embed` | CPython 3.12.8 Windows embeddable zip | Downloaded by `apps/windows/scripts/build_installer.ps1` and bundled in the Windows installer runtime. | Python Software Foundation licence, source page <https://www.python.org/downloads/release/python-3128/> and CPython licence <https://github.com/python/cpython/blob/main/LICENSE>. | N/A | **Verified.** |

## Python packages

| Audit key | Dependency | How it reaches users | Code licence source | Model-weight licence source | Verdict |
| --- | --- | --- | --- | --- | --- |
| <!-- license-audit: pypi-keyring --> `pypi-keyring` | keyring 25.6.0 | Windows runtime wheel, hash-locked in `requirements-windows.lock`. | PyPI exact-version metadata classifier `License :: OSI Approved :: MIT License`, checked at <https://pypi.org/pypi/keyring/25.6.0/json>; source <https://github.com/jaraco/keyring>. | N/A | **Verified.** |
| <!-- license-audit: pypi-jaraco-classes --> `pypi-jaraco-classes` | jaraco.classes 3.4.0 | Windows runtime transitive wheel for keyring. | PyPI exact-version classifier reports MIT: <https://pypi.org/pypi/jaraco.classes/3.4.0/json>. | N/A | **Verified.** |
| <!-- license-audit: pypi-jaraco-context --> `pypi-jaraco-context` | jaraco.context 6.1.2 | Windows runtime transitive wheel for keyring. | PyPI exact-version `license_expression: MIT`: <https://pypi.org/pypi/jaraco.context/6.1.2/json>. | N/A | **Verified.** |
| <!-- license-audit: pypi-jaraco-functools --> `pypi-jaraco-functools` | jaraco.functools 4.6.0 | Windows runtime transitive wheel for keyring. | PyPI exact-version `license_expression: MIT`: <https://pypi.org/pypi/jaraco.functools/4.6.0/json>. | N/A | **Verified.** |
| <!-- license-audit: pypi-more-itertools --> `pypi-more-itertools` | more-itertools 11.1.0 | Windows runtime transitive wheel for keyring. | PyPI exact-version `license_expression: MIT`: <https://pypi.org/pypi/more-itertools/11.1.0/json>. | N/A | **Verified.** |
| <!-- license-audit: pypi-pywin32-ctypes --> `pypi-pywin32-ctypes` | pywin32-ctypes 0.2.3 | Windows runtime transitive wheel for keyring. | PyPI exact-version `license: BSD-3-Clause`: <https://pypi.org/pypi/pywin32-ctypes/0.2.3/json>. | N/A | **Verified.** |
| <!-- license-audit: pypi-cryptography --> `pypi-cryptography` | cryptography 50.0.0 | Windows/Linux runtime dependency for AES-GCM when CommonCrypto is unavailable; Windows wheel is bundled in the offline wheelhouse. | PyPI exact-version `license_expression: Apache-2.0 OR BSD-3-Clause`: <https://pypi.org/pypi/cryptography/50.0.0/json>. | N/A | **Verified.** |
| <!-- license-audit: pypi-cffi --> `pypi-cffi` | cffi 2.1.1 | Windows runtime dependency imported by cryptography. | PyPI exact-version `license_expression: MIT-0`: <https://pypi.org/pypi/cffi/2.1.1/json>. | N/A | **Verified.** |
| <!-- license-audit: pypi-pycparser --> `pypi-pycparser` | pycparser 3.0 | Windows runtime dependency closure for cffi. | PyPI exact-version `license_expression: BSD-3-Clause`: <https://pypi.org/pypi/pycparser/3.0/json>. | N/A | **Verified.** |
| <!-- license-audit: pypi-pip --> `pypi-pip` | pip 26.2.1 wheel | Downloaded by the Windows installer build to bootstrap the embedded Python environment. | PyPI exact-version `license_expression: MIT`: <https://pypi.org/pypi/pip/26.2.1/json>. | N/A | **Verified.** |
| <!-- license-audit: pypi-setuptools --> `pypi-setuptools` | setuptools (build-system requirement `>=68`) | Build-time only for packaging the Python runtime during development/builds; the macOS bundled runtime deliberately prunes `site-packages/setuptools`. | PyPI current metadata reports `license_expression: MIT`: <https://pypi.org/pypi/setuptools/json>. | N/A | **Verified for build-time use.** |

## NuGet packages

| Audit key | Dependency | How it reaches users | Code licence source | Model-weight licence source | Verdict |
| --- | --- | --- | --- | --- | --- |
| <!-- license-audit: nuget-naudio --> `nuget-naudio` | NAudio 2.3.0 | Runtime NuGet dependency of the Windows audio/app projects. | MIT from source repo licence API, <https://github.com/naudio/NAudio/blob/main/LICENSE>; NuGet page <https://www.nuget.org/packages/NAudio/2.3.0>. | N/A | **Verified.** |
| <!-- license-audit: nuget-microsoft-win32-registry --> `nuget-microsoft-win32-registry` | Microsoft.Win32.Registry 5.0.0 | Runtime NuGet dependency of Windows registry/detection code. | MIT from dotnet/runtime licence API, <https://github.com/dotnet/runtime/blob/main/LICENSE.TXT>; NuGet page <https://www.nuget.org/packages/Microsoft.Win32.Registry/5.0.0>. | N/A | **Verified.** |
| <!-- license-audit: nuget-coverlet-collector --> `nuget-coverlet-collector` | coverlet.collector 6.0.2 | Test-only NuGet dependency. | MIT from source repo licence API, <https://github.com/coverlet-coverage/coverlet/blob/master/LICENSE>. | N/A | **Verified; test-only.** |
| <!-- license-audit: nuget-microsoft-net-test-sdk --> `nuget-microsoft-net-test-sdk` | Microsoft.NET.Test.Sdk 17.12.0 | Test-only NuGet dependency. | NuGet package page reports MIT: <https://www.nuget.org/packages/Microsoft.NET.Test.Sdk/17.12.0>; direct GitHub source lookup was blocked by Microsoft org SAML for the available `gh` token. | N/A | **Verified from NuGet metadata; source-repo check remains an open audit note due SAML access.** |
| <!-- license-audit: nuget-xunit --> `nuget-xunit` | xunit 2.9.2 | Test-only NuGet dependency. | Apache-2.0 from GitHub source licence text, <https://github.com/xunit/xunit/blob/main/LICENSE>, and package page <https://www.nuget.org/packages/xunit/2.9.2>. | N/A | **Verified; test-only.** |
| <!-- license-audit: nuget-xunit-runner-visualstudio --> `nuget-xunit-runner-visualstudio` | xunit.runner.visualstudio 2.8.2 | Test-only NuGet dependency. | Apache-2.0 from xUnit package page and source licence, <https://www.nuget.org/packages/xunit.runner.visualstudio/2.8.2> / <https://github.com/xunit/xunit/blob/main/LICENSE>. | N/A | **Verified; test-only.** |

## Open questions and follow-up

1. ~~CC-BY-4.0 model rows need product attribution surfaced wherever model
   notices are shown.~~ **Closed.** The macOS app shows them in
   设置 → 诊断与关于 → 开源与模型许可
   (`Sources/Settings/LicenseNoticesSection.swift`), and
   `tests/test_dependency_license_audit.py::AttributionNoticeTests` fails if a
   row here says attribution is required and the app does not credit it — or if
   the app credits a dependency this document no longer lists. Windows and
   Android do not download these weights and therefore owe no notice for them;
   if either gains a local model, it needs its own surface and its own join.
2. NVIDIA Open Model License and OpenMDW-1.1 rows are identified exactly, but
   they are not standard SPDX permissive code licences. They should be reviewed
   before claiming redistributable model-weight compatibility beyond runtime
   download by the user.
3. `gh api` could not inspect `microsoft/vstest` because the token lacked SAML
   authorization; the Microsoft.NET.Test.Sdk row therefore relies on NuGet's
   published package metadata rather than source-repository verification.
