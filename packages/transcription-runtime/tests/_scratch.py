"""Where the runtime tests build their throwaway trees.

POSIX keeps the historical ``.test-scratch`` folder inside the package.

Windows without long-path support refuses any path over 260 characters, and the
runtime's own state layout needs up to about 190 of them below the scratch root
(``workbench/_assets/<uuid>/<sha256>/.<name>.<random>.partial``, or a journal
quarantine file). From an ordinary checkout depth the product then fails on
paths that a real ``%LOCALAPPDATA%`` state never reaches, and the suite measures
the checkout location instead of the code. On Windows the trees therefore live
in the system temp directory, in a folder named after the checkout so that two
checkouts running their suites at once stay apart.

Either way it is a disposable test tree, never a real vault or state directory.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path


def scratch_dir(posix_default: Path) -> Path:
    """``posix_default`` on POSIX; a short per-checkout directory on Windows."""
    if os.name != "nt":
        return posix_default
    checkout = os.path.normcase(str(posix_default)).encode("utf-8")
    tag = hashlib.sha256(checkout).hexdigest()[:8]
    # Keep the root as short as possible (<= ~20 chars) so nested SHA-256 asset
    # and publication paths stay well under Windows MAX_PATH (260) even when
    # tests append a 32-char uuid subdir.
    for candidate in (Path(os.environ.get("SystemDrive", "C:") + "\\Temp"),
                      Path(tempfile.gettempdir()).resolve()):
        try:
            root = candidate / f"a-{tag}"
            root.mkdir(parents=True, exist_ok=True)
            return root
        except OSError:
            continue
    return Path(tempfile.gettempdir()).resolve() / f"a-{tag}"
