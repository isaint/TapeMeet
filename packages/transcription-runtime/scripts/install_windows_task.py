import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape


DEFAULT_TASK_NAME = r"\AIMeetings\Transcription Queue"
_PERCENT_ENV_VAR = re.compile(r"%([^%]+)%")


def _expand_path(value: str) -> str:
    expanded = os.path.expandvars(value)
    return _PERCENT_ENV_VAR.sub(
        lambda match: os.environ.get(match.group(1), match.group(0)), expanded)


def _state_dir(config: Path) -> Path:
    raw = json.loads(config.read_text(encoding="utf-8")).get("state_dir")
    state = (Path(_expand_path(str(raw))) if raw else
             Path(os.environ.get("LOCALAPPDATA", Path.home())) / "AIMeetings" / "state")
    return state if state.is_absolute() else (config.parent / state).resolve()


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


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--task-name", default=DEFAULT_TASK_NAME)
    parser.add_argument("--no-start", action="store_true")
    args = parser.parse_args()

    if sys.platform != "win32":
        raise SystemExit("install_windows_task.py is Windows-only; use install_launchd.py on macOS.")

    root = Path(__file__).resolve().parents[1]
    config = args.config.resolve()
    state = _state_dir(config)
    state.mkdir(parents=True, exist_ok=True)
    xml_path = state / "windows-task.xml"
    xml_path.write_text(_task_xml(args.python, root, config), encoding="utf-16")
    subprocess.run(["schtasks", "/create", "/tn", args.task_name, "/xml", str(xml_path), "/f"], check=True)
    if not args.no_start:
        subprocess.run(["schtasks", "/run", "/tn", args.task_name], check=False)
    print(f"Installed Task Scheduler task {args.task_name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
