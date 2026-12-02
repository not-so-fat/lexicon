"""Owner-only ``.lexicon-bak`` backups shared by setup writers.

Agent MCP configs and harness settings may carry env values or other
credentials, so every backup of them must be owner-only (``0o600``):
never more permissive than the source file, even under a permissive
umask or when overwriting a permissive backup left by an older
version.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

BACKUP_SUFFIX = ".lexicon-bak"

#: Owner-only mode for ``.lexicon-bak`` backups.
BACKUP_MODE = 0o600


def backup_path_for(path: str | Path) -> Path:
    """Return the ``.lexicon-bak`` backup path next to ``path``."""
    return Path(f"{path}{BACKUP_SUFFIX}")


def write_private_backup(source: str | Path, raw: bytes) -> Path:
    """Write ``raw`` to the ``.lexicon-bak`` backup with owner-only mode.

    Writes to a same-directory temporary file created ``0o600`` by
    :func:`tempfile.mkstemp` (no group/other read window, whatever the
    umask), then atomically replaces the backup with :func:`os.replace`.
    Sensitive bytes never touch a stale permissive inode, and a
    backup-path symlink is replaced rather than followed. Temporary
    files are removed when the write or replace fails.
    """
    backup = backup_path_for(source)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(backup.parent),
        prefix=backup.name + ".",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
    except BaseException:
        # The fdopen context owns fd once created; close only if open.
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    try:
        os.replace(tmp_name, backup)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return backup
