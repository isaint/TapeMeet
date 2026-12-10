import argparse
import subprocess
import sys

from install_windows_task import DEFAULT_TASK_NAME


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-name", default=DEFAULT_TASK_NAME)
    args = parser.parse_args()
    if sys.platform != "win32":
        raise SystemExit("uninstall_windows_task.py is Windows-only.")
    subprocess.run(["schtasks", "/delete", "/tn", args.task_name, "/f"], check=False)
    print(f"Removed Task Scheduler task {args.task_name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
