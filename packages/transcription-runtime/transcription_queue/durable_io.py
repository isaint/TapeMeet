"""Durability primitives shared by every writer of persistent state.

``os.replace`` is atomic with respect to readers: nobody ever observes a
half-written file under the final name. It is *not* durable with respect to
power loss. The rename is a directory operation, and until the containing
directory's own metadata reaches stable storage the rename can be lost even
though the file's contents were fsynced — leaving the destination missing, or
still pointing at the previous inode, after the machine comes back.

Every atomic write in this runtime therefore has to fsync the parent directory
as well as the file. That is what `replace_durably` is for: it is the only
sanctioned way to land a temp file on its final name, and
`tests/test_durable_io.py` fails the build if a bare ``os.replace`` reappears.
"""

from __future__ import annotations

import os
from pathlib import Path

__all__ = ["fsync_dir", "replace_durably"]


def fsync_dir(directory: Path) -> None:
    """Flush ``directory``'s own metadata, so renames inside it survive a crash.

    Opening a directory for reading and fsyncing the descriptor is the POSIX
    way to do this. Windows has no equivalent — a directory cannot be opened as
    a file — and NTFS does not need one, because it journals the rename before
    reporting success. Filesystems that refuse the fsync (some network mounts)
    report EINVAL; the write itself already succeeded, so degrading to the
    non-durable-but-correct behaviour beats failing the caller's write.
    """
    if os.name == "nt":
        return
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def replace_durably(source: Path, destination: Path) -> None:
    """``os.replace`` the file, then make the rename itself crash-durable.

    Callers are expected to have already flushed and fsynced ``source``'s
    contents; this adds the directory-level half that ``os.replace`` omits.
    """
    os.replace(source, destination)
    fsync_dir(Path(destination).parent)
