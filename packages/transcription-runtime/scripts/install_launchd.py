import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

parser = argparse.ArgumentParser()
parser.add_argument("--config", required=True, type=Path)
parser.add_argument("--python", default=os.sys.executable)
parser.add_argument("--no-load", action="store_true")
args = parser.parse_args()

if sys.platform != "darwin":
    raise SystemExit("install_launchd.py is macOS-only; use install_windows_autostart.py on Windows.")

root = Path(__file__).resolve().parents[1]
config = args.config.resolve()
state = Path(json.loads(config.read_text())["state_dir"])
state = state if state.is_absolute() else (config.parent / state).resolve()
state.mkdir(parents=True, exist_ok=True)
label = "com.aime.transcription-queue"
domain = f"gui/{os.getuid()}"
template = root / f"launchd/{label}.plist.template"
text = template.read_text(encoding="utf-8")
for old, new in {
    "__PYTHON__": args.python,
    "__CONFIG__": str(config),
    "__QUEUE_DIR__": str(root),
    "__STATE_DIR__": str(state),
}.items():
    text = text.replace(old, escape(new))

target = Path.home() / f"Library/LaunchAgents/{label}.plist"
target.parent.mkdir(parents=True, exist_ok=True)
target.write_text(text, encoding="utf-8")
print(f"Installed {target}")
if not args.no_load:
    subprocess.run(["launchctl", "bootout", domain, str(target)], check=False)
    subprocess.run(["launchctl", "bootstrap", domain, str(target)], check=True)
    subprocess.run(
        ["launchctl", "kickstart", "-k", f"{domain}/{label}"],
        check=True,
    )
    print("Launch agent loaded and started")
