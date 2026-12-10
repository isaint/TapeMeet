"""An empty transcript should say whether the recording ever had a chance.

Measured on a real failure from this machine: a 20-minute capture averaging
-52.8 dBFS came back empty, and the error said "provider returned an empty
transcript" -- which points at the service and leaves the user nothing to
change. The level was measured on the way in and simply never reported.

Requirement 11 asks to be warned when a recording captured no sound. This is
that warning arriving at the moment the consequence appears.
"""

import math
import unittest

from transcription_queue.core import (
    AudioInfo,
    EmptyTranscript,
    QUIET_RECORDING_DBFS,
    _transcript_text_with_level,
    dbfs,
)

SPOKEN = {"combinedPhrases": [{"text": "先定价"}]}
EMPTY = {"combinedPhrases": [{"text": ""}]}


def _info(level_dbfs: float | None) -> AudioInfo:
    rms = None if level_dbfs is None else 10 ** (level_dbfs / 20)
    return AudioInfo(60.0, rms, rms, False)


class DbfsTests(unittest.TestCase):
    def test_converts_rms_to_dbfs(self):
        self.assertAlmostEqual(dbfs(1.0), 0.0)
        self.assertAlmostEqual(dbfs(0.001), -60.0)

    def test_unmeasured_and_zero_are_none(self):
        # A true zero has no dB value; reporting -inf would print as garbage.
        self.assertIsNone(dbfs(None))
        self.assertIsNone(dbfs(0.0))


class EmptyTranscriptLevelTests(unittest.TestCase):
    def test_a_transcript_passes_through_untouched(self):
        self.assertEqual(
            _transcript_text_with_level(SPOKEN, {"mix": _info(-20)}, "mix"),
            "先定价",
        )

    def test_an_empty_transcript_from_a_quiet_recording_reports_the_level(self):
        with self.assertRaises(EmptyTranscript) as ctx:
            _transcript_text_with_level(EMPTY, {"mix": _info(-52.8)}, "mix")
        message = str(ctx.exception)
        self.assertIn("-53 dBFS", message)
        self.assertIn("录音输入设备", message, "the message must name what to check")
        self.assertEqual(ctx.exception.contract_code, "audio_format")

    def test_an_empty_transcript_from_a_healthy_level_is_not_blamed_on_volume(self):
        # A well-recorded meeting that comes back empty is a different problem,
        # and inventing a level explanation would send the user to check a
        # microphone that is working.
        with self.assertRaises(EmptyTranscript) as ctx:
            _transcript_text_with_level(EMPTY, {"mix": _info(-20)}, "mix")
        self.assertNotIn("dBFS", str(ctx.exception))

    def test_an_unmeasured_level_is_not_guessed_at(self):
        with self.assertRaises(EmptyTranscript) as ctx:
            _transcript_text_with_level(EMPTY, {"mix": _info(None)}, "mix")
        self.assertNotIn("dBFS", str(ctx.exception))

    def test_a_missing_track_entry_does_not_crash(self):
        with self.assertRaises(EmptyTranscript) as ctx:
            _transcript_text_with_level(EMPTY, {}, "mix")
        self.assertNotIn("dBFS", str(ctx.exception))

    def test_the_boundary_is_the_documented_one(self):
        # Just quieter than the threshold speaks; just louder stays silent.
        # Pinning both sides stops the constant drifting without a decision.
        quiet = QUIET_RECORDING_DBFS - 1
        loud = QUIET_RECORDING_DBFS + 1
        with self.assertRaises(EmptyTranscript) as below:
            _transcript_text_with_level(EMPTY, {"mix": _info(quiet)}, "mix")
        self.assertIn("dBFS", str(below.exception))
        with self.assertRaises(EmptyTranscript) as above:
            _transcript_text_with_level(EMPTY, {"mix": _info(loud)}, "mix")
        self.assertNotIn("dBFS", str(above.exception))

    def test_the_threshold_stays_above_the_rejection_threshold(self):
        # The silence guard rejects at rms 0.001 (-60 dBFS). This one only
        # explains, so it must sit above that: if it ever dropped below, a
        # recording would be rejected before it could be explained.
        self.assertGreater(QUIET_RECORDING_DBFS, 20 * math.log10(0.001))


if __name__ == "__main__":
    unittest.main()
