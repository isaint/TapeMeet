"""Tests for the Windows autostart installer.

The important property under test is graceful degradation: on managed devices
Task Scheduler registration is frequently denied by policy, and the installer must
fall back to the per-user Run key rather than leaving the product unable to start.
"""

import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

windows_only = unittest.skipIf(sys.platform != "win32", "Windows autostart is Windows-only")


@windows_only
class RunCommandTests(unittest.TestCase):
    def setUp(self):
        import install_windows_autostart

        self.mod = install_windows_autostart

    def test_run_command_quotes_paths_containing_spaces(self):
        command = self.mod.run_command(r"C:\Program Files\Python\python.exe", Path(r"C:\My Config\config.json"))
        self.assertIn(r'"C:\My Config\config.json"', command)
        self.assertIn("-m transcription_queue", command)
        self.assertTrue(command.startswith('"'))

    def test_run_command_prefers_pythonw_when_present(self):
        # A console window popping up at every logon is not acceptable for a
        # background daemon.
        with mock.patch.object(Path, "is_file", return_value=True):
            command = self.mod.run_command(r"C:\py\python.exe", Path(r"C:\c.json"))
        self.assertIn("pythonw.exe", command)

    def test_run_command_falls_back_to_python_when_pythonw_missing(self):
        with mock.patch.object(Path, "is_file", return_value=False):
            command = self.mod.run_command(r"C:\py\python.exe", Path(r"C:\c.json"))
        self.assertIn("python.exe", command)
        self.assertNotIn("pythonw.exe", command)

    def test_task_xml_is_well_formed_and_escapes_arguments(self):
        import xml.etree.ElementTree as ET

        xml = self.mod._task_xml(r"C:\py\python.exe", Path(r"C:\queue"), Path(r"C:\a&b\config.json"))
        # Raw "&" would make the XML unparseable, which schtasks rejects.
        ET.fromstring(xml)
        self.assertIn("&amp;", xml)

    def test_task_xml_requests_restart_on_failure(self):
        xml = self.mod._task_xml(r"C:\py\python.exe", Path(r"C:\queue"), Path(r"C:\config.json"))
        self.assertIn("RestartOnFailure", xml)
        self.assertIn("<Hidden>true</Hidden>", xml)


@windows_only
class FallbackTests(unittest.TestCase):
    def setUp(self):
        import install_windows_autostart

        self.mod = install_windows_autostart

    def test_install_task_reports_the_denial_reason(self):
        denied = subprocess.CompletedProcess([], 1, stdout="", stderr="ERROR: Access is denied.")
        with mock.patch.object(self.mod.subprocess, "run", return_value=denied), \
                mock.patch.object(Path, "write_text"):
            ok, detail = self.mod.install_task(
                "python.exe", Path(r"C:\queue"), Path(r"C:\config.json"), Path(r"C:\state"), "task")
        self.assertFalse(ok)
        self.assertIn("Access is denied", detail)

    def test_install_task_success_is_reported_without_detail(self):
        ok_result = subprocess.CompletedProcess([], 0, stdout="SUCCESS", stderr="")
        with mock.patch.object(self.mod.subprocess, "run", return_value=ok_result), \
                mock.patch.object(Path, "write_text"):
            ok, detail = self.mod.install_task(
                "python.exe", Path(r"C:\queue"), Path(r"C:\config.json"), Path(r"C:\state"), "task")
        self.assertTrue(ok)
        self.assertEqual(detail, "")

    def test_install_task_reports_os_error_for_fallback(self):
        with mock.patch.object(self.mod.subprocess, "run", side_effect=OSError("missing")), \
                mock.patch.object(Path, "write_text"):
            ok, detail = self.mod.install_task(
                "python.exe", Path(r"C:\queue"), Path(r"C:\config.json"),
                Path(r"C:\state"), "task")
        self.assertFalse(ok)
        self.assertIn("missing", detail)


@windows_only
class RunKeyRoundTripTests(unittest.TestCase):
    """Exercise registry serialization without changing the user's autostart.

    The production install/remove functions still run, but the OS boundary uses
    a stateful synthetic registry. An empty mock would miss overwrite/delete
    semantics; a real Run key would overwrite or delete an existing installation.
    """

    def setUp(self):
        import install_windows_autostart
        import uninstall_windows_autostart
        import winreg

        self.install = install_windows_autostart
        self.uninstall = uninstall_windows_autostart
        self.values = {}
        self.handle = mock.MagicMock()
        self.handle.__enter__.return_value = self.handle
        self.handle.__exit__.return_value = False

        def open_key(root, path, reserved=0, access=winreg.KEY_READ):
            self.assertEqual(winreg.HKEY_CURRENT_USER, root)
            self.assertEqual(self.install.RUN_KEY, path)
            self.assertEqual(self.install.RUN_KEY, self.uninstall.RUN_KEY)
            self.assertEqual(0, reserved)
            self.assertIn(access, (winreg.KEY_READ, winreg.KEY_SET_VALUE))
            return self.handle

        def set_value(handle, name, reserved, kind, value):
            self.assertIs(self.handle, handle)
            self.assertEqual(self.install.RUN_VALUE_NAME, name)
            self.assertEqual(0, reserved)
            self.assertEqual(winreg.REG_SZ, kind)
            self.assertIsInstance(value, str)
            self.values[name] = (value, kind)

        def query_value(handle, name):
            self.assertIs(self.handle, handle)
            self.assertEqual(self.install.RUN_VALUE_NAME, name)
            if name not in self.values:
                raise FileNotFoundError(name)
            return self.values[name]

        def delete_value(handle, name):
            self.assertIs(self.handle, handle)
            self.assertEqual(self.install.RUN_VALUE_NAME, name)
            if name not in self.values:
                raise FileNotFoundError(name)
            del self.values[name]

        for name, boundary in (("OpenKey", open_key), ("SetValueEx", set_value),
                               ("QueryValueEx", query_value), ("DeleteValue", delete_value)):
            self.enterContext(mock.patch.object(winreg, name, side_effect=boundary))
        self.addCleanup(self.uninstall.remove_run_key)

    def _read(self):
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.install.RUN_KEY) as key:
                return winreg.QueryValueEx(key, self.install.RUN_VALUE_NAME)[0]
        except FileNotFoundError:
            return None

    def test_install_then_uninstall_round_trips(self):
        self.install.install_run_key(sys.executable, Path(r"C:\test\config.json"))
        self.assertIsNotNone(self._read())

        self.assertTrue(self.uninstall.remove_run_key())
        self.assertIsNone(self._read())

    def test_removing_a_missing_entry_is_not_an_error(self):
        self.uninstall.remove_run_key()
        self.assertFalse(self.uninstall.remove_run_key())

    def test_reinstall_overwrites_rather_than_duplicating(self):
        self.install.install_run_key(sys.executable, Path(r"C:\first\config.json"))
        self.install.install_run_key(sys.executable, Path(r"C:\second\config.json"))
        value = self._read()
        self.assertIn("second", value)
        self.assertNotIn("first", value)


class NonWindowsGuardTests(unittest.TestCase):
    @unittest.skipIf(sys.platform == "win32", "checks the non-Windows refusal path")
    def test_scripts_refuse_to_run_off_windows(self):
        for script in ("install_windows_autostart.py", "uninstall_windows_autostart.py"):
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / script), "--help"],
                capture_output=True, text=True, check=False)
            self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
