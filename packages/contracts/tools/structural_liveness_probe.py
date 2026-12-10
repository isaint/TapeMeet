"""Separate guards that are *behaviourally* pinned from guards that merely sit
in a file some static test reads.

The inertness sweep severs a guard by replacing ``raise X(...)`` with an
assignment. That is a sound way to ask "does anything notice this guard is
gone", but it silently answers a second question at the same time: it changes
the *shape* of the module's syntax tree. A test that walks the AST -- and this
repository has one, ``test_no_error_path_writes_anything``, which asserts every
statement inside an ``except`` or ``finally`` block is a ``raise`` -- fails on
that shape change no matter what the guard does or whether any behaviour
depends on it.

So a LIVE verdict from the sweep means "some test goes red when this guard is
severed", which is not the same as "some test exercises this guard". The two
come apart precisely when a static test scans the mutated file, and the sweep
cannot tell the difference because both look like a red run.

This probe re-asks the question with a mutation that preserves the syntax tree:

  * ``if <cond>: raise X(...)``      ->  the condition is rewritten to ``False``
  * ``except E: raise X(...) from e`` ->  the statement becomes a bare ``raise``

Both leave an ``ast.Raise`` exactly where it was, so the AST test still passes,
while the guard stops doing its job: the first can no longer fire, and the
second stops translating the exception type. Anything still red is red for a
behavioural reason.

A mutation that changes nothing is indistinguishable from a guard nothing
depends on, so the landing marker is kept -- appended at module scope, where it
cannot disturb any statement the AST test inspects -- and a null control run
proves the marker alone leaves the suite green before any verdict is believed.
"""

from __future__ import annotations

import argparse
import ast
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from guard_inertness_sweep import (  # noqa: E402
    FAILED_TEST_RE,
    MARKER,
    RAN_RE,
    SEEDS,
    TARGETS,
    _landing_probe,
)


def _enclosing(tree: ast.AST, lineno: int) -> tuple[str, ast.AST] | None:
    """Find the raise at `lineno` and say how it can be defeated in place."""
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if not isinstance(body, list):
            continue
        for statement in body:
            if not isinstance(statement, ast.Raise) or statement.lineno != lineno:
                continue
            if isinstance(node, ast.If) and len(body) == 1:
                return ("condition", node.test)
            if isinstance(node, ast.ExceptHandler):
                return ("reraise", statement)
    return None


def _splice(text: str, node: ast.AST, replacement: str) -> str:
    lines = text.split("\n")
    first, last = node.lineno - 1, node.end_lineno - 1
    head = lines[first][: node.col_offset]
    tail = lines[last][node.end_col_offset :]
    lines[first : last + 1] = [head + replacement + tail]
    return "\n".join(lines)


def _mutate(text: str, lineno: int) -> tuple[str, str] | None:
    found = _enclosing(ast.parse(text), lineno)
    if found is None:
        return None
    kind, node = found
    replacement = "False" if kind == "condition" else "raise"
    mutated = _splice(text, node, replacement)
    ast.parse(mutated)
    return kind, mutated + f"\n{MARKER} = True\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=sorted(TARGETS))
    parser.add_argument("lines", help="comma-separated 1-based line numbers")
    args = parser.parse_args()

    spec = TARGETS[args.target]
    root, mutate_rel = spec["root"], spec["mutate"]
    workdir_rel, tests_dir = spec["cwd"], spec["tests_dir"]
    wanted = [int(x) for x in args.lines.split(",") if x.strip()]
    narrow = [sys.executable, "-m", "unittest", "discover", "-s", tests_dir,
              "-p", spec["pattern"]]
    broad = ([sys.executable, "-m", "unittest", "discover", "-s", tests_dir,
              "-p", "test*.py"] if spec["escalate"] else None)
    probe_source = _landing_probe(spec["probe_module"], spec["probe_path"])

    def run(seed, workdir, argv):
        return subprocess.run(
            argv, cwd=workdir, capture_output=True, text=True,
            env=dict(os.environ, PYTHONHASHSEED=seed, PYTHONDONTWRITEBYTECODE="1"),
        )

    original = (root / mutate_rel).read_text()
    with tempfile.TemporaryDirectory() as workspace:
        sandbox = pathlib.Path(workspace) / root.name
        shutil.copytree(root, sandbox, ignore=shutil.ignore_patterns(
            "__pycache__", ".git", ".build", "*.pyc"))
        workdir, target = sandbox / workdir_rel, sandbox / mutate_rel

        result = run(SEEDS[0], workdir, narrow)
        found = RAN_RE.search(result.stderr)
        if result.returncode != 0 or not found:
            print("baseline is not green; refusing to probe")
            for line in result.stderr.strip().split("\n")[-15:]:
                print(f"  | {line}")
            return 1
        baseline = int(found.group(1))
        print(f"baseline          {baseline} tests, green")

        # Null control: the marker alone must change nothing, or every verdict
        # below is the marker's doing rather than the guard's.
        target.write_text(original + f"\n{MARKER} = True\n")
        control = run(SEEDS[0], workdir, narrow)
        if control.returncode != 0:
            print("null control is red: the landing marker is not inert")
            for line in control.stderr.strip().split("\n")[-15:]:
                print(f"  | {line}")
            return 1
        print("null control      marker alone leaves the suite green")

        behavioural, structural, skipped = [], [], []
        for lineno in wanted:
            made = _mutate(original, lineno)
            if made is None:
                skipped.append((lineno, "no in-place defeat known"))
                continue
            kind, mutated = made
            target.write_text(mutated)
            blamed, red = set(), False
            for seed in SEEDS:
                result = run(seed, workdir, narrow)
                counted = RAN_RE.search(result.stderr)
                if not counted or int(counted.group(1)) != baseline:
                    blamed, red = {"UNSOUND"}, True
                    break
                if result.returncode != 0:
                    if run(seed, workdir, narrow).returncode == 0:
                        blamed, red = {"FLAKE"}, True
                        break
                    blamed |= set(FAILED_TEST_RE.findall(result.stderr))
                    red = True
            if not red and broad:
                wide = run(SEEDS[0], workdir, broad)
                if wide.returncode != 0:
                    if run(SEEDS[0], workdir, broad).returncode != 0:
                        blamed |= set(FAILED_TEST_RE.findall(wide.stderr))
                        red = True
            probe = run(SEEDS[0], workdir, [sys.executable, "-c", probe_source])
            if probe.returncode != 0:
                skipped.append((lineno, "mutation did not land"))
                continue
            (behavioural if red else structural).append((lineno, kind, blamed))

        target.write_text(original)
        # The line numbers are whatever the caller passed. Saying "guards the
        # sweep called live" was true of the first use and false of any other,
        # and an instrument that narrates a premise it cannot check is the
        # thing this file exists to detect.
        print(f"\nprobed            {len(wanted)} guards")
        print(f"behavioural       {len(behavioural)}   (red under a shape-preserving defeat)")
        print(f"structural-only   {len(structural)}   (green: only the AST shape was pinning them)")
        print(f"skipped           {len(skipped)}")
        for lineno, kind, blamed in sorted(behavioural):
            print(f"  behavioural  :{lineno}  [{kind}]  <- {', '.join(sorted(blamed))}")
        for lineno, kind, _ in sorted(structural):
            print(f"  structural   :{lineno}  [{kind}]")
        for lineno, why in sorted(skipped):
            print(f"  skipped      :{lineno}  {why}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
