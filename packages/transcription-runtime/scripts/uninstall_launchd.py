import os
import subprocess
from pathlib import Path

label = "com.aime.transcription-queue"
domain = f"gui/{os.getuid()}"
target = Path.home() / f"Library/LaunchAgents/{label}.plist"
subprocess.run(
    ["launchctl", "bootout", domain, str(target)],
    check=False,
)
target.unlink(missing_ok=True)
print(f"Removed {target}")
