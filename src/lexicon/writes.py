"""Serialized engine writes: one lock, then sync and index post-write hooks."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import os
import threading
import time
from pathlib import Path

from lexicon import index as index_hooks
from lexicon import sync as sync_hooks
from lexicon.errors import LexiconError
from lexicon.vault import Vault

LOCK_NAME = "write.lock"
_POLL_INTERVAL = 0.05

_TLS = threading.local()


def _lock_depths() -> dict[str, int]:
    """Per-thread reentrancy depths keyed by lock path, reset after fork."""
    pid = os.getpid()
    if getattr(_TLS, "vault_lock_pid", None) != pid:
        _TLS.vault_lock_pid = pid
        _TLS.vault_lock_depths = {}
    return _TLS.vault_lock_depths


@contextlib.contextmanager
def vault_lock(vault: Vault, timeout: float = 60):
    """Hold an exclusive lock on the vault's write lock file.

    Reentrant within one thread: nested acquisition of the same vault's
    lock succeeds immediately and only the outermost exit unlocks. Other
    threads and processes still block. Raises ``lock_timeout`` when the
    lock cannot be acquired in time.
    """
    lock_path = vault.cache_dir / LOCK_NAME
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    key = str(lock_path)
    depths = _lock_depths()
    if depths.get(key, 0) > 0:
        depths[key] += 1
        try:
            yield
        finally:
            depths[key] -= 1
        return
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if time.monotonic() >= deadline:
                    raise LexiconError(
                        "lock_timeout",
                        f"could not lock {lock_path} within {timeout}s",
                    ) from exc
                time.sleep(_POLL_INTERVAL)
        depths[key] = 1
        try:
            yield
        finally:
            depths[key] = 0
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


class WriteSession:
    """A locked batch of engine writes with post-write hooks on clean exit."""

    def __init__(self, vault: Vault, message: str) -> None:
        self.vault = vault
        self.message = message
        self.result: dict | None = None
        self._changed: list[str] = []
        self._lock: contextlib.AbstractContextManager | None = None

    def __enter__(self) -> WriteSession:
        self._lock = vault_lock(self.vault)
        self._lock.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        try:
            if exc_type is None:
                changed = list(dict.fromkeys(self._changed))
                sync_result = sync_hooks.post_write(self.vault, changed, self.message)
                index_result = index_hooks.post_write(self.vault, changed)
                self.result = {
                    "changed": changed,
                    "sync": sync_result,
                    "index": index_result,
                }
        finally:
            assert self._lock is not None
            self._lock.__exit__(exc_type, exc, tb)
            self._lock = None
        return False

    def _record(self, rel: str | Path) -> str:
        normalized = Vault.normalize_rel(rel)
        self._changed.append(normalized)
        return normalized

    def write_text(self, rel: str | Path, text: str) -> Path:
        """Write a file, creating parent directories, and record the change."""
        path = self.vault.resolve_path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self._record(rel)
        return path

    def append_text(self, rel: str | Path, text: str) -> Path:
        """Append to a file, creating it and parents when missing."""
        path = self.vault.resolve_path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(text)
        self._record(rel)
        return path

    def delete(self, rel: str | Path) -> None:
        """Delete a file and record the change. Missing files raise ``not_found``."""
        path = self.vault.resolve_path(rel)
        if not path.is_file():
            raise LexiconError("not_found", f"no such file: {Vault.normalize_rel(rel)}")
        path.unlink()
        self._record(rel)


def write_session(vault: Vault, message: str) -> WriteSession:
    """Open a serialized write session for a vault."""
    return WriteSession(vault, message)
