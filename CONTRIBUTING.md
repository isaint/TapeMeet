# Contributing to TapeMeet

Thank you for contributing to TapeMeet! Because TapeMeet spans macOS, Windows, shared Python/contract packages, and an upcoming Android client, please follow these repository standards.

## 1. Branching & Commits

- Keep `main` always green and releasable.
- Use focused topic branches (`feat/<topic>`, `fix/<topic>`, `chore/<topic>`).
- Use clear, scoped commit messages:
  - `macOS: ...` for `apps/recorder/`
  - `Windows: ...` for `apps/windows/`
  - `Android: ...` for `apps/android/`
  - `Runtime: ...` for `packages/transcription-runtime/`
  - `Contracts: ...` for `packages/contracts/` or `tests/fixtures/`
  - `Repo: ...` for CI, docs, brand assets, and release tooling

## 2. Cross-Platform Parity Rules

1. **Azure Discovery & Model Bucketing**:
   - Any change to admission gates, model classification, or wire-format routing **must** update `tests/fixtures/azure_discovery_parity.json` and pass both:
     - `cd apps/recorder && swift test`
     - `cd packages/transcription-runtime && python3 -m unittest tests/test_azure_discovery.py`
2. **Recording & Summary Schemas**:
   - Any change to `<stem>_meta.json`, `<stem>_summary.md`, or control API payloads must be reflected in `packages/contracts/` and pass `packages/contracts/tests`.
3. **Brand & Visual Consistency**:
   - All UI surfaces must use the TapeMeet v3 cassette speech-bubble icon (`assets/logo/`) and Royal Violet accent tokens (`#5B3DB8` light / `#A78BFA` dark) defined in [ARCHITECTURE.md](ARCHITECTURE.md).
   - For macOS UI changes, render and inspect both Light & Dark demo screenshots (`-settingsshot <dir> -settingsshotDemo YES` and `-settingsshot <dir> -settingsshotDark YES -settingsshotDemo YES`, plus `-dockshot <dir>` and `iconshot <out.png>`) before opening a PR.

## 3. Local Verification Before Push

```bash
# 1. Privacy & public-source leak scan (mandatory)
python3 apps/windows/scripts/scan_public_source.py .

# 2. Shared contracts & Python runtime tests
cd packages/contracts && python3 -m unittest discover -s tests
cd packages/transcription-runtime && python3 -m unittest discover -s tests

# 3. macOS unit tests & build (on macOS)
cd apps/recorder && swift test

# 4. Windows build & tests (on Windows)
dotnet build apps/windows/src/AIMeetings.Win.sln -c Release
dotnet test apps/windows/src/AIMeetings.Win.sln -c Release
```

## 4. Security & Privacy Rules

- **Never** commit API keys, bearer tokens, Azure subscription IDs, tenant IDs, private endpoints, personal emails, or real meeting transcripts.
- Demo screenshots and test fixtures must use synthetic placeholders (`demo-foundry-eu`, `demo-speech-eu`, `00000000-...`).
- Do not break legacy upgrade paths for existing macOS or Windows users when renaming internal keys or directories.
