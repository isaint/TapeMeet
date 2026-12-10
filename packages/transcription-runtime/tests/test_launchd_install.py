import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class LaunchdInstallTests(unittest.TestCase):
    @unittest.skipIf(sys.platform != "darwin", "launchd is macOS-only")
    def test_no_load_generates_queue_plist(self):
        with tempfile.TemporaryDirectory(prefix="aime-launchd-test-") as tmp:
            tmp_path = Path(tmp)
            config = tmp_path / "config.json"
            state_dir = tmp_path / "state"
            config.write_text(
                json.dumps(
                    {
                        "state_dir": str(state_dir),
                        "vault_root": str(tmp_path / "vault"),
                        "intake": {
                            "local": str(tmp_path / "intake-local"),
                            "mobile": str(tmp_path / "intake-mobile"),
                        },
                    }
                ),
                encoding="utf-8",
            )
            home = tmp_path / "home"
            env = dict(os.environ)
            env["HOME"] = str(home)
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/install_launchd.py"),
                    "--config",
                    str(config),
                    "--python",
                    sys.executable,
                    "--no-load",
                ],
                cwd=ROOT,
                check=True,
                env=env,
                capture_output=True,
                text=True,
            )
            launch_agents = home / "Library" / "LaunchAgents"
            queue_plist = launch_agents / "com.aime.transcription-queue.plist"
            self.assertTrue(queue_plist.exists())
            queue_text = queue_plist.read_text(encoding="utf-8")
            self.assertIn(str(config), queue_text)
            self.assertIn("transcription_queue", queue_text)
            self.assertIn("daemon", queue_text)

    @unittest.skipIf(sys.platform == "darwin", "non-darwin guard only")
    def test_install_launchd_refuses_non_darwin(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/install_launchd.py"),
             "--config", str(ROOT / "config.example.json"), "--no-load"],
            cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("macOS-only", result.stderr + result.stdout)

    def test_windows_task_xml_runs_runtime_daemon_hidden(self):
        spec = importlib.util.spec_from_file_location(
            "install_windows_task", ROOT / "scripts" / "install_windows_task.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        xml = module._task_xml(
            sys.executable, ROOT,
            Path(r"C:\Users\me\AppData\Local\AIMeetings\config\queue.json"))
        self.assertIn("<Hidden>true</Hidden>", xml)
        self.assertIn("<RestartOnFailure>", xml)
        self.assertIn("-m transcription_queue", xml)
        self.assertIn("--config", xml)
        self.assertIn("daemon", xml)

    def test_windows_task_state_dir_expands_percent_variable(self):
        spec = importlib.util.spec_from_file_location(
            "install_windows_task_state", ROOT / "scripts" / "install_windows_task.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory(prefix="aime-windows-task-") as tmp:
            config = Path(tmp) / "queue.json"
            config.write_text(json.dumps({"state_dir": "%AIM_TEST_STATE%/state"}),
                              encoding="utf-8")
            with mock.patch.dict(os.environ, {"AIM_TEST_STATE": tmp}):
                self.assertEqual(module._state_dir(config), Path(tmp) / "state")


if __name__ == "__main__":
    unittest.main()
