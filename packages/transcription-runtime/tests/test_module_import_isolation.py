"""Every module must import on its own, in a fresh interpreter.

`person_identity` and `people_store` import each other. That is legal today
only because both use `from . import <module>`, which binds a module object
and defers every attribute read to call time. Rewriting either one into the
ordinary `from .x import name` form turns the cycle into a hard ImportError
for whichever module is imported first.

Nothing caught that. With `person_identity`'s import rewritten that way,
`import transcription_queue.people_store` and
`import transcription_queue.voice_identity` both fail outright while the test
suite still reports `OK` -- because every existing entry point reaches
`person_identity` first, and by the time anything asks for `people_store` the
partially-initialised module is already in `sys.modules`. A routine tidy-up
could break a production import path with a full green run behind it.

A subprocess per module is the point rather than an inefficiency: import
order is the variable under test, so the modules cannot share an interpreter
that has already imported some of them.
"""

import subprocess
import sys
import unittest
from pathlib import Path

import transcription_queue

PACKAGE_DIR = Path(transcription_queue.__file__).resolve().parent
IMPORT_ROOT = PACKAGE_DIR.parent


class ModuleImportIsolationTests(unittest.TestCase):
    def _module_names(self) -> list[str]:
        return sorted(
            path.stem
            for path in PACKAGE_DIR.glob("*.py")
            # `__main__` runs the CLI argument parser at import and exits
            # non-zero without `--config`; that is the entry point working,
            # not an import failure.
            if path.stem not in {"__init__", "__main__"}
        )

    def test_the_package_still_has_the_modules_this_guard_assumes(self):
        """Guard the guard: a glob that silently matches nothing passes."""
        names = self._module_names()
        self.assertGreater(len(names), 10, f"suspiciously few modules: {names}")
        for expected in ("people_store", "person_identity", "voice_identity"):
            self.assertIn(expected, names)

    def test_every_module_imports_as_the_first_module_imported(self):
        failures = []
        for name in self._module_names():
            proc = subprocess.run(
                [sys.executable, "-c", f"import transcription_queue.{name}"],
                cwd=str(IMPORT_ROOT),
                capture_output=True,
                text=True,
                timeout=120,
            )
            if proc.returncode != 0:
                last = proc.stderr.strip().splitlines()[-1:] or ["<no stderr>"]
                failures.append(f"{name}: {last[0]}")

        self.assertEqual(
            [],
            failures,
            "these modules cannot be imported first. A circular import is the "
            "usual cause: `from . import x` tolerates a cycle because it defers "
            "attribute reads, but `from .x import name` does not.\n  "
            + "\n  ".join(failures),
        )


if __name__ == "__main__":
    unittest.main()
