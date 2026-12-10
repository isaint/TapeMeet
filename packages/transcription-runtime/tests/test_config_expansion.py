"""Environment-variable expansion in configured paths.

The Windows sample config uses %LOCALAPPDATA%-style paths, so the daemon must
expand them; otherwise it silently creates a directory literally named
"%LOCALAPPDATA%" and stops agreeing with the capture app about where recordings go.
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from transcription_queue.core import (default_config_dir, default_state_dir,
                                      expand_path, normalized_config)


class ExpandPathTests(unittest.TestCase):
    def test_expands_windows_style_variables(self):
        os.environ["AIM_TEST_ROOT"] = r"C:\aim-test"
        self.addCleanup(os.environ.pop, "AIM_TEST_ROOT", None)
        expanded = expand_path("%AIM_TEST_ROOT%/state" if os.name != "nt" else r"%AIM_TEST_ROOT%\state")
        self.assertIn("aim-test", expanded)
        self.assertNotIn("%", expanded)

    def test_expands_posix_style_variables(self):
        os.environ["AIM_TEST_ROOT"] = str(Path.home() / "aim-test")
        self.addCleanup(os.environ.pop, "AIM_TEST_ROOT", None)
        self.assertIn("aim-test", expand_path("$AIM_TEST_ROOT/state"))

    def test_expands_tilde(self):
        self.assertNotIn("~", expand_path("~/aim"))

    def test_unset_variable_is_left_alone_rather_than_emptied(self):
        os.environ.pop("AIM_DEFINITELY_UNSET", None)
        self.assertIn("AIM_DEFINITELY_UNSET", expand_path("%AIM_DEFINITELY_UNSET%/x"))

    def test_plain_absolute_path_is_unchanged(self):
        plain = r"C:\already\absolute" if os.name == "nt" else "/already/absolute"
        self.assertEqual(expand_path(plain), plain)

    def test_windows_default_directories_use_local_app_data(self):
        with (
            mock.patch("transcription_queue.core.sys.platform", "win32"),
            mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\me\AppData\Local"}),
        ):
            self.assertEqual(default_config_dir(),
                             Path(r"C:\Users\me\AppData\Local") / "AIMeetings" / "config")
            self.assertEqual(default_state_dir(),
                             Path(r"C:\Users\me\AppData\Local") / "AIMeetings" / "state")


class NormalizedConfigExpansionTests(unittest.TestCase):
    def test_config_paths_are_expanded_and_absolute(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["AIM_TEST_BASE"] = tmp
            self.addCleanup(os.environ.pop, "AIM_TEST_BASE", None)
            sep = "\\" if os.name == "nt" else "/"
            config = {
                "state_dir": f"%AIM_TEST_BASE%{sep}state",
                "vault_root": f"%AIM_TEST_BASE%{sep}vault",
                "intake": {
                    "local": f"%AIM_TEST_BASE%{sep}recordings",
                    "mobile": f"%AIM_TEST_BASE%{sep}mobile",
                },
                "provider": "litellm_speech",
                "litellm_speech": {"endpoint": "https://example.invalid/v1", "auth_mode": "api_key"},
            }
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps(config), encoding="utf-8")

            resolved = normalized_config(path)

            for value in (resolved["state_dir"], resolved["vault_root"],
                          resolved["intake"]["local"], resolved["intake"]["mobile"]):
                self.assertNotIn("%", value)
                self.assertTrue(Path(value).is_absolute())
                self.assertTrue(Path(value).resolve().is_relative_to(Path(tmp).resolve()))

    def test_shipped_windows_example_config_expands_cleanly(self):
        example = Path(__file__).resolve().parents[1] / "config.windows.example.json"
        if not example.is_file():
            self.skipTest("config.windows.example.json is not present")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
            os.environ, {"LOCALAPPDATA": tmp, "USERPROFILE": tmp}
        ):
            path = Path(tmp) / "config.json"
            path.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
            resolved = normalized_config(path)
            for key in ("state_dir", "vault_root"):
                self.assertNotIn("%", resolved[key])
            self.assertNotIn("%", resolved["intake"]["local"])


if __name__ == "__main__":
    unittest.main()
