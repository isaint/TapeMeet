from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def fetch_json(
    url: str,
    token: str,
    method: str = "GET",
    payload: dict | None = None,
    timeout_seconds: float = 10,
) -> tuple[int, dict]:
    data = None
    headers = {"Authorization": f"Bearer {token}"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout_seconds) as response:
        body = response.read().decode("utf-8")
        return response.status, json.loads(body)


def wait_ready(
    base: str,
    token_path: Path,
    deadline_seconds: float = 10.0,
) -> str:
    deadline = time.time() + deadline_seconds
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            token = token_path.read_text(encoding="utf-8").strip()
            status, payload = fetch_json(f"{base}/healthz", token)
            if status == 200 and payload.get("status") == "ok":
                return token
        except Exception as exc:  # noqa: BLE001
            last_error = exc
        time.sleep(0.2)
    raise RuntimeError(f"control api did not become ready: {last_error}")


def main() -> int:
    scratch = Path(tempfile.mkdtemp(prefix="aime-control-smoke-"))
    process: subprocess.Popen[str] | None = None
    try:
        local = scratch / "intake-local"
        mobile = scratch / "intake-mobile"
        state = scratch / "state"
        vault = scratch / "vault"
        for path in (local, mobile, state, vault):
            path.mkdir(parents=True, exist_ok=True)
        config = scratch / "config.json"
        token_path = state / "control-api.token"
        config.write_text(
            json.dumps(
                {
                    "state_dir": str(state),
                    "vault_root": str(vault),
                    "intake": {"local": str(local), "mobile": str(mobile)},
                    "stability": {"consecutive_scans": 2},
                    "lease_seconds": 10,
                    "retry": {"base_seconds": 10, "jitter": 0},
                    "tools": {"ffmpeg": "__missing__", "ffprobe": "__missing__"},
                    "scan_interval_seconds": 0.2,
                    "control_api": {
                        "enabled": True,
                        "port": 18787,
                        "token_file": "control-api.token",
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        port = 18787
        base = f"http://127.0.0.1:{port}"
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT)
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "transcription_queue",
                "--config",
                str(config),
                "daemon",
            ],
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        token = wait_ready(base, token_path)

        healthz = fetch_json(f"{base}/healthz", token)
        jobs = fetch_json(f"{base}/v1/jobs", token)

        result = {
            "healthz": healthz[1],
            "jobs": jobs[1],
            "daemon_running": process.poll() is None,
        }
        print(json.dumps(result, ensure_ascii=False))
        ok = (
            healthz[0] == 200
            and healthz[1].get("status") == "ok"
            and jobs[0] == 200
            and isinstance(jobs[1].get("jobs"), list)
            and process.poll() is None
        )
        return 0 if ok else 1
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
