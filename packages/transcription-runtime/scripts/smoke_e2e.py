from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from transcription_queue.core import QueueDB, run_once, scan


class FakeProvider:
    name = "fake"

    def transcribe(self, _path: Path):
        return {"segments": [{"speaker": 1, "text": "smoke transcript"}]}


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="aime-meeting-smoke-"))
    try:
        local = root / "intake-local"
        mobile = root / "intake-mobile"
        vault = root / "vault"
        state = root / "state"
        note = vault / "Meetings" / "Smoke.md"
        for path in (local, mobile, state, note.parent):
            path.mkdir(parents=True, exist_ok=True)
        note.write_text("# Smoke\n", encoding="utf-8")

        audio = mobile / "input.m4a"
        audio.write_bytes(b"smoke-audio")
        manifest = mobile / "input.m4a.intake.json"
        manifest.write_text(
            json.dumps(
                {
                    "version": 1,
                    "audioFile": "input.m4a",
                    "noteRelativePath": "Meetings/Smoke.md",
                    "recordedAt": "2026-07-17T14:00:00+08:00",
                    "source": "ios-voice-memos",
                }
            ),
            encoding="utf-8",
        )

        config = {
            "state_dir": str(state),
            "vault_root": str(vault),
            "intake": {"local": str(local), "mobile": str(mobile)},
            "stability": {"consecutive_scans": 2},
            "lease_seconds": 10,
            "retry": {"base_seconds": 10, "jitter": 0},
            "tools": {"ffmpeg": "__missing__", "ffprobe": "__missing__"},
        }

        db = QueueDB(state / "queue.sqlite3")
        try:
            first = scan(config, db)
            second = scan(config, db)
            processed = run_once(config, db, provider=FakeProvider())
        finally:
            db.close()

        transcript = vault / "Meetings" / "_attachments" / "Smoke.transcript.md"
        output = {
            "scan1": {"manifests": first[0], "enqueued": first[1]},
            "scan2": {"manifests": second[0], "enqueued": second[1]},
            "processed": processed,
            "transcript_exists": transcript.exists(),
        }
        print(json.dumps(output, ensure_ascii=False))
        return 0 if processed and transcript.exists() else 1
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
