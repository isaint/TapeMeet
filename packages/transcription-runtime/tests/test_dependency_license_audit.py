"""Keep the dependency licence audit from silently rotting.

The audit document is deliberately human-readable, but every row carries a
stable ``license-audit`` marker. This test derives the current bundled/runtime
dependency surface from the manifests and build scripts that actually ship code
or fetch model weights, then fails if any key is missing from the document.

No network is used here. Licence *verification* is recorded in the document; the
test only enforces that newly added dependencies cannot bypass that process.
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
# The public edition ships the macOS app as apps/recorder; the legacy apps/macos tree whose
# manifests and notices these audits read is not part of it.
_LEGACY_MACOS = unittest.skipUnless(
    (ROOT / "apps" / "macos").is_dir(), "legacy apps/macos is not in this checkout")
AUDIT = ROOT / "docs" / "DEPENDENCIES_LICENSES.md"


def _key(prefix: str, name: str) -> str:
    return prefix + re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


#: Build outputs, not sources. SwiftPM checks every dependency out under
#: ``.build/checkouts`` complete with *its own* manifests, which pin that
#: project's development and tooling graph — documentation plugins, browser
#: test harnesses, packages we never link. Reading those would make this test
#: pass on a clean clone and fail on any machine that has built the app, and
#: would demand audit rows for code that does not ship. Our own manifests
#: already pin the full transitive closure of what we actually build.
_ARTIFACT_DIRS = frozenset({".build", ".swiftpm", "DerivedData", "bin", "obj"})


def _source_manifests(base: Path, pattern: str) -> list[Path]:
    return [
        path for path in base.rglob(pattern)
        if _ARTIFACT_DIRS.isdisjoint(path.relative_to(base).parts)
    ]


def _package_resolved_keys() -> set[str]:
    keys: set[str] = set()
    for path in _source_manifests(ROOT / "apps" / "macos", "Package.resolved"):
        data = json.loads(path.read_text(encoding="utf-8"))
        for pin in data.get("pins", []):
            identity = pin.get("identity")
            if isinstance(identity, str) and identity:
                keys.add(_key("spm-", identity))
    return keys


def _python_package_keys() -> set[str]:
    keys: set[str] = set()
    runtime = ROOT / "packages" / "transcription-runtime"
    for path in (runtime / "requirements-windows.lock",
                 runtime / "requirements-windows-wheelhouse.lock"):
        for line in path.read_text(encoding="utf-8").splitlines():
            match = re.match(r"^\s*([A-Za-z0-9_.-]+)\s*(?:==|@)", line)
            if match:
                keys.add(_key("pypi-", match.group(1)))
    pyproject = (runtime / "pyproject.toml").read_text(encoding="utf-8")
    if "setuptools" in pyproject:
        keys.add("pypi-setuptools")
    return keys


def _downloaded_runtime_keys() -> set[str]:
    manifest = ROOT / "apps" / "macos" / "scripts" / "vendor" / "runtime-manifest.env"
    text = manifest.read_text(encoding="utf-8")
    keys = set()
    if "PYTHON_URL=" in text:
        keys.add("runtime-cpython-python-build-standalone")
    if "FFMPEG_URL=" in text:
        keys.add("runtime-ffmpeg-source")

    windows = ROOT / "apps" / "windows" / "scripts" / "build_installer.ps1"
    if windows.exists():
        script = windows.read_text(encoding="utf-8")
        if "$FFmpegUrl" in script:
            keys.add("windows-ffmpeg-btbn")
        if "$PythonUrl" in script:
            keys.add("windows-cpython-embed")
        if "$PipWheelUrl" in script:
            keys.add("pypi-pip")
    return keys


def _nuget_keys() -> set[str]:
    keys: set[str] = set()
    for path in _source_manifests(ROOT / "apps" / "windows", "*.csproj"):
        for match in re.finditer(r'<PackageReference\s+Include="([^"]+)"', path.read_text(encoding="utf-8")):
            keys.add(_key("nuget-", match.group(1)))
    return keys


def _model_weight_keys() -> set[str]:
    """Runtime model repos used by the app via WhisperKit/FluidAudio.

    FluidAudio keeps the concrete Hugging Face repo names in its package source,
    not this repository, so the mapping is intentionally explicit. The guards
    tie each key to the local call site that would need updating if a model
    family were added or removed.
    """
    sources = "\n".join(
        path.read_text(encoding="utf-8")
        for path in (ROOT / "apps" / "macos" / "app" / "MeetingTranscriber" / "Sources").glob("*.swift")
    )
    keys: set[str] = set()
    if "WhisperKit.download" in sources:
        keys.add("hf-argmaxinc-whisperkit-coreml")
    if "AsrModels.downloadAndLoad" in sources:
        keys.add("hf-fluidinference-parakeet-tdt-0-6b-v3-coreml")
    if "ctcVariant: .ctc110m" in sources:
        keys.add("hf-fluidinference-parakeet-ctc-110m-coreml")
    if "DiarizerModels.load()" in sources or "ModelHub.loadModels(\n                .diarizer" in sources:
        keys.add("hf-fluidinference-speaker-diarization-coreml")
    if "SortformerModels.loadFromHuggingFace" in sources:
        keys.add("hf-fluidinference-diar-streaming-sortformer-coreml")
    if "VadManager(config:" in sources:
        keys.add("hf-fluidinference-silero-vad-coreml")
    if "StreamingEouAsrManager" in sources:
        keys.add("hf-fluidinference-parakeet-realtime-eou-120m-coreml")
    if "nemotron-speech-streaming-en-0.6b" in sources or "StreamingNemotron" in sources:
        keys.add("hf-fluidinference-nemotron-speech-streaming-en-0-6b-coreml")
        keys.add("hf-fluidinference-nemotron-3-5-asr-streaming-multilingual-0-6b-coreml")
    return keys


class DependencyLicenseAuditTests(unittest.TestCase):

    @_LEGACY_MACOS
    def test_bundled_and_runtime_dependencies_have_audit_rows(self):
        required = (
            _package_resolved_keys()
            | _python_package_keys()
            | _downloaded_runtime_keys()
            | _nuget_keys()
            | _model_weight_keys()
        )
        document = AUDIT.read_text(encoding="utf-8")
        missing = sorted(
            key for key in required
            if f"license-audit: {key}" not in document
        )
        self.assertEqual(missing, [])

    def test_discovery_ignores_dependency_checkouts(self):
        """A built working copy must audit the same surface as a clean clone.

        Without this the suite is green until someone runs `swift build`, and
        then demands licence rows for a dependency's own doc tooling.
        """
        import tempfile

        with tempfile.TemporaryDirectory() as raw:
            base = Path(raw)
            (base / "app").mkdir()
            (base / "app" / "Package.resolved").write_text("{}", encoding="utf-8")
            checkout = base / "app" / ".build" / "checkouts" / "dep"
            checkout.mkdir(parents=True)
            (checkout / "Package.resolved").write_text("{}", encoding="utf-8")

            found = _source_manifests(base, "Package.resolved")

        self.assertEqual(found, [base / "app" / "Package.resolved"])


NOTICES = (
    ROOT / "apps" / "macos" / "app" / "MeetingTranscriber" / "Sources"
    / "Settings" / "LicenseNoticesSection.swift"
)


class AttributionNoticeTests(unittest.TestCase):
    """Identifying a licence is not the same as honouring it.

    Four of the model weights this app downloads are CC-BY-4.0, whose entire
    operative condition is that you credit the author. The audit document
    recorded that and closed with an open question saying nothing proved the
    notice surface existed — and it did not: the app fetched the weights and
    credited nobody. `LicenseNoticesSection.swift` is that surface, and this
    test is the join, so a future dependency cannot be audited into the
    document and then quietly skip the credit it was audited as needing.

    The check runs from Python rather than XCTest because the audit document is
    repository-wide while the notice surface is one client's; a Swift test
    would only ever see the half it ships with.
    """

    def _attribution_keys(self) -> set[str]:
        """Audit rows that say, in their own notes, that credit is owed."""
        keys: set[str] = set()
        for line in AUDIT.read_text(encoding="utf-8").splitlines():
            if "attribution" not in line.lower():
                continue
            found = re.search(r"license-audit: ([a-z0-9-]+)", line)
            if found:
                keys.add(found.group(1))
        return keys

    def test_the_document_still_states_an_attribution_obligation(self):
        # Guards the guard: if the phrasing changes and no row matches, the
        # test below would pass by finding nothing to check.
        self.assertGreaterEqual(len(self._attribution_keys()), 4)

    @_LEGACY_MACOS
    def test_every_credited_dependency_is_credited_in_the_app(self):
        notices = NOTICES.read_text(encoding="utf-8")
        missing = sorted(
            key for key in self._attribution_keys()
            if f'auditKey: "{key}"' not in notices
        )
        self.assertEqual(
            missing, [],
            "these dependencies require attribution but are not shown to the "
            "user in 设置 → 诊断与关于 → 开源与模型许可",
        )

    @_LEGACY_MACOS
    def test_every_notice_names_a_row_that_exists(self):
        # The reverse direction: a notice for a dependency that was removed is
        # a claim about software the user does not have.
        document = AUDIT.read_text(encoding="utf-8")
        claimed = set(re.findall(r'auditKey: "([a-z0-9-]+)"',
                                 NOTICES.read_text(encoding="utf-8")))
        orphaned = sorted(
            key for key in claimed
            if f"license-audit: {key}" not in document
        )
        self.assertEqual(orphaned, [])


if __name__ == "__main__":
    unittest.main()
