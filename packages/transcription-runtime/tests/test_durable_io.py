"""Durability guards for every writer of persistent state.

`replace_durably` exists because `os.replace` is atomic but not durable: the
rename is a directory operation, and until the parent directory's metadata is
fsynced the rename can vanish in a power loss even though the file's contents
were flushed. These tests pin both the behaviour and the fact that no module
quietly goes back to a bare `os.replace`.
"""

from __future__ import annotations

import ast
import os
import shutil
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path

from transcription_queue import durable_io
from transcription_queue.durable_io import fsync_dir, replace_durably

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / ".test-scratch"
RUNTIME_PACKAGE = Path(durable_io.__file__).resolve().parent

# `durable_io` is the one module allowed to call `os.replace` — it is the
# implementation everyone else routes through.
REPLACE_EXEMPT = {"durable_io.py"}


@contextmanager
def temp_dir():
    root = SCRATCH / uuid.uuid4().hex
    root.mkdir(parents=True, exist_ok=True)
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)
        if SCRATCH.exists() and not any(SCRATCH.iterdir()):
            SCRATCH.rmdir()


class ReplaceDurablyTests(unittest.TestCase):
    def test_replaces_the_file(self) -> None:
        with temp_dir() as root:
            source = root / "source.partial"
            destination = root / "final.json"
            destination.write_bytes(b"old")
            source.write_bytes(b"new")

            replace_durably(source, destination)

            self.assertEqual(destination.read_bytes(), b"new")
            self.assertFalse(source.exists())

    def test_fsyncs_the_destination_directory(self) -> None:
        with temp_dir() as root:
            nested = root / "nested"
            nested.mkdir()
            source = root / "source.partial"
            source.write_bytes(b"payload")

            synced: list[Path] = []
            real_fsync_dir = durable_io.fsync_dir
            durable_io.fsync_dir = lambda path: synced.append(Path(path))
            try:
                durable_io.replace_durably(source, nested / "final.json")
            finally:
                durable_io.fsync_dir = real_fsync_dir

            self.assertEqual(synced, [nested])

    def test_fsync_dir_tolerates_a_filesystem_that_refuses(self) -> None:
        with temp_dir() as root:
            real_fsync = os.fsync

            def refuse(fd: int) -> None:
                raise OSError(22, "Invalid argument")

            os.fsync = refuse
            try:
                fsync_dir(root)  # must not raise: the write already succeeded
            finally:
                os.fsync = real_fsync

    @unittest.skipIf(os.name == "nt", "POSIX-only directory descriptor")
    def test_fsync_dir_closes_its_descriptor(self) -> None:
        with temp_dir() as root:
            before = _open_descriptor_count()
            for _ in range(20):
                fsync_dir(root)
            self.assertLessEqual(_open_descriptor_count(), before + 2)


class NoBareReplaceTests(unittest.TestCase):
    """The guard that keeps the fix from being undone one module at a time."""

    def test_runtime_modules_never_call_os_replace_directly(self) -> None:
        offenders: list[str] = []
        for module in sorted(RUNTIME_PACKAGE.glob("*.py")):
            if module.name in REPLACE_EXEMPT:
                continue
            tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                function = node.func
                if (
                    isinstance(function, ast.Attribute)
                    and function.attr in {"replace", "rename"}
                    and isinstance(function.value, ast.Name)
                    and function.value.id == "os"
                ):
                    offenders.append(f"{module.name}:{node.lineno} os.{function.attr}")

        self.assertEqual(
            offenders,
            [],
            "use transcription_queue.durable_io.replace_durably so the rename is "
            "crash-durable, not just atomic:\n  " + "\n  ".join(offenders),
        )


def _open_descriptor_count() -> int:
    try:
        return len(os.listdir("/dev/fd"))
    except OSError:  # pragma: no cover - platform without /dev/fd
        return 0


if __name__ == "__main__":
    unittest.main()
