"""Proposals and application: turn record payloads into file content.

:func:`compute_proposal` derives the full new text for a target from the
current text and the record payload. :func:`apply_record` writes it through
a :class:`~lexicon.writes.WriteSession`; the approval ticket reuses it when
the owner approves a pending item.
"""

from __future__ import annotations

import difflib
import re
from typing import TYPE_CHECKING

from lexicon.errors import LexiconError
from lexicon.vault import Vault

if TYPE_CHECKING:  # pragma: no cover - typing only
    from lexicon.writes import WriteSession

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---", re.DOTALL)
_STATUS_LINE_RE = re.compile(r"^status:\s*.*$", re.MULTILINE)


def set_frontmatter_status(current: str, status: str) -> str:
    """Return ``current`` with the frontmatter ``status:`` set to ``status``.

    An existing ``status:`` line is replaced; otherwise one is inserted at
    the top of the frontmatter block (created when the file has none).
    """
    value = status.strip()
    match = _FRONTMATTER_RE.match(current)
    if match is None:
        return f"---\nstatus: {value}\n---\n{current}"
    block = match.group(1)
    if _STATUS_LINE_RE.search(block):
        new_block = _STATUS_LINE_RE.sub(f"status: {value}", block, count=1)
    elif block.strip():
        new_block = f"status: {value}\n{block}"
    else:
        new_block = f"status: {value}\n"
    return current[: match.start(1)] + new_block + current[match.end(1) :]


def compute_proposal(
    change_type: str, payload: dict, current: str | None, target: str
) -> str:
    """Compute the full proposed text for a change.

    ``current`` is the file's present text, or ``None`` when missing.
    ``new_evidence`` appends payload lines not already present; ``idea_create``
    and the ``*_edit`` types write the payload content verbatim; ``idea_status``
    rewrites the frontmatter ``status:``; ``decline`` proposes no change.
    """
    if change_type == "decline":
        return current if current is not None else ""
    if change_type == "new_evidence":
        lines = list(payload.get("append", []))
        existing = set((current or "").splitlines())
        fresh = [line for line in lines if line not in existing]
        base = current or ""
        if base and not base.endswith("\n"):
            base += "\n"
        return base + "".join(line + "\n" for line in fresh)
    if change_type == "idea_status":
        if current is None:
            raise LexiconError("not_found", f"no such file: {target}")
        return set_frontmatter_status(current, str(payload.get("status", "")))
    if change_type in ("idea_create", "synthesis_edit", "direction_edit", "objectives_edit"):
        return str(payload.get("content", ""))
    raise LexiconError("unknown_type", f"unknown change type: {change_type}")


def proposed_diff(target: str, current: str | None, proposed: str) -> str:
    """Unified diff from current content to proposed content (``""`` if equal)."""
    before = (current or "").splitlines(keepends=True)
    after = proposed.splitlines(keepends=True)
    if before == after:
        return ""
    return "".join(
        difflib.unified_diff(
            before, after, fromfile=f"a/{target}", tofile=f"b/{target}"
        )
    )


def apply_record(vault: Vault, session: WriteSession, record: dict) -> dict:
    """Apply a record's payload through ``session``.

    Returns ``{applied_paths, result_revision}``. ``decline`` records apply
    no knowledge change and return no paths. Revalidation (expected revision,
    prerequisites) is the caller's job — submit and approve check before
    calling this.
    """
    change_type = record.get("change_type")
    target = record.get("target")
    if change_type == "decline" or target is None:
        return {"applied_paths": [], "result_revision": None}
    payload = record.get("payload") or {}
    path = vault.resolve_path(target)
    current = path.read_text(encoding="utf-8") if path.is_file() else None
    proposed = compute_proposal(str(change_type), dict(payload), current, str(target))
    session.write_text(target, proposed)
    return {"applied_paths": [target], "result_revision": vault.revision(target)}
