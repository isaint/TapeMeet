"""Install the transcription queue so it starts at logon on Windows.

Task Scheduler is the better mechanism — it can restart the daemon on failure and
run it hidden — so it is tried first. But it is not always available: on managed
devices a policy frequently denies task creation outright ("ERROR: Access is
denied." from ``schtasks``, and the same from the ScheduledTasks PowerShell
module), and on such a machine an installer that only knows how to register a
task silently ships a product that never starts.

So this falls back to the per-user ``Run`` registry key, which needs no elevation
and no policy exemption. The trade-off is that the Run key has no restart-on-
failure behaviour; the tray app compensates by probing the control API and
relaunching the daemon when it finds it unreachable.

Use ``--method`` to force one mechanism when you want to test a specific path.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import winreg
from pathlib import Path
from xml.sax.saxutils import escape

DEFAULT_TASK_NAME = r"\AIMeetings\Transcription Queue"
_PERCENT_ENV_VAR = re.compile(r"%([^%]+)%")


def _expand_path(value: str) -> str:
    expanded = os.path.expandvars(value)
    return _PERCENT_ENV_VAR.sub(
        lambda match: os.environ.get(match.group(1), match.group(0)), expanded)
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "AIMeetingsTranscriptionQueue"


def _state_dir(config: Path) -> Path:
    raw = json.loads(config.read_text(encoding="utf-8")).get("state_dir")
    state = (Path(_expand_path(str(raw))) if raw else
             Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AIMeetings" / "state")
    return state if state.is_absolute() else (config.parent / state).resolve()


def _pythonw(python: str) -> str:
    """Prefer pythonw.exe so the daemon runs without a console window."""
    candidate = Path(python).with_name("pythonw.exe")
    return str(candidate) if candidate.is_file() else python


def _task_xml(python: str, queue_dir: Path, config: Path) -> str:
    arguments = f'-m transcription_queue --config "{config}" daemon'
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <Triggers>
    <LogonTrigger><Enabled>true</Enabled></LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <Hidden>true</Hidden>
    <RestartOnFailure><Interval>PT1M</Interval><Count>5</Count></RestartOnFailure>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(python)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
      <WorkingDirectory>{escape(str(queue_dir))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def run_command(python: str, config: Path) -> str:
    """The command line used by the Run-key fallback."""
    return f'"{_pythonw(python)}" -m transcription_queue --config "{config}" daemon'


def install_task(python: str, queue_dir: Path, config: Path, state: Path, task_name: str) -> tuple[bool, str]:
    xml_path = state / "windows-task.xml"
    xml_path.write_text(_task_xml(python, queue_dir, config), encoding="utf-16")
    try:
        result = subprocess.run(
            ["schtasks", "/create", "/tn", task_name, "/xml", str(xml_path), "/f"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return False, str(exc)
    if result.returncode == 0:
        return True, ""
    detail = (result.stderr or result.stdout or "").strip()
    return False, detail or f"schtasks exited {result.returncode}"


def install_run_key(python: str, config: Path) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, run_command(python, config))


def start_now(python: str, queue_dir: Path, config: Path) -> None:
    """Launch the daemon detached so the user does not have to log out first."""
    creation_flags = 0
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        creation_flags |= subprocess.CREATE_NO_WINDOW
    if hasattr(subprocess, "DETACHED_PROCESS"):
        creation_flags |= subprocess.DETACHED_PROCESS
    subprocess.Popen(
        [_pythonw(python), "-m", "transcription_queue", "--config", str(config), "daemon"],
        cwd=str(queue_dir),
        creationflags=creation_flags,
        close_fds=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--task-name", default=DEFAULT_TASK_NAME)
    parser.add_argument("--method", choices=("auto", "task", "run-key"), default="auto")
    parser.add_argument("--no-start", action="store_true")
    args = parser.parse_args()

    if sys.platform != "win32":
        raise SystemExit("install_windows_autostart.py is Windows-only; use install_launchd.py on macOS.")

    queue_dir = Path(__file__).resolve().parents[1]
    config = args.config.resolve()
    if not config.is_file():
        raise SystemExit(f"config not found: {config}")

    state = _state_dir(config)
    state.mkdir(parents=True, exist_ok=True)

    method = args.method
    if method in ("auto", "task"):
        ok, detail = install_task(args.python, queue_dir, config, state, args.task_name)
        if ok:
            print(f"Installed Task Scheduler task {args.task_name}")
            if not args.no_start:
                subprocess.run(["schtasks", "/run", "/tn", args.task_name], check=False)
            return 0
        if method == "task":
            raise SystemExit(f"Task Scheduler registration failed: {detail}")
        print(f"Task Scheduler unavailable ({detail}); falling back to the per-user Run key.")

    install_run_key(args.python, config)
    print(rf"Installed autostart under HKCU\{RUN_KEY}\{RUN_VALUE_NAME}")
    if not args.no_start:
        start_now(args.python, queue_dir, config)
        print("Started the daemon for this session.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
