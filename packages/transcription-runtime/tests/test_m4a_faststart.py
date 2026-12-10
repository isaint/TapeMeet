"""Every M4A the queue writes must be faststart.

This is not a style preference. Azure Fast Transcription answers a
non-faststart upload with `422 InvalidAudioFormat` -- an error that names the
audio, not the layout -- so a capture large enough to be transcoded died and
the cause read as "bad recording". Verified against the live service: the same
audio remuxed with `+faststart` transcribes.

The assertions read the produced file rather than the ffmpeg argv, because the
argv only records an intention and the atom order is the thing Azure reacts to.
"""

import subprocess
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

from transcription_queue.core import (
    compress_for_upload,
    is_faststart_m4a,
    prepare_audio,
    resolve_tool,
)

HAVE_FFMPEG = bool(resolve_tool({}, "ffmpeg"))


def _moov_offset(path: Path) -> int:
    """Byte offset of the `moov` atom. -1 when absent."""
    return path.read_bytes().find(b"moov")


def _mdat_offset(path: Path) -> int:
    return path.read_bytes().find(b"mdat")


def _write_wav(path: Path, seconds: int = 2) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(16000)
        # Non-silent, so the encoder cannot collapse the payload to nothing.
        frames = bytearray()
        for index in range(16000 * seconds):
            value = (index * 37) % 4096 - 2048
            frames += int(value).to_bytes(2, "little", signed=True)
        out.writeframes(bytes(frames))


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg required")
class FaststartTests(unittest.TestCase):
    def test_upload_m4a_puts_moov_before_the_audio_payload(self):
        with TemporaryDirectory() as tmp:
            stage = Path(tmp)
            source = stage / "capture.flac"
            wav = stage / "capture.wav"
            _write_wav(wav)
            subprocess.run(
                [resolve_tool({}, "ffmpeg"), "-v", "error", "-y",
                 "-i", str(wav), str(source)],
                check=True, capture_output=True,
            )

            produced = compress_for_upload(source, stage, {})

            self.assertNotEqual(produced, source, "a FLAC is always transcoded")
            moov, mdat = _moov_offset(produced), _mdat_offset(produced)
            # Prove both atoms were found before comparing them; a -1 would
            # otherwise make the ordering assertion pass on a broken file.
            self.assertGreater(moov, -1, "no moov atom in the upload")
            self.assertGreater(mdat, -1, "no mdat atom in the upload")
            self.assertLess(moov, mdat, "moov must precede mdat for streaming decoders")

    def test_published_attachment_puts_moov_before_the_audio_payload(self):
        with TemporaryDirectory() as tmp:
            stage = Path(tmp)
            wav = stage / "capture.wav"
            _write_wav(wav)
            destination = stage / "out.m4a"

            prepare_audio(wav, destination, {})

            moov, mdat = _moov_offset(destination), _mdat_offset(destination)
            self.assertGreater(moov, -1, "no moov atom in the attachment")
            self.assertGreater(mdat, -1, "no mdat atom in the attachment")
            self.assertLess(moov, mdat, "a vault attachment must seek without a full read")

    def test_the_upload_is_still_decodable_audio(self):
        # Guards the ordering assertions above: a file that is not audio at all
        # would satisfy them vacuously if the encoder had silently failed.
        with TemporaryDirectory() as tmp:
            stage = Path(tmp)
            wav = stage / "capture.wav"
            _write_wav(wav)
            destination = stage / "out.m4a"
            prepare_audio(wav, destination, {})

            probe = subprocess.run(
                [resolve_tool({}, "ffprobe"), "-v", "error",
                 "-select_streams", "a:0", "-show_entries", "stream=codec_name",
                 "-of", "csv=p=0", str(destination)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(probe.returncode, 0, probe.stderr)
            self.assertEqual(probe.stdout.strip(), "aac")

    def test_a_stale_non_faststart_upload_is_rebuilt_not_reused(self):
        """The staged upload is cached, so without this an installation that
        wrote its uploads before the flag existed would reuse the broken files
        forever and the fix would only reach new recordings."""
        with TemporaryDirectory() as tmp:
            stage = Path(tmp)
            wav = stage / "capture.wav"
            _write_wav(wav)
            source = stage / "capture.flac"
            ffmpeg = resolve_tool({}, "ffmpeg")
            subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(wav), str(source)],
                           check=True, capture_output=True)
            # Reproduce exactly what the old build left behind: same encode,
            # no +faststart, and newer than the source so the mtime cache hits.
            stale = stage / "upload.m4a"
            subprocess.run(
                [ffmpeg, "-v", "error", "-y", "-i", str(source), "-vn", "-ac", "1",
                 "-ar", "16000", "-c:a", "aac", "-b:a", "48k", "-f", "ipod", str(stale)],
                check=True, capture_output=True,
            )
            # Prove the fixture really is the broken shape, or the test below
            # would pass against a file that never had the defect.
            self.assertFalse(is_faststart_m4a(stale), "fixture is not the stale shape")

            produced = compress_for_upload(source, stage, {})

            self.assertEqual(produced, stale, "the cache path is still used")
            self.assertTrue(is_faststart_m4a(produced), "stale upload was reused as-is")

    def test_a_faststart_cache_is_reused_rather_than_re_encoded(self):
        with TemporaryDirectory() as tmp:
            stage = Path(tmp)
            wav = stage / "capture.wav"
            _write_wav(wav)
            source = stage / "capture.flac"
            subprocess.run(
                [resolve_tool({}, "ffmpeg"), "-v", "error", "-y",
                 "-i", str(wav), str(source)],
                check=True, capture_output=True,
            )
            first = compress_for_upload(source, stage, {})
            stamp = first.stat().st_mtime_ns

            second = compress_for_upload(source, stage, {})

            self.assertEqual(second, first)
            self.assertEqual(second.stat().st_mtime_ns, stamp,
                             "a good cache must not be re-encoded every attempt")


if __name__ == "__main__":
    unittest.main()
