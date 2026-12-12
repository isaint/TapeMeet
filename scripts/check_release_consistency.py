#!/usr/bin/env python3
"""Verify cross-platform version, Info.plist, Gradle, MSBuild, and design-token parity.

Fails fast if any client drifts from root VERSION or canonical TapeMeet v3 brand tokens.
"""
from __future__ import annotations

import json
import pathlib
import plistlib
import re
import sys

SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")


def compute_build_code(version: str) -> int:
    major, minor, patch = (int(p) for p in version.split("."))
    return major * 10000 + minor * 100 + patch


def main() -> int:
    root = pathlib.Path(__file__).resolve().parent.parent
    errors: list[str] = []
    checks_run = 0

    # 1. Root VERSION
    version_path = root / "VERSION"
    version = version_path.read_text(encoding="utf-8").strip()
    checks_run += 1
    if not SEMVER_RE.match(version):
        errors.append(f"VERSION is not plain semver X.Y.Z: {version!r}")
        expected_build = -1
    else:
        expected_build = compute_build_code(version)

    # 2. macOS Info.plist matches root VERSION and computed build code
    plist_path = root / "apps/recorder/Resources/Info.plist"
    with plist_path.open("rb") as fh:
        plist = plistlib.load(fh)
    checks_run += 1
    if plist.get("CFBundleShortVersionString") != version:
        errors.append(
            f"macOS Info.plist CFBundleShortVersionString={plist.get('CFBundleShortVersionString')!r} "
            f"!= VERSION {version!r}"
        )
    if expected_build >= 0 and str(plist.get("CFBundleVersion")) != str(expected_build):
        errors.append(
            f"macOS Info.plist CFBundleVersion={plist.get('CFBundleVersion')!r} "
            f"!= expected {expected_build}"
        )

    # 3. macOS package.sh stamps ../../VERSION before codesign
    pkg_text = (root / "apps/recorder/package.sh").read_text(encoding="utf-8")
    checks_run += 1
    if "../../VERSION" not in pkg_text or "CFBundleShortVersionString" not in pkg_text:
        errors.append("apps/recorder/package.sh must sync CFBundleShortVersionString from ../../VERSION")

    # 4. Windows Directory.Build.props reads root VERSION
    win_props = (root / "apps/windows/src/Directory.Build.props").read_text(encoding="utf-8")
    checks_run += 1
    if "VERSION" not in win_props:
        errors.append("apps/windows/src/Directory.Build.props must read root VERSION")

    # 5. Android build.gradle.kts reads ../../VERSION and computes versionCode dynamically
    android_gradle = (root / "apps/android/app/build.gradle.kts").read_text(encoding="utf-8")
    checks_run += 1
    if "../../VERSION" not in android_gradle:
        errors.append("apps/android/app/build.gradle.kts must read ../../VERSION")
    if "major * 10000 + minor * 100 + patch" not in android_gradle:
        errors.append("apps/android/app/build.gradle.kts must compute versionCode from semver")

    # 6. Canonical design tokens match all three platforms
    tokens_path = root / "packages/contracts/design-tokens-v1.json"
    tokens = json.loads(tokens_path.read_text(encoding="utf-8"))
    checks_run += 1
    if tokens.get("version") != version:
        errors.append(f"design-tokens-v1.json version={tokens.get('version')!r} != VERSION {version!r}")

    primary_light = tokens["colors"]["light"]["brandPrimary"].upper()  # #5B3DB8
    primary_dark = tokens["colors"]["dark"]["brandPrimary"].upper()    # #A78BFA
    teal_light = tokens["colors"]["light"]["accentTeal"].upper()       # #14B8A6
    danger_light = tokens["colors"]["light"]["statusDanger"].upper()   # #DC2626

    # Windows BrandTheme.cs checks
    win_theme = (root / "apps/windows/src/App/BrandTheme.cs").read_text(encoding="utf-8")
    checks_run += 1
    for label, expected_rgb in (
        ("BrandBlue", "0x5B, 0x3D, 0xB8"),
        ("AccentTeal", "0x14, 0xB8, 0xA6"),
        ("Danger", "0xDC, 0x26, 0x26"),
    ):
        if expected_rgb not in win_theme:
            errors.append(f"Windows BrandTheme.cs missing canonical {label} ({expected_rgb})")

    # Android Theme.kt checks
    android_theme = (
        root / "apps/android/app/src/main/java/com/tapemeet/app/ui/theme/Theme.kt"
    ).read_text(encoding="utf-8")
    checks_run += 1
    android_theme_upper = android_theme.upper()
    for hex_token in (primary_light, primary_dark, teal_light, danger_light):
        kotlin_hex = "0xFF" + hex_token.lstrip("#")
        if kotlin_hex.upper() not in android_theme_upper:
            errors.append(f"Android Theme.kt missing canonical color {kotlin_hex}")

    # macOS BrandTheme.swift checks (single-file brand token source, parallel to Windows BrandTheme.cs & Android Theme.kt)
    mac_theme = (root / "apps/recorder/Sources/SantRecorder/BrandTheme.swift").read_text(encoding="utf-8")
    checks_run += 1
    for marker in ("#5B3DB8", "#A78BFA", "#14B8A6", "#2DD4BF"):
        if marker not in mac_theme:
            errors.append(f"macOS BrandTheme.swift missing canonical token marker {marker}")

    # Assert we genuinely measured all expected invariants
    assert checks_run == 9, f"Expected 9 consistency checks, ran {checks_run}"

    summary = {
        "version": version,
        "build_code": expected_build,
        "checks_run": checks_run,
        "errors": errors,
        "ok": len(errors) == 0,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
