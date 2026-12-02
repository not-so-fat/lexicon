"""Git sync: commit vault changes, pull with rebase, push. Never auto-resolves.

Git is the vault's only sync path. Both entry points below share one core:

* :func:`sync_vault` backs ``lexicon sync`` (the command holds the vault lock).
* :func:`post_write` is the engine post-write hook, called by ``write_session``
  while the vault lock is already held, so it must never lock.

Every result has the shape
``{ok, status, committed, commit, pulled, pushed, conflicts, message}``
where ``status`` is one of ``pushed``, ``up_to_date``, ``no_remote``,
``no_upstream``, ``not_a_repo``, ``conflict`` or ``error``.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from lexicon import index as index_hooks

#: Terminal statuses. ``conflict`` and ``error`` mean the caller should exit 1.
STATUSES = (
    "pushed",
    "up_to_date",
    "no_remote",
    "no_upstream",
    "not_a_repo",
    "conflict",
    "error",
)

_ERROR_STATUSES = frozenset({"conflict", "error"})


def _result(
    status: str,
    *,
    ok: bool | None = None,
    committed: bool = False,
    commit: str | None = None,
    pulled: bool = False,
    pushed: bool = False,
    conflicts: list[str] | None = None,
    message: str = "",
) -> dict:
    if ok is None:
        ok = status not in _ERROR_STATUSES
    return {
        "ok": ok,
        "status": status,
        "committed": committed,
        "commit": commit,
        "pulled": pulled,
        "pushed": pushed,
        "conflicts": list(conflicts or []),
        "message": message,
    }


def _git(root, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
    )


def _git_dir(root) -> Path | None:
    proc = _git(root, "rev-parse", "--absolute-git-dir")
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.strip())


def _operation_in_progress(git_dir: Path) -> str | None:
    """Return ``"rebase"`` or ``"merge"`` when one is already in progress."""
    if (git_dir / "rebase-merge").is_dir() or (git_dir / "rebase-apply").is_dir():
        return "rebase"
    if (git_dir / "MERGE_HEAD").is_file():
        return "merge"
    return None


def _head(root) -> str | None:
    proc = _git(root, "rev-parse", "HEAD")
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def _has_upstream(root) -> bool:
    return _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}").returncode == 0


def _has_remote(root) -> bool:
    proc = _git(root, "remote")
    return proc.returncode == 0 and bool(proc.stdout.strip())


def _unmerged_paths(root) -> list[str]:
    proc = _git(root, "diff", "--name-only", "--diff-filter=U")
    if proc.returncode != 0:
        return []
    return sorted(line for line in proc.stdout.splitlines() if line.strip())


def _is_identity_error(proc: subprocess.CompletedProcess) -> bool:
    text = f"{proc.stdout}\n{proc.stderr}".lower()
    return (
        "author identity unknown" in text
        or "unable to auto-detect email address" in text
        or "user.name" in text
        or "user.email" in text
    )


def _sync_with_message(vault, commit_message: str) -> dict:
    root = vault.root
    git_dir = _git_dir(root)
    if git_dir is None:
        return _result("not_a_repo", message="not a git repository; nothing to sync")

    in_progress = _operation_in_progress(git_dir)
    if in_progress is not None:
        return _result(
            "conflict",
            conflicts=_unmerged_paths(root),
            message=f"{in_progress} already in progress; resolve it before syncing",
        )

    add = _git(root, "add", "-A")
    if add.returncode != 0:
        detail = add.stderr.strip() or add.stdout.strip()
        return _result("error", message=f"git add -A failed: {detail}")

    staged = _git(root, "diff", "--cached", "--quiet")
    if staged.returncode not in (0, 1):
        detail = staged.stderr.strip() or staged.stdout.strip()
        return _result("error", message=f"git diff --cached failed: {detail}")

    committed = False
    commit = None
    if staged.returncode == 1:
        done = _git(root, "commit", "-m", commit_message)
        if done.returncode != 0:
            detail = done.stderr.strip() or done.stdout.strip()
            if _is_identity_error(done):
                return _result("error", message=f"git_identity_missing: {detail}")
            return _result("error", message=f"git commit failed: {detail}")
        committed = True
        commit = _head(root)

    if not _has_upstream(root):
        if _has_remote(root):
            return _result(
                "no_upstream",
                committed=committed,
                commit=commit,
                message="branch has no upstream; committed locally only",
            )
        return _result(
            "no_remote",
            committed=committed,
            commit=commit,
            message="no remote configured; committed locally only",
        )

    old_head = _head(root)
    pull = _git(root, "pull", "--rebase")
    if pull.returncode != 0:
        conflicts = _unmerged_paths(root)
        _git(root, "rebase", "--abort")
        detail = pull.stderr.strip() or pull.stdout.strip()
        return _result(
            "conflict",
            committed=committed,
            commit=commit,
            conflicts=conflicts,
            message=f"pull --rebase failed and was aborted; resolve the conflict: {detail}",
        )

    new_head = _head(root)
    if committed:
        # A successful rebase rewrites the just-created commit; report the
        # commit now on HEAD (and pushed below), not the abandoned object.
        commit = new_head
    pulled = old_head != new_head
    if pulled:
        if old_head is None:
            listed = _git(root, "ls-files")
            changed = sorted(line for line in listed.stdout.splitlines() if line.strip())
        else:
            diff = _git(root, "diff", "--name-only", f"{old_head}..{new_head}")
            changed = sorted(line for line in diff.stdout.splitlines() if line.strip())
        if changed:
            try:
                index_hooks.post_write(vault, changed)
            except Exception:
                pass

    ahead_proc = _git(root, "rev-list", "--count", "@{u}..HEAD")
    ahead = False
    if ahead_proc.returncode == 0 and ahead_proc.stdout.strip().isdigit():
        ahead = int(ahead_proc.stdout.strip()) > 0
    pushed = False
    if ahead:
        push = _git(root, "push")
        if push.returncode != 0:
            detail = push.stderr.strip() or push.stdout.strip()
            return _result(
                "error",
                committed=committed,
                commit=commit,
                pulled=pulled,
                message=f"git push failed: {detail}",
            )
        pushed = True

    if committed or pushed:
        parts = []
        if committed and commit:
            parts.append(f"committed {commit[:7]}")
        elif committed:
            parts.append("committed")
        if pulled:
            parts.append("pulled remote changes")
        if pushed:
            parts.append("pushed")
        return _result(
            "pushed",
            committed=committed,
            commit=commit,
            pulled=pulled,
            pushed=pushed,
            message="; ".join(parts),
        )
    if pulled:
        return _result(
            "up_to_date",
            committed=committed,
            commit=commit,
            pulled=True,
            pushed=False,
            message="pulled remote changes; up to date",
        )
    return _result(
        "up_to_date",
        committed=committed,
        commit=commit,
        pulled=False,
        pushed=False,
        message="already up to date",
    )


SYNC_DIR_NAME = "sync"
LAST_SYNC_NAME = "last.json"


def last_sync_path(vault) -> Path:
    """Return ``<cache_dir>/sync/last.json`` for a vault (never in the vault)."""
    return vault.cache_dir / SYNC_DIR_NAME / LAST_SYNC_NAME


def read_last_sync(vault) -> dict | None:
    """Return the parsed last-sync record, or ``None`` when missing/invalid."""
    path = last_sync_path(vault)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _record_last_sync(vault, result: dict) -> None:
    """Atomically record the last sync result. Never raises."""
    try:
        record = {
            "status": result.get("status"),
            "at": datetime.now(timezone.utc).isoformat(),
            "message": result.get("message", ""),
            "commit": result.get("commit"),
            "conflicts": list(result.get("conflicts") or []),
        }
        path = last_sync_path(vault)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".{LAST_SYNC_NAME}.{os.getpid()}.tmp"
        try:
            tmp.write_text(json.dumps(record), encoding="utf-8")
            os.replace(tmp, path)
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
    except Exception:
        pass


def sync_vault(vault) -> dict:
    """Commit, pull with rebase and push for ``lexicon sync``. Never raises."""
    try:
        stamp = datetime.now(timezone.utc).isoformat()
        result = _sync_with_message(vault, f"lexicon sync: {socket.gethostname()} {stamp}")
    except Exception as exc:
        result = _result("error", message=f"sync failed: {exc}")
    _record_last_sync(vault, result)
    return result


def post_write(vault, changed, message) -> dict:
    """Commit all changes as ``lexicon: <message>``, then pull and push.

    Called by ``write_session`` while the vault lock is already held.
    Never raises; ``not_a_repo`` is a normal skipped status.
    """
    try:
        return _sync_with_message(vault, f"lexicon: {message}")
    except Exception as exc:
        return _result("error", message=f"sync failed: {exc}")
