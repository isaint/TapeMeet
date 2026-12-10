"""Refuses to let a negative control reach a commit.

The Swift suite carries the same guard. Both exist because neither suite is
run by everyone: a change confined to the runtime is validated with
``python3 -m unittest`` alone and never builds the macOS app, so a Swift-only
guard would not see a marker left in a ``.py`` file, and vice versa. The
duplication is the point.

Why this is worth a test at all: verifying that a test can fail means
deliberately breaking the code it guards and then restoring it. The restore is
the fragile step, and a marker that survives it disables real logic while
looking like a comment. It cannot fail the suite on its own, because sabotage
is written precisely so the suite does not notice it. This repository also has
many worktrees over a single ``.git``, so an edit can appear in a tree without
the session that owns it knowing.

Marker words are assembled from fragments rather than spelled out, so this file
is scanned on the same terms as every other rather than exempting itself — an
exemption is the hole a guard like this dies of.

What it does and does not reach, stated exactly, because a guard trusted past
its range is worse than no guard. It reads the **working tree**, not the index,
so a marker is caught while still unstaged — ``git status`` calls the file
merely modified and this still names it by path and line. What it cannot reach
is another worktree over the same ``.git``: a sibling session's live control is
invisible here, and nothing ref-based sees it either, because it is not a commit
yet. It also only fires when somebody runs the suite. So this converts
"silently committed" into "loudly refused" in *this* tree, and leaves in-flight
edits elsewhere open.
"""
import pathlib
import unittest

MARKERS = ("SABO" + "TAGE", "NEGATIVE-" + "CONTROL")
SUFFIXES = {".py", ".swift", ".cs", ".sh"}
SKIP_PARTS = {".build", "node_modules", "vendor", "__pycache__", ".git"}

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]


def _source_files():
    for tree in ("apps", "packages"):
        root = REPO_ROOT / tree
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            if path.suffix not in SUFFIXES or not path.is_file():
                continue
            if SKIP_PARTS & set(path.parts):
                continue
            yield path


class RepositoryHygieneTests(unittest.TestCase):
    def test_no_negative_control_survived_into_the_tree(self):
        offenders = []
        for path in _source_files():
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for marker in MARKERS:
                if marker not in text:
                    continue
                line = next(
                    (n for n, l in enumerate(text.splitlines(), 1) if marker in l), 0
                )
                offenders.append(f"{path.relative_to(REPO_ROOT)}:{line}")
        self.assertEqual(
            offenders, [],
            "a negative control was left in the tree; restore the file it disabled "
            "before committing — the suite cannot catch this for you, because "
            "sabotage is written precisely so that it does not",
        )

    def test_the_hygiene_scan_actually_reaches_the_source(self):
        """Without this the guard above passes loudest when most broken.

        A wrong root, a renamed tree or a failed walk all yield zero files and
        therefore zero offenders. The floor is deliberately not an exact count
        so ordinary additions do not fail it.

        There is a second, softer tell worth knowing when reading a suite log:
        a scan that reaches nothing is roughly a hundred times faster than one
        that reaches the tree. The guard is quickest exactly when it is most
        useless, so an implausibly fast hygiene run is a reason to look rather
        than a reason to relax. This assertion is the deterministic version of
        that observation; the timing is only a hint.
        """
        files = list(_source_files())
        self.assertGreater(
            len(files), 200,
            f"the scan found {len(files)} source files, which is too few to be the "
            "real tree — the guard above would pass vacuously",
        )
        suffixes = {p.suffix for p in files}
        self.assertIn(".py", suffixes, "expected the Python runtime")
        self.assertIn(".swift", suffixes, "expected the macOS sources")


if __name__ == "__main__":
    unittest.main()
