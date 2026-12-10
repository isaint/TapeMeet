# Security Policy

## Local-First Privacy Guarantees

TapeMeet is designed around a strict **local-first, zero-telemetry** security model:

1. **No Telemetry or Vendor Cloud**: TapeMeet has no proprietary cloud backend, analytics SDK, or crash telemetry. Audio files, screen captures, transcripts, and Markdown summaries stay on your local machine/device.
2. **OS-Native Credential Isolation**:
   - **macOS**: API keys live exclusively in macOS Keychain (`tapemeet.recorder.gateway`), never in plists or JSON configs.
   - **Windows**: API keys live exclusively in Windows Credential Manager.
   - **Android**: API keys live exclusively in Android Keystore via `EncryptedSharedPreferences`, with `android:allowBackup="false"` and `android:usesCleartextTraffic="false"`.
3. **Zero-Key Microsoft Entra ID (AAD) Mode**: On desktop (and planned MSAL on Android), TapeMeet acquires short-lived OAuth tokens via Azure CLI / Entra ID without persisting any static API key on disk.
4. **Biometric / Voiceprint Isolation**: Optional local voiceprint embeddings (see [`docs/SPEAKER_AND_VOICEPRINT.md`](docs/SPEAKER_AND_VOICEPRINT.md)) are strictly opt-in, stored only on the user's local device, never transmitted to model providers, and require explicit human confirmation before binding a speaker tag to a person.
5. **Automated Public-Source Leak Scanning**: Every push and pull request runs `apps/windows/scripts/scan_public_source.py . --check-head-email` across Swift, C#, Kotlin, Python, scripts, and manifests, and `apps/recorder/package.sh` scans compiled macOS binaries before generating a DMG.

---

## Supported Versions

| Version | Supported |
|---|---|
| `3.0.x` | Yes (current unified release) |
| `< 3.0.0` (legacy macOS `2.x` / Windows `1.x`) | Upgrade to `3.0.x` |

---

## Reporting a Vulnerability

If you discover a security vulnerability or privacy leak in TapeMeet:

- **Do not** open a public GitHub Issue with exploit details, leaked credentials, or personal data.
- Use GitHub **Private Vulnerability Reporting** (Security tab → *Report a vulnerability*) on this repository so maintainers can triage, patch, and coordinate disclosure safely.
- Include the affected platform (`macOS`, `Windows`, `Android`, or `transcription-runtime`), reproduction steps, and expected impact.

We aim to acknowledge reports within 72 hours and publish fixes promptly alongside updated `SHA256SUMS.txt` checksums.
