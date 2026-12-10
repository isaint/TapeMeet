"""resolve_tool: the installed daemon runs under launchd's minimal PATH, so
tool lookup must fall back to the bundled runtime's bin/ directory instead of
silently returning None and killing every import with a remote 422."""

import os
import stat
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from transcription_queue.core import resolve_tool


class ResolveToolTests(unittest.TestCase):
    def test_explicit_absolute_path_wins_when_it_exists(self):
        with TemporaryDirectory() as tmp:
            tool = Path(tmp) / "ffmpeg"
            tool.write_text("#!/bin/sh\n")
            tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
            resolved = resolve_tool({"tools": {"ffmpeg": str(tool)}}, "ffmpeg")
            self.assertEqual(resolved, str(tool))

    def test_explicit_absolute_path_missing_is_none_not_path_lookup(self):
        # A configured path that doesn't exist must not silently fall through
        # to a different binary on PATH — that would run a tool the user
        # didn't configure.
        resolved = resolve_tool(
            {"tools": {"ffmpeg": "/nonexistent/dir/ffmpeg"}}, "ffmpeg"
        )
        self.assertIsNone(resolved)

    def test_path_lookup_used_when_available(self):
        with mock.patch("transcription_queue.core.shutil.which",
                        return_value="/fake/path/ffmpeg") as which:
            resolved = resolve_tool({}, "ffmpeg")
        which.assert_called_once_with("ffmpeg")
        self.assertEqual(resolved, "/fake/path/ffmpeg")

    def test_bundled_runtime_fallback_when_path_lookup_fails(self):
        # Layout mirrors the app bundle: runtime/python/bin/python3 with the
        # tools at runtime/bin/. parents[2] of the interpreter is runtime/.
        with TemporaryDirectory() as tmp:
            runtime = Path(tmp) / "runtime"
            (runtime / "python" / "bin").mkdir(parents=True)
            (runtime / "bin").mkdir()
            fake_python = runtime / "python" / "bin" / "python3"
            fake_python.write_text("")
            bundled = runtime / "bin" / "ffprobe"
            bundled.write_text("#!/bin/sh\n")
            bundled.chmod(bundled.stat().st_mode | stat.S_IXUSR)
            with mock.patch("transcription_queue.core.shutil.which",
                            return_value=None), \
                 mock.patch.object(sys, "executable", str(fake_python)):
                resolved = resolve_tool({}, "ffprobe")
            # resolve() canonicalises /var -> /private/var on macOS, so
            # compare canonical forms rather than raw strings.
            self.assertIsNotNone(resolved)
            self.assertEqual(Path(resolved).resolve(), bundled.resolve())

    def test_missing_everywhere_is_none(self):
        with TemporaryDirectory() as tmp:
            fake_python = Path(tmp) / "a" / "b" / "python3"
            fake_python.parent.mkdir(parents=True)
            fake_python.write_text("")
            with mock.patch("transcription_queue.core.shutil.which",
                            return_value=None), \
                 mock.patch.object(sys, "executable", str(fake_python)):
                self.assertIsNone(resolve_tool({}, "ffmpeg"))


if __name__ == "__main__":
    unittest.main()
