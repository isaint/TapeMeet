"""Remove the transcription queue's Windows autostart, whichever form it took.

Removes both the Task Scheduler task and the per-user Run key, because which one
was installed depends on what the machine's policy allowed at install time. A
missing entry is not an error — uninstalling twice must be safe.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import winreg

DEFAULT_TASK_NAME = r"\AIMeetings\Transcription Queue"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "AIMeetingsTranscriptionQueue"


def remove_task(task_name: str) -> bool:
    try:
        subprocess.run(
            ["schtasks", "/end", "/tn", task_name],
            capture_output=True, text=True, check=False)
        result = subprocess.run(
            ["schtasks", "/delete", "/tn", task_name, "/f"],
            capture_output=True, text=True, check=False)
    except OSError:
        return False
    return result.returncode == 0


def remove_run_key() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, RUN_VALUE_NAME)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-name", default=DEFAULT_TASK_NAME)
    args = parser.parse_args()

    if sys.platform != "win32":
        raise SystemExit("uninstall_windows_autostart.py is Windows-only.")

    removed = []
    if remove_task(args.task_name):
        removed.append(f"Task Scheduler task {args.task_name}")
    if remove_run_key():
        removed.append(rf"HKCU\{RUN_KEY}\{RUN_VALUE_NAME}")

    print("Removed: " + ", ".join(removed) if removed else "Nothing to remove.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
