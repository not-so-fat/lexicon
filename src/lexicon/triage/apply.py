"""Proposals and application: turn record payloads into file content.

:func:`compute_proposal` derives the full new text for a target from the
current text and the record payload. :func:`apply_record` writes it through
a :class:`~lexicon.writes.WriteSession`; the approval ticket reuses it when
the owner approves a pending item.
"""

from __future__ import annotations

import bisect
import difflib
import posixpath
import re
from typing import TYPE_CHECKING

from lexicon import lint as lint_mod
from lexicon.errors import LexiconError
from lexicon.vault import Vault

if TYPE_CHECKING:  # pragma: no cover - typing only
    from lexicon.writes import WriteSession

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---", re.DOTALL)
_STATUS_LINE_RE = re.compile(r"^status:\s*.*$", re.MULTILINE)
_TITLE_LINE_RE = re.compile(r"^title:\s*(.+?)\s*$", re.MULTILINE)
_H1_LINE_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)

#: ``idea_status`` payload value that retires (deletes) the idea instead of
#: rewriting its frontmatter. Only owner approval applies it: submission
#: merely records the proposal, and rejection leaves the file untouched.
RETIRED_STATUS = "retired"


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


def is_retired_payload(payload: dict) -> bool:
    """Whether an ``idea_status`` payload retires its note."""
    return str(payload.get("status", "")).strip().lower() == RETIRED_STATUS


def is_retirement(change_type, payload: dict) -> bool:
    """Whether this change retires (deletes) an idea note."""
    return change_type == "idea_status" and is_retired_payload(payload or {})


def _note_title(current: str, target: str) -> str:
    """Plain title for a retired note: frontmatter ``title:``, else its
    first ``#`` heading, else the filename stem."""
    block = lint_mod.frontmatter_block(current)
    if block:
        match = _TITLE_LINE_RE.search(block)
        if match:
            title = match.group(1).strip().strip("'\"").strip()
            if title:
                return title
    match = _H1_LINE_RE.search(current)
    if match:
        title = match.group(1).strip().rstrip("#").strip()
        if title:
            return title
    stem = posixpath.basename(Vault.normalize_rel(target))
    return stem[:-3] if stem.endswith(".md") else stem


def _rewrite_retired_links(
    text: str, index, target_rels: set[str], title: str
) -> str:
    """Replace wikilinks resolving to the retired target with ``title``.

    Resolution is exactly lint's (:class:`LinkIndex`): path links resolve
    against the vault root, bare names only when unique. Links in fenced
    blocks, HTML comments, or inline code are inert to lint, so they stay
    byte-identical here too.
    """
    comments = [m.span() for m in lint_mod.HTML_COMMENT_RE.finditer(text)]
    # Lint masks HTML comments before it determines fenced lines (see
    # ``lint._iter_links``), so a fence marker inside a comment never opens
    # a block here either. That masking keeps every newline, so line
    # numbers still line up with the original text.
    masked = lint_mod.HTML_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    live = {lineno for lineno, _ in lint_mod.unfenced_indexed(masked)}
    # Inline-code spans need character offsets into the original text, so
    # mask comments a second way that moves nothing: blank every comment
    # character except newlines to a space (same length, same line breaks).
    code_masked = lint_mod.HTML_COMMENT_RE.sub(
        lambda m: "".join("\n" if ch == "\n" else " " for ch in m.group(0)), text
    )
    lines = text.splitlines(keepends=True)
    offsets: list[int] = []
    pos = 0
    for line in lines:
        offsets.append(pos)
        pos += len(line)
    code_spans: list[tuple[int, int]] = []
    for start_of_line, line in zip(offsets, lines, strict=True):
        masked_line = code_masked[start_of_line : start_of_line + len(line)]
        for match in lint_mod.INLINE_CODE_RE.finditer(masked_line):
            code_spans.append((start_of_line + match.start(), start_of_line + match.end()))

    def _in_spans(spans: list[tuple[int, int]], at: int) -> bool:
        return any(start <= at < end for start, end in spans)

    def replace(match: re.Match) -> str:
        at = match.start()
        lineno = bisect.bisect_right(offsets, at)
        if lineno not in live:
            return match.group(0)
        if _in_spans(comments, at) or _in_spans(code_spans, at):
            return match.group(0)
        link_target = lint_mod.wikilink_target(match.group(1))
        if not link_target:
            return match.group(0)
        found = index.resolve_wikilink(link_target)
        if len(found) == 1 and found[0] in target_rels:
            return title
        return match.group(0)

    return lint_mod.WIKILINK_INNER_RE.sub(replace, text)


def _apply_retired(vault: Vault, session: WriteSession, target, current: str) -> dict:
    """Delete a retired idea and plain-text its incoming wikilinks.

    Incoming links are resolved (and every linking file read) before the
    target leaves disk, because resolution needs the target present.
    ``Sources/Chats/`` transcripts and ``Metadata/pending/`` records are
    frozen audit trail, so they are never rewritten — the approved
    proposal record keeps its original payload and embedded references.
    The deletion rides the caller's write session, so the post-write sync
    stages it (``git rm`` semantics) in the same commit as the decision.
    """
    target_rel = Vault.normalize_rel(target)
    target_rels = {target_rel}
    try:
        canonical = vault.canonical_rel(target)
    except LexiconError:
        canonical = ""
    if canonical:
        target_rels.add(canonical)
    title = _note_title(current, target_rel)
    index = lint_mod.LinkIndex(vault.root)
    rewrites: list[tuple[str, str]] = []
    for rel in lint_mod.iter_vault_files(vault.root):
        if not rel.endswith(".md") or rel in target_rels:
            continue
        if rel.startswith("Sources/Chats/") or rel.startswith("Metadata/pending/"):
            continue
        try:
            text = (vault.root / rel).read_text(encoding="utf-8")
        except OSError:
            continue
        rewritten = _rewrite_retired_links(text, index, target_rels, title)
        if rewritten != text:
            rewrites.append((rel, rewritten))
    session.delete(target)
    for rel, rewritten in rewrites:
        session.write_text(rel, rewritten)
    return {
        "applied_paths": [target] + [rel for rel, _ in rewrites],
        "result_revision": None,
    }


def apply_record(
    vault: Vault, session: WriteSession, record: dict, *, owner_approved: bool = False
) -> dict:
    """Apply a record's payload through ``session``.

    Returns ``{applied_paths, result_revision}``. ``decline`` records apply
    no knowledge change and return no paths. An ``idea_status`` record with
    ``payload.status == "retired"`` deletes its target and rewrites
    incoming wikilinks to plain text instead of editing frontmatter. That
    deletion runs only when ``owner_approved`` is set — the direct owner
    approval of that very record — never from submission, rejection, or a
    released dependent. Revalidation (expected revision, prerequisites)
    is the caller's job — submit and approve check before calling this.
    """
    change_type = record.get("change_type")
    target = record.get("target")
    if change_type == "decline" or target is None:
        return {"applied_paths": [], "result_revision": None}
    payload = record.get("payload") or {}
    if is_retirement(change_type, payload) and not owner_approved:
        raise LexiconError(
            "owner_approval_required",
            f"retiring {target} requires explicit owner approval of that record",
        )
    path = vault.resolve_path(target)
    current = path.read_text(encoding="utf-8") if path.is_file() else None
    if is_retirement(change_type, payload):
        if current is None:
            raise LexiconError("not_found", f"no such file: {target}")
        return _apply_retired(vault, session, target, current)
    proposed = compute_proposal(str(change_type), dict(payload), current, str(target))
    session.write_text(target, proposed)
    return {"applied_paths": [target], "result_revision": vault.revision(target)}
