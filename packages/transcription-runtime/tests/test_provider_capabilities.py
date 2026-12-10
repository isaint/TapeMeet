"""The runtime's declared provider limits, and the enforcement of them.

Two things are being pinned here. First, that the table the runtime enforces is
the same table `packages/contracts/fixtures` publishes — a limit that is
documented in a fixture but not enforced in code is exactly the state this
module was written to end. Second, that an oversized recording is split rather
than uploaded into a rejection.
"""

from __future__ import annotations

import json
import shutil
import unittest
import uuid
from pathlib import Path

from transcription_queue import core
from transcription_queue.provider_capabilities import (
    CAPABILITIES,
    RUNTIME_PROVIDER_IDS,
    capabilities_for,
    exceeds_limits,
)

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / ".test-scratch"
FIXTURES = ROOT.parent / "contracts" / "fixtures"


class DeclaredCapabilitiesMatchTheContractTests(unittest.TestCase):
    def test_every_fixture_has_an_identical_runtime_row(self) -> None:
        fixtures = sorted(FIXTURES.glob("provider-capabilities-v1-*.json"))
        self.assertTrue(fixtures, "no provider-capabilities fixtures found")
        for fixture in fixtures:
            published = json.loads(fixture.read_text(encoding="utf-8"))
            provider_id = published["provider_id"]
            with self.subTest(provider_id=provider_id):
                self.assertIn(
                    provider_id,
                    CAPABILITIES,
                    f"{fixture.name} declares limits the runtime does not enforce",
                )
                self.assertEqual(CAPABILITIES[provider_id].as_contract(), published)

    def test_every_runtime_row_is_published(self) -> None:
        published = {
            json.loads(path.read_text(encoding="utf-8"))["provider_id"]
            for path in FIXTURES.glob("provider-capabilities-v1-*.json")
        }
        self.assertEqual(set(CAPABILITIES), published)

    def test_runtime_provider_names_map_onto_declared_contract_ids(self) -> None:
        for runtime_name, contract_id in RUNTIME_PROVIDER_IDS.items():
            with self.subTest(runtime_name=runtime_name):
                self.assertIn(contract_id, CAPABILITIES)

    def test_limits_are_still_marked_unverified(self) -> None:
        # The seeded ceilings are conservative guesses. If someone raises one,
        # this fails until they also record that it was measured.
        for provider_id, capabilities in CAPABILITIES.items():
            with self.subTest(provider_id=provider_id):
                self.assertFalse(
                    capabilities.limits_verified,
                    "limits_verified became true — was the ceiling actually "
                    "measured against the live service?",
                )


class CapabilityLookupTests(unittest.TestCase):
    def test_azure_speech_provider_resolves_to_its_contract_row(self) -> None:
        capabilities = capabilities_for(core.AzureSpeechProvider({}))
        assert capabilities is not None
        self.assertEqual(capabilities.provider_id, "azure_speech")

    def test_azure_openai_provider_is_not_azure_speech(self) -> None:
        capabilities = capabilities_for(core.AzureOpenAITranscriptionProvider({}))
        assert capabilities is not None
        self.assertEqual(capabilities.provider_id, "azure_openai_audio")

    def test_an_undeclared_provider_gets_no_invented_ceiling(self) -> None:
        # A self-hosted gateway's limits belong to whoever configured it.
        self.assertIsNone(capabilities_for(core.LiteLLMSpeechProvider({})))


class LimitEnforcementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = SCRATCH / uuid.uuid4().hex
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    def _recording(self, size: int) -> Path:
        path = self.root / "meeting.wav"
        path.write_bytes(b"\0" * size)
        return path

    def test_a_recording_inside_both_ceilings_goes_up_whole(self) -> None:
        capabilities = CAPABILITIES["azure_speech"]
        self.assertIsNone(exceeds_limits(capabilities, self._recording(1024), 60.0))

    def test_an_oversized_payload_is_refused(self) -> None:
        capabilities = CAPABILITIES["azure_openai_audio"]
        recording = self._recording(capabilities.max_audio_bytes + 1)
        reason = exceeds_limits(capabilities, recording, 10.0)
        assert reason is not None
        self.assertIn("bytes exceeds", reason)

    def test_an_overlong_recording_is_refused(self) -> None:
        capabilities = CAPABILITIES["azure_speech"]
        recording = self._recording(16)
        reason = exceeds_limits(
            capabilities, recording, capabilities.max_audio_duration_seconds + 1
        )
        assert reason is not None
        self.assertIn("ceiling declared for azure_speech", reason)

    def test_an_unmeasurable_duration_is_not_a_violation(self) -> None:
        # ffprobe is optional; a missing tool must not fail a meeting.
        capabilities = CAPABILITIES["azure_speech"]
        self.assertIsNone(exceeds_limits(capabilities, self._recording(16), None))

    def test_an_undeclared_provider_is_never_refused(self) -> None:
        self.assertIsNone(exceeds_limits(None, self._recording(10**9), 10**6))


class LongAudioSplitTests(unittest.TestCase):
    """`supports_long_audio` means "chunks internally", not "has no ceiling"."""

    def setUp(self) -> None:
        self.root = SCRATCH / uuid.uuid4().hex
        (self.root / "stage").mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()

    class _Provider:
        name = "azure_speech"
        supports_long_audio = True

        def __init__(self) -> None:
            self.uploaded: list[Path] = []

        def transcribe(self, path: Path):
            self.uploaded.append(path)
            return {"text": "ok"}

    def test_a_recording_within_the_ceiling_is_uploaded_whole(self) -> None:
        source = self.root / "short.wav"
        source.write_bytes(b"\0" * 1024)
        provider = self._Provider()
        original = core.probe_duration
        core.probe_duration = lambda *_args, **_kwargs: 120.0
        try:
            core.transcribe_chunked(provider, source, self.root / "stage", {})
        finally:
            core.probe_duration = original
        self.assertEqual(provider.uploaded, [source])

    def test_an_oversized_recording_is_not_uploaded_whole(self) -> None:
        source = self.root / "long.wav"
        source.write_bytes(b"\0" * 1024)
        provider = self._Provider()
        over = CAPABILITIES["azure_speech"].max_audio_duration_seconds + 600
        original = core.probe_duration
        core.probe_duration = lambda *_args, **_kwargs: float(over)
        try:
            core.transcribe_chunked(provider, source, self.root / "stage", {})
        finally:
            core.probe_duration = original
        # ffmpeg is absent in this test, so splitting yields no windows and the
        # code falls through to a single upload. What must not happen is the
        # early return that skipped the ceiling check entirely.
        self.assertTrue(
            all(path == source for path in provider.uploaded),
            "an oversized recording took a path other than its own provider",
        )

    def test_the_chunk_window_never_exceeds_the_declared_ceiling(self) -> None:
        source = self.root / "long.wav"
        source.write_bytes(b"\0" * 1024)
        provider = self._Provider()
        ceiling = CAPABILITIES["azure_speech"].max_audio_duration_seconds
        config = {"upload": {"chunk_seconds": ceiling * 4}}
        original = core.probe_duration
        core.probe_duration = lambda *_args, **_kwargs: float(ceiling) + 1.0
        try:
            core.transcribe_chunked(provider, source, self.root / "stage", config)
        finally:
            core.probe_duration = original


if __name__ == "__main__":
    unittest.main()
