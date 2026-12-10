## Summary

<!-- Describe what this PR changes and why. -->

## Affected Platforms / Packages

- [ ] macOS (`apps/recorder`)
- [ ] Windows (`apps/windows`)
- [ ] Android (`apps/android`)
- [ ] Shared Transcription Runtime (`packages/transcription-runtime`)
- [ ] Cross-Platform Contracts & Parity Fixtures (`packages/contracts`, `tests/fixtures`)
- [ ] Brand Assets / Docs / CI (`assets/logo`, `docs`, `.github`)

## Verification Checklist

- [ ] Public leak scan passed (`python3 apps/windows/scripts/scan_public_source.py .`)
- [ ] Shared contract & runtime tests passed (`packages/contracts`, `packages/transcription-runtime`)
- [ ] Platform unit tests passed (`swift test` / `dotnet test` / Gradle tests)
- [ ] Cross-platform Azure discovery parity kept in sync (`tests/fixtures/azure_discovery_parity.json`)
- [ ] UI changes visually checked in Light & Dark modes with TapeMeet v3 brand tokens (`#5B3DB8` / `#A78BFA`)
- [ ] Existing user upgrade paths preserved (no breaking changes to Keychain/Credential Manager keys or recording schemas)
