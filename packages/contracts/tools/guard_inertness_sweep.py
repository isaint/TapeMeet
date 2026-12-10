#!/usr/bin/env python3
"""Report which validator guards carry information, by severing them one at a time.

A guard is *inert* when removing it leaves the whole suite green: the assertion
is written, is reached, and still tells you nothing, because no input ever
reaches the failing branch. That is not an absence of coverage -- nothing is
missing -- so it cannot be found by looking for untested lines. The only way to
see it is to break the guard and observe that nobody notices.

Run it after adding or changing a guard, not once. Fixing one guard can push a
neighbouring branch into inertness: an input written for a new check may trip
that check before it ever reaches the older one behind it.

Non-destructive by construction. The package is copied to a temporary directory
and every mutation happens there, so an interrupted run cannot leave a severed
guard in the working tree.

    python3 packages/contracts/tools/guard_inertness_sweep.py

Bytecode caching is disabled outright: the copy excludes `__pycache__` and every
subprocess runs with `PYTHONDONTWRITEBYTECODE`. This is not belt-and-braces, it is
the fix for a real defect that made this sweep nondeterministic.

Mutations are written to the same path in sequence, and Python's cache key is the
source `(mtime, size)`. No mutation matches the *original* file's size -- but only
21 distinct sizes exist across the 42 guards, and 32 of them share a size with
another mutation. So when consecutive mutations collide in size and land in the
same mtime granularity window, the interpreter serves the *previous guard's*
bytecode, and the current guard inherits a verdict that is not its own. Line 242
(`final transcript segment must be an object`) collides with 112 and 214 and was
scored LIVE for exactly that reason; with caching off it is correctly INERT.

Note which comparison answers the question. "Does any mutation preserve the
original's size" is a true and irrelevant fact; the cache compares each write
against whatever was last compiled at that path.

Every mutation is also run under two fixed hash seeds. Python randomises
`PYTHONHASHSEED` per process, and several validators raise from inside a loop over
a `set`, so which guard fires first can differ between runs. A guard whose verdict
changes with the seed is reported as ORDER-DEPENDENT, because "a test catches this,
but only when the set happens to iterate the right way" is neither live nor inert.

Each run is required to report the same `Ran N tests` as an unmutated baseline.
`unittest discover` exits 0 when it collects zero tests, so a run that failed to
import anything would otherwise be scored INERT -- the instrument's default
answer arriving as a finding. A run whose count does not match is reported as
UNSOUND and excluded from both totals rather than silently counted.

Exit status is 0 when the sweep completes; it is a report, not a gate. Wiring it
as a gate would need a baseline count, and a baseline that has to be edited when
a guard is added is a claim that decays the same way the numbers it replaces do.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

SEEDS = tuple(os.environ.get("SWEEP_SEEDS", "0,1").split(","))
RAN_RE = re.compile(r"^Ran (\d+) tests?", re.MULTILINE)
FAILED_TEST_RE = re.compile(r"^(?:FAIL|ERROR): (\S+)", re.MULTILINE)
MARKER = "sweep_severed_marker"
REPO = pathlib.Path(__file__).resolve().parents[3]

# The contracts package keeps its validators inside its test file, so the file
# being mutated and the suite being run are the same file. The runtime keeps
# them apart, which is why every one of these is a parameter rather than a
# constant: nothing here is specific to either layout.
TARGETS = {
    "contracts": dict(
        root=REPO / "packages/contracts",
        cwd=".",
        mutate="tests/test_transcription_contracts.py",
        tests_dir="tests",
        pattern="test*.py",
        escalate=False,
        probe_module="test_transcription_contracts",
        probe_path="tests",
        guard=r"^\s*raise AssertionError",
    ),
    "meeting-journal": dict(
        # The runtime's suite reaches outside its own package -- one test
        # imports the contracts test module, and the hygiene scan walks the
        # whole tree -- so the sandbox has to be the repository. A
        # package-only copy made the hygiene test fail on 0 scanned files,
        # which is that test doing exactly the job it was written for.
        root=REPO,
        cwd="packages/transcription-runtime",
        mutate="packages/transcription-runtime/transcription_queue/meeting_journal.py",
        tests_dir="tests",
        pattern="test_meeting_journal.py",
        escalate=True,
        probe_module="transcription_queue.meeting_journal",
        probe_path=".",
        guard=r"^\s*raise Journal(?:Validation|Corruption)Error",
    ),
    "vault-materializer": dict(
        root=REPO,
        cwd="packages/transcription-runtime",
        mutate="packages/transcription-runtime/transcription_queue/vault_materializer.py",
        tests_dir="tests",
        pattern="test_vault_materializer.py",
        escalate=True,
        probe_module="transcription_queue.vault_materializer",
        probe_path=".",
        guard=r"^\s*raise (?:Materialization\w+|NoteTarget)Error",
    ),
    "voice-store": dict(
        root=REPO,
        cwd="packages/transcription-runtime",
        mutate="packages/transcription-runtime/transcription_queue/voice_store.py",
        tests_dir="tests",
        pattern="test_voice_store.py",
        escalate=True,
        probe_module="transcription_queue.voice_store",
        probe_path=".",
        # `PermanentError` is included deliberately: it is raised from this
        # module alongside `VoiceStoreError` and carries the same refusals, so
        # a guard pattern naming only the local class would report a clean
        # sweep over a subset it had chosen without saying so.
        guard=r"^\s*raise (?:VoiceStoreError|PermanentError)",
    ),
}


def _sever(lines: list[str], index: int) -> list[str]:
    """Replace the guard at `index` with `pass`, blanking any continuation lines."""
    mutated = list(lines)
    indent = re.match(r"^(\s*)", lines[index]).group(1)
    mutated[index] = f"{indent}{MARKER} = True"
    depth = lines[index].count("(") - lines[index].count(")")
    cursor = index
    while depth > 0 and cursor + 1 < len(lines):
        cursor += 1
        depth += lines[cursor].count("(") - lines[cursor].count(")")
        mutated[cursor] = ""
    return mutated


def _landing_probe(module: str, path_entry: str) -> str:
    """Build the marker-detection probe for whichever module was mutated."""
    return f"""
import sys, types, importlib
sys.path.insert(0, {path_entry!r})
module = importlib.import_module({module!r})

seen = set()
def walk(code):
    if id(code) in seen:
        return False
    seen.add(id(code))
    if "{MARKER}" in code.co_varnames or "{MARKER}" in code.co_names:
        return True
    return any(
        walk(c) for c in code.co_consts if isinstance(c, type(walk.__code__))
    )

landed = any(
    walk(obj.__code__)
    for obj in vars(module).values()
    if isinstance(obj, types.FunctionType)
) or any(
    walk(f.__code__)
    for cls in vars(module).values()
    if isinstance(cls, type)
    for f in vars(cls).values()
    if isinstance(f, types.FunctionType)
)
print("LANDED" if landed else "DID-NOT-LAND")
"""


def _mutation_landed(sandbox: pathlib.Path, probe_source: str) -> bool:
    """Confirm the running bytecode is the mutated bytecode.

    A green suite is equally consistent with "no test pins this guard" and
    "the edit never reached the interpreter", so an `inert` verdict cannot
    certify itself. A failing suite can: failures naming specific tests are
    impossible unless the mutated code ran. This probe is therefore only used
    on green runs.

    `inspect.getsource` would not do -- it re-reads the file that was just
    written and is true regardless of what executed. The marker is a local
    binding, so it cannot appear in a code object unless that code object was
    compiled from the mutated source.
    """
    probe = subprocess.run(
        [sys.executable, "-c", probe_source],
        cwd=sandbox, capture_output=True, text=True,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
    )
    return probe.stdout.strip() == "LANDED"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("target", nargs="?", default="contracts", choices=sorted(TARGETS))
    config = TARGETS[parser.parse_args().target]

    root = config["root"]
    workdir_rel = config["cwd"]
    mutate_rel = pathlib.Path(config["mutate"])
    guard_re = re.compile(config["guard"])
    probe_source = _landing_probe(config["probe_module"], config["probe_path"])

    def discover(pattern: str) -> list[str]:
        return [sys.executable, "-m", "unittest", "discover",
                "-s", config["tests_dir"], "-p", pattern]

    narrow = discover(config["pattern"])
    broad = discover("test*.py") if config["escalate"] else None

    source_lines = (root / mutate_rel).read_text().split("\n")
    guards = [i for i, line in enumerate(source_lines) if guard_re.match(line)]

    live: list[tuple[int, str, str]] = []
    inert: list[tuple[int, str]] = []
    order_dependent: list[tuple[int, str]] = []
    unparseable: list[tuple[int, str]] = []
    unsound: list[tuple[int, str]] = []
    unattributable: list[tuple[int, str]] = []

    def run(seed: str, workdir: pathlib.Path, argv: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run(
            argv, cwd=workdir, capture_output=True, text=True,
            env=dict(os.environ, PYTHONHASHSEED=seed, PYTHONDONTWRITEBYTECODE="1"),
        )

    with tempfile.TemporaryDirectory() as workspace:
        sandbox = pathlib.Path(workspace) / root.name
        shutil.copytree(
            root, sandbox,
            ignore=shutil.ignore_patterns("__pycache__", ".git", ".build", "*.pyc"),
        )
        workdir = sandbox / workdir_rel
        target = sandbox / mutate_rel

        probe = run(SEEDS[0], workdir, narrow)
        found = RAN_RE.search(probe.stderr)
        if probe.returncode != 0 or not found:
            # A bare "not green" is a verdict with no evidence, and the usual
            # cause is environmental (the sandbox omitted something the suite
            # reaches for) rather than a real failure.
            print("baseline suite is not green; fix that before sweeping")
            print(f"  sandbox   {workdir}")
            print(f"  exit      {probe.returncode}")
            print(f"  summary   {found.group(0) if found else '(no Ran line)'}")
            for line in probe.stderr.strip().split("\n")[-25:]:
                print(f"  | {line}")
            return 1
        baseline = int(found.group(1))
        print(f"baseline        {baseline} tests, green   [{mutate_rel}]")

        broad_baseline = None
        if broad:
            wide = run(SEEDS[0], workdir, broad)
            wide_found = RAN_RE.search(wide.stderr)
            if wide.returncode != 0 or not wide_found:
                print("escalation suite is not green; refusing to escalate")
                for line in wide.stderr.strip().split("\n")[-15:]:
                    print(f"  | {line}")
                return 1
            broad_baseline = int(wide_found.group(1))
            print(f"escalation      {broad_baseline} tests, green")

        for index in guards:
            target.write_text("\n".join(_sever(source_lines, index)))
            label = (index + 1, source_lines[index].strip())
            verdicts: set = set()
            blamed: set[str] = set()
            broke = flaky = False
            for seed in SEEDS:
                result = run(seed, workdir, narrow)
                if "SyntaxError" in result.stderr:
                    broke = True
                    break
                counted = RAN_RE.search(result.stderr)
                if not counted or int(counted.group(1)) != baseline:
                    verdicts = {"unsound"}
                    break
                green = result.returncode == 0
                if green and not _mutation_landed(workdir, probe_source):
                    verdicts = {"unsound"}
                    break
                if not green:
                    # A red run is only evidence about this guard if it is
                    # reproducible. The target module may itself be flaky, and a
                    # flake scored LIVE is the instrument reporting someone
                    # else's failure as this guard's coverage.
                    confirm = run(seed, workdir, narrow)
                    if confirm.returncode == 0:
                        flaky = True
                        break
                    blamed |= set(FAILED_TEST_RE.findall(result.stderr))
                verdicts.add(green)

            # A narrow suite can only be wrong in one direction: it cannot see a
            # test outside itself that pins this guard, so `inert` is the verdict
            # it can get wrong. A live verdict needs no *escalation* -- but note
            # that it does not mean "a test exercises this guard", only "some
            # test goes red when it is severed". Severing changes the module's
            # syntax tree, so any static test that walks it goes red for a
            # reason that has nothing to do with behaviour. Measured on
            # vault_materializer: 2 of the 10 live verdicts below were pinned
            # only by an AST-shape test. Run tools/structural_liveness_probe.py
            # over the live set to split those out.
            if broad and not broke and not flaky and verdicts == {True}:
                for seed in SEEDS:
                    wide = run(seed, workdir, broad)
                    counted = RAN_RE.search(wide.stderr)
                    if not counted or int(counted.group(1)) != broad_baseline:
                        verdicts = {"unsound"}
                        break
                    if wide.returncode != 0:
                        confirm = run(seed, workdir, broad)
                        if confirm.returncode == 0:
                            flaky = True
                            break
                        blamed |= set(FAILED_TEST_RE.findall(wide.stderr))
                        verdicts = {False}
                        break

            if broke:
                unparseable.append(label)
            elif flaky:
                unattributable.append(label)
            elif verdicts == {"unsound"}:
                unsound.append(label)
            elif len(verdicts) > 1:
                order_dependent.append(label)
            elif True in verdicts:
                inert.append(label)
            else:
                names = sorted(n.split(".")[-1] for n in blamed)
                live.append((*label, ", ".join(names[:3]) or "(unnamed)"))

    print(f"guards          {len(guards)}")
    print(f"live            {len(live)}   (severing fails reproducibly under every seed)")
    print(f"inert           {len(inert)}   (suite stays green under every seed)")
    print(f"order-dependent {len(order_dependent)}   (verdict changes with PYTHONHASHSEED)")
    print(f"unattributable  {len(unattributable)}   (red once, green on re-run: a flake, not this guard)")
    print(f"unsound         {len(unsound)}   (ran != {baseline} tests, or a green run whose mutation did not land)")
    if unparseable:
        print(f"unparseable     {len(unparseable)}")
    for line_number, text in unsound:
        print(f"  UNSOUND {mutate_rel}:{line_number}  {text[:72]}")
    for line_number, text in unattributable:
        print(f"  FLAKE?  {mutate_rel}:{line_number}  {text[:72]}")
    for line_number, text in order_dependent:
        print(f"  ORDER  {mutate_rel}:{line_number}  {text[:72]}")
    for line_number, text in inert:
        print(f"  inert  {mutate_rel}:{line_number}  {text[:72]}")
    for line_number, text, names in live:
        print(f"  live   {mutate_rel}:{line_number}  <- {names}")
    for line_number, text in unparseable:
        print(f"  ????   {mutate_rel}:{line_number}  {text[:72]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
