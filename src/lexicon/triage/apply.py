"""Proposals and application: turn record payloads into file content.

:func:`compute_proposal` derives the full new text for a target from the
current text and the record payload. :func:`apply_record` writes it through
a :class:`~lexicon.writes.WriteSession`; the approval ticket reuses it when
the owner approves a pending item.
"""

from __future__ import annotations

import bisect
import difflib
import os
import posixpath
import re
import subprocess
import tempfile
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


def retire_blocked_reason(vault: Vault | None, rel: str) -> str | None:
    """Why ``rel`` may never be retired, or ``None`` when it may.

    Checks both the submitted spelling and (with a vault) its canonical
    form, so an in-vault symlink alias of a protected note is blocked
    exactly like the note itself. Protected: ``Sources/Transcripts/``,
    ``Sources/Meetings/``, any ``leader-goals.md``, top-level
    ``Templates/``, and the whole ``Metadata/`` tree (pending records,
    recap and review logs are registries, not notes).
    """
    normalized = Vault.normalize_rel(rel)
    candidates = [normalized]
    if vault is not None and normalized:
        try:
            candidates.append(vault.canonical_rel(normalized))
        except LexiconError:
            pass  # an escape is the caller's path_outside_vault failure
    for cand in candidates:
        if not cand:
            continue
        if cand == "Metadata" or cand.startswith("Metadata/"):
            return f"{rel} is under Metadata/ and cannot be retired"
        if cand == "Sources/Transcripts" or cand.startswith("Sources/Transcripts/"):
            return f"{rel} is under Sources/Transcripts/ and cannot be retired"
        if cand == "Sources/Meetings" or cand.startswith("Sources/Meetings/"):
            return f"{rel} is under Sources/Meetings/ and cannot be retired"
        if posixpath.basename(cand).lower() == "leader-goals.md":
            return f"{rel} is a leader-goals.md note and cannot be retired"
        if cand == "Templates" or cand.startswith("Templates/"):
            return f"{rel} is under Templates/ and cannot be retired"
    return None


def retire_targets(record: dict) -> list[str]:
    """The fixed target set of a ``note_retire`` record, in reviewed order."""
    payload = record.get("payload") or {}
    raw = payload.get("targets")
    targets: list[str] = []
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                entry = entry.get("path")
            if isinstance(entry, str) and entry.strip():
                targets.append(Vault.normalize_rel(entry))
    if not targets:
        target = record.get("target")
        if isinstance(target, str) and target.strip():
            targets.append(Vault.normalize_rel(target))
    return targets


def retire_canonical_targets(record: dict) -> list[str]:
    """Canonical vault paths bound to a retirement at submission, aligned
    with :func:`retire_targets`.

    Submission stores the resolved (symlink-free) location of every
    reviewed member beside the submitted spelling. Approval must find
    that same canonical path again: replacing a reviewed regular file
    with a symlink to an unlisted note (even one with identical bytes,
    so the expected revision still matches) changes the canonical
    path, and deleting through the submitted spelling would otherwise
    unlink the unlisted file. Records written before the binding
    existed carry no stored canonical path; those fall back to the
    submitted normalized spelling, which fails closed for any
    symlinked target instead of guessing its reviewed location.
    """
    payload = record.get("payload") or {}
    raw = record.get("canonical_targets")
    if not isinstance(raw, list):
        raw = payload.get("canonical_targets")
    targets = retire_targets(record)
    bound: list[str] = []
    for index, rel in enumerate(targets):
        entry = raw[index] if isinstance(raw, list) and index < len(raw) else None
        if isinstance(entry, dict):
            entry = entry.get("path")
        if isinstance(entry, str) and entry.strip():
            bound.append(Vault.normalize_rel(entry))
        else:
            bound.append(Vault.normalize_rel(rel))
    return bound


#: Change type that adds only a missing ``Source:`` link to existing
#: Evidence bullets (NOT-1744). It never rewrites a claim: each repair
#: names one exact, currently uncited bullet line and the single link to
#: append to it, in place.
EVIDENCE_SOURCE_REPAIR = "evidence_source_repair"


def repair_canonical_targets(record: dict) -> list[str]:
    """Canonical Evidence path bound to a repair at submission.

    Submission stores the resolved (symlink-free) location of the
    reviewed Evidence file beside the submitted spelling, exactly as
    retirement does. Approval must find that same canonical path again
    inside the intended ``Evidence/<area>/``: an Evidence path that is
    (or later becomes) a symlink to a file outside that area, or to any
    other file with identical bytes, must never be written through.
    Records written before the binding existed carry no stored
    canonical path; those fall back to the submitted normalized
    spelling, which fails closed for any symlinked target instead of
    guessing its reviewed location.
    """
    payload = record.get("payload") or {}
    raw = record.get("canonical_targets")
    if not isinstance(raw, list):
        raw = payload.get("canonical_targets")
    if isinstance(raw, list) and raw:
        entry = raw[0]
        if isinstance(entry, dict):
            entry = entry.get("path")
        if isinstance(entry, str) and entry.strip():
            return [Vault.normalize_rel(entry)]
    target = record.get("target")
    if isinstance(target, str) and target.strip():
        return [Vault.normalize_rel(target)]
    return []


def repair_area(record: dict) -> str | None:
    """The intended Evidence area of a repair record, or ``None``.

    The record's own ``area`` wins; otherwise the area is the second
    component of its submitted ``Evidence/<area>/…`` target.
    """
    area = record.get("area")
    if isinstance(area, str) and area.strip():
        return area.strip()
    target = record.get("target")
    if isinstance(target, str):
        parts = Vault.normalize_rel(target).split("/")
        if len(parts) >= 3 and parts[0] == "Evidence" and parts[1] not in ("", ".", ".."):
            return parts[1]
    return None


def check_repair_canonical(
    vault: Vault, rel: str, expected: str, area: str | None = None
) -> str:
    """Return ``rel``'s canonical path, refusing an unreviewed target.

    Raises ``stale`` when the file at ``rel`` now resolves somewhere
    other than the canonical path bound at submission, and
    ``bad_target`` when the bound (or current) canonical path is
    outside ``Evidence/<area>/`` — writing through the submitted
    spelling would then modify a file the owner never reviewed, even
    when its bytes (and therefore the expected revision) are identical.
    Escaping symlinks surface as ``path_outside_vault``.
    """
    try:
        canonical = vault.canonical_rel(rel)
    except LexiconError as exc:
        raise LexiconError(exc.code, f"{rel}: {exc.message}") from exc
    expected_norm = (
        Vault.normalize_rel(expected)
        if isinstance(expected, str) and expected.strip()
        else ""
    )
    if expected_norm and canonical != expected_norm:
        raise LexiconError(
            "stale",
            f"{rel}: canonical path changed from {expected_norm} to {canonical}",
        )
    if area:
        prefix = f"Evidence/{area.strip('/')}/"
        if expected_norm and not expected_norm.startswith(prefix):
            raise LexiconError(
                "bad_target",
                f"{rel}: canonical path {expected_norm} is outside {prefix[:-1]}",
            )
        if not canonical.startswith(prefix):
            raise LexiconError(
                "bad_target",
                f"{rel}: canonical path {canonical} is outside {prefix[:-1]}",
            )
    return canonical

_WIKILINK_ONLY_RE = re.compile(r"^\[\[([^\]\n]+)\]\]$")
_MD_LINK_ONLY_RE = re.compile(r"^\[[^\]\n]*\]\(([^)\n]+)\)$")
_REPAIRED_SUFFIX_RE = re.compile(r"^(?P<base>.*?)\s*[—-]\s*Source:\s*(?P<link>.+)$")


def parse_source_link(link: object) -> tuple[str, str] | None:
    """Parse exactly one wikilink or Markdown link, or ``None``.

    Returns ``("wikilink", inner)`` or ``("link", raw_target)``. Anything
    else — plain text, two links, a ``Source:`` prefix, or a multi-line
    value — is not a usable supplied source.
    """
    if not isinstance(link, str):
        return None
    text = link.strip()
    match = _WIKILINK_ONLY_RE.match(text)
    if match:
        return ("wikilink", match.group(1))
    match = _MD_LINK_ONLY_RE.match(text)
    if match:
        return ("link", match.group(1))
    return None


def normalize_repairs(raw: object) -> list[dict]:
    """Validate and canonicalize repair entries to ``{match, source_link}``.

    Each entry names the exact existing bullet line (``match``; also
    accepted as ``existing``/``line``) and exactly one supplied source
    link (``source_link``; also ``source``/``link``). An entry may instead
    carry the full ``repaired`` line, which must be the match plus only a
    ``— Source: <link>`` suffix; the suffix link is what gets stored, so
    approval can only ever append that suffix. Raises :class:`LexiconError`
    (``bad_repair``/``bad_source_link``) on any other shape.
    """
    if not isinstance(raw, list) or not raw:
        raise LexiconError(
            "bad_repair", "evidence_source_repair needs a non-empty repairs list"
        )
    repairs: list[dict] = []
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, dict):
            raise LexiconError("bad_repair", "each repair must be an object")
        match = entry.get("match", entry.get("existing", entry.get("line")))
        if (
            not isinstance(match, str)
            or not match.strip()
            or "\n" in match
            or "\r" in match
        ):
            raise LexiconError(
                "bad_repair", "each repair needs a one-line match (the exact existing bullet)"
            )
        match = match.rstrip()
        if not lint_mod.DATED_BULLET_RE.match(match):
            raise LexiconError(
                "bad_repair", f"repair match is not a dated evidence bullet: {match}"
            )
        if match in seen:
            raise LexiconError("bad_repair", f"duplicate repair match: {match}")
        seen.add(match)
        link = entry.get("source_link", entry.get("source", entry.get("link")))
        repaired = entry.get("repaired", entry.get("replacement"))
        if link is None and isinstance(repaired, str):
            suffix = _REPAIRED_SUFFIX_RE.match(repaired.rstrip())
            if suffix is None or suffix.group("base").rstrip() != match:
                raise LexiconError(
                    "bad_repair",
                    "repaired line must be the matched bullet plus only a Source suffix",
                )
            link = suffix.group("link")
        if link is None:
            raise LexiconError(
                "bad_repair", "each repair needs exactly one supplied source link"
            )
        if parse_source_link(link) is None:
            raise LexiconError(
                "bad_source_link",
                f"source_link must be exactly one wikilink or Markdown link: {link!r}",
            )
        repairs.append({"match": match, "source_link": str(link).strip()})
    return repairs


def source_link_error(
    vault: Vault, target: str, source_link: str, sources: list[str]
) -> str | None:
    """Why ``source_link`` is not a validated source for ``target``, or ``None``.

    The link must parse as one wikilink/Markdown link, resolve uniquely
    under lint's own rules, and resolve to one of the operation's declared
    ``sources`` — a citation is never accepted from outside the provenance
    the operation itself carries.
    """
    parsed = parse_source_link(source_link)
    if parsed is None:
        return f"source_link must be exactly one wikilink or Markdown link: {source_link!r}"
    kind, raw_target = parsed
    index = lint_mod.LinkIndex(vault.root)
    if kind == "wikilink":
        wikilink_target = lint_mod.wikilink_target(raw_target)
        if not wikilink_target:
            return f"source_link has no target: {source_link!r}"
        resolved = index.resolve_wikilink(wikilink_target)
    else:
        md_target = lint_mod._md_target(raw_target)
        if md_target is None:
            return f"source_link target is out of scope: {source_link!r}"
        resolved = index.resolve_relative(target, md_target)
    if len(resolved) != 1:
        return f"source_link does not resolve uniquely: {source_link!r}"

    def canonical(rel: str) -> str:
        try:
            return vault.canonical_rel(rel) or rel
        except LexiconError:
            return rel

    allowed = {canonical(Vault.normalize_rel(source)) for source in sources}
    if canonical(resolved[0]) not in allowed:
        return f"source_link is not one of the operation sources: {source_link!r}"
    return None


def apply_source_repairs(current: str, raw_repairs: object, tolerate_missing: bool = False) -> str:
    """Return ``current`` with each repair's Source suffix appended in place.

    Repairs apply sequentially against the evolving lines. Only lines
    lint itself recognizes as uncited Evidence bullets can match — the
    1-based ``missing_source`` line numbers from
    :func:`lexicon.lint.missing_source_linenos` — so a dated-looking
    line inside YAML frontmatter or an HTML comment, which lint skips
    and never reported, can never receive a suffix; and an inert copy
    of a bullet does not make the one live copy ambiguous. A match with
    no lint-recognized uncited bullet raises ``repair_not_found``
    (stale, already repaired, or never reported by lint), more than one
    lint-recognized match raises ``ambiguous_repair``, and a matched
    line that already carries a ``Source:`` label raises
    ``already_has_source`` — in every case nothing is returned and
    nothing is written. The matched line's own text (date and claim) is
    kept byte-for-byte apart from trailing whitespace; order and bullet
    count never change.
    """
    repairs = normalize_repairs(raw_repairs)
    lines = current.splitlines(keepends=True)
    for repair in repairs:
        match = repair["match"]
        hits = [
            index
            for index, line in enumerate(lines)
            if line.rstrip("\r\n").rstrip() == match
        ]
        # Restrict to lines lint actually flagged missing_source. Lint
        # skips frontmatter and HTML comments, so raw hits there are not
        # evidence bullets at all and must not be matched or counted
        # toward ambiguity.
        missing = lint_mod.missing_source_linenos("".join(lines))
        lint_hits = [index for index in hits if index + 1 in missing]
        if not lint_hits:
            if tolerate_missing:
                # Applying to current content: the bullet may already
                # carry its Source from an intervening edit. That
                # repair is already in effect; skip it.
                continue
            if len(hits) == 1 and lint_mod.SOURCE_KEY_RE.search(
                lines[hits[0]].rstrip("\r\n").rstrip()
            ):
                raise LexiconError(
                    "already_has_source",
                    f"evidence bullet already has a Source: {match}",
                )
            raise LexiconError(
                "repair_not_found",
                f"no uncited evidence bullet recognized by lint matches: {match}",
            )
        if len(lint_hits) > 1:
            if tolerate_missing:
                continue
            raise LexiconError(
                "ambiguous_repair",
                f"evidence bullet matches {len(lint_hits)} uncited evidence bullets, "
                f"refusing to guess: {match}",
            )
        index = lint_hits[0]
        ending = "\r\n" if lines[index].endswith("\r\n") else ("\n" if lines[index].endswith("\n") else "")
        content = lines[index].rstrip("\r\n").rstrip()
        if lint_mod.SOURCE_KEY_RE.search(content):
            if tolerate_missing:
                continue
            raise LexiconError(
                "already_has_source", f"evidence bullet already has a Source: {match}"
            )
        lines[index] = f"{content} — Source: {repair['source_link']}{ending}"
    return "".join(lines)


def _is_frozen_backlink_path(rel: str) -> bool:
    """Whether ``rel`` is frozen audit trail never rewritten on retire."""
    normalized = Vault.normalize_rel(rel)
    return (
        normalized == "Sources/Chats"
        or normalized.startswith("Sources/Chats/")
        or normalized == "Metadata/pending"
        or normalized.startswith("Metadata/pending/")
    )


def _positional_union_merge(base: str, current: str, proposed: str) -> str:
    """Three-way line merge keeping both sides' edits positionally.

    Diffs ``base``->``current`` and ``base``->``proposed`` with
    ``difflib`` and walks base positions. Non-overlapping edits apply
    as-is. Overlapping edits (both sides changed the same base range,
    or inserted at the same point) emit the proposed side's segment
    followed by the current side's edited lines, so intervening edits
    survive alongside the proposed change. Because edits are anchored
    to base positions — never matched by line content across the whole
    file — repeated lines keep their exact multiplicity on both sides,
    and a current-side edit whose line happens to occur elsewhere in
    the base is not mistaken for unchanged base text.
    """
    base_lines = base.splitlines(keepends=True)
    current_lines = current.splitlines(keepends=True)
    proposed_lines = proposed.splitlines(keepends=True)

    def edits_for(other: list[str], side: str) -> list[tuple[int, int, str, list[str]]]:
        matcher = difflib.SequenceMatcher(None, base_lines, other, autojunk=False)
        return [
            (i1, i2, side, other[j1:j2])
            for tag, i1, i2, j1, j2 in matcher.get_opcodes()
            if tag != "equal"
        ]

    edits = sorted(
        edits_for(current_lines, "current") + edits_for(proposed_lines, "proposed"),
        key=lambda edit: (edit[0], edit[1], edit[2]),
    )

    def segment(side_edits: list[tuple[int, int, str, list[str]]], start: int, end: int) -> list[str]:
        out: list[str] = []
        pos = start
        for i1, i2, _side, lines in sorted(side_edits):
            out.extend(base_lines[pos:i1])
            out.extend(lines)
            pos = i2
        out.extend(base_lines[pos:end])
        return out

    out: list[str] = []
    pos = 0
    index = 0
    while index < len(edits):
        group_start, group_end = edits[index][0], edits[index][1]
        group = [edits[index]]
        index += 1
        while index < len(edits):
            start, end = edits[index][0], edits[index][1]
            overlaps = start < group_end or (
                group_start == group_end and start == group_start
            )
            if not overlaps:
                break
            group_end = max(group_end, end)
            group.append(edits[index])
            index += 1
        out.extend(base_lines[pos:group_start])
        sides = {edit[2] for edit in group}
        if len(sides) == 1:
            out.extend(segment(group, group_start, group_end))
        else:
            proposed_seg = segment(
                [e for e in group if e[2] == "proposed"], group_start, group_end
            )
            current_seg = segment(
                [e for e in group if e[2] == "current"], group_start, group_end
            )
            if proposed_seg == current_seg:
                out.extend(proposed_seg)
            else:
                out.extend(proposed_seg)
                # The proposed segment already carries the unchanged
                # base lines inside the group; append only the current
                # side's own edited lines so intervening content is
                # kept without duplicating those base lines.
                for _i1, _i2, _side, lines in group:
                    if _side == "current":
                        out.extend(lines)
        pos = group_end
    out.extend(base_lines[pos:])
    return "".join(out)


def three_way_merge(base: str, current: str, proposed: str) -> str:
    """Merge ``proposed`` onto ``current``, both derived from ``base``.

    Uses ``git merge-file`` on scratch files outside the vault: edits
    made to the file after the proposal was reviewed (``current``)
    survive alongside the proposed changes. On a genuine conflict a
    positional union merge (:func:`_positional_union_merge`) keeps
    both sides' edits rather than discarding either, preserving
    repeated lines exactly; when git is unavailable that same
    positional merge serves as the fallback instead of returning the
    proposed content wholesale.
    """
    if base == current:
        return proposed
    if proposed == base:
        return current
    try:
        with tempfile.TemporaryDirectory(prefix="lexicon-merge-") as tmp:
            paths = {}
            for name, text in (
                ("current", current),
                ("base", base),
                ("proposed", proposed),
            ):
                path = os.path.join(tmp, name)
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(text)
                paths[name] = path
            proc = subprocess.run(
                ["git", "merge-file", paths["current"], paths["base"], paths["proposed"]],
                capture_output=True,
                text=True,
            )
            try:
                with open(paths["current"], encoding="utf-8") as fh:
                    merged = fh.read()
            except OSError:
                merged = ""
            if proc.returncode == 0:
                return merged
            if proc.returncode < 0 or "<<<<<<<" in merged:
                return _positional_union_merge(base, current, proposed)
    except OSError:
        pass
    return _positional_union_merge(base, current, proposed)


def compute_proposal(
    change_type: str,
    payload: dict,
    current: str | None,
    target: str,
    tolerate_repairs: bool = False,
) -> str:
    """Compute the full proposed text for a change.

    ``current`` is the file's present text, or ``None`` when missing.
    ``new_evidence`` appends payload lines not already present;
    ``evidence_source_repair`` appends only a missing ``Source:`` link to
    each uniquely matched existing bullet, in place; ``idea_create``
    and the ``*_edit`` types write the payload content verbatim; ``idea_status``
    rewrites the frontmatter ``status:``; ``decline`` proposes no change;
    ``note_retire`` proposes deletion (empty text).
    """
    if change_type == "note_retire":
        return ""
    if change_type == "decline":
        return current if current is not None else ""
    if change_type == EVIDENCE_SOURCE_REPAIR:
        if current is None:
            raise LexiconError("missing_target", f"no such file: {target}")
        return apply_source_repairs(current, payload.get("repairs"), tolerate_missing=tolerate_repairs)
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


def is_evidence_repair(change_type) -> bool:
    """Whether this change repairs existing Evidence bullets in place.

    A repair edits an append-only log, so it always waits for its own
    owner approval: neither an ``auto_approve`` policy nor release from a
    prerequisite may apply it.
    """
    return change_type == EVIDENCE_SOURCE_REPAIR


def is_retirement(change_type, payload: dict) -> bool:
    """Whether this change retires (deletes) a note.

    Covers the ``idea_status`` retired payload (NOT-1148) and every
    ``note_retire`` operation (NOT-1153): both delete files, so neither
    may ever apply without its own explicit owner approval.
    """
    if change_type == "note_retire":
        return True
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


def _rewrite_retired_links(text: str, index, titles: dict[str, str]) -> str:
    """Replace wikilinks resolving to a retired target with its plain title.

    ``titles`` maps every resolvable spelling of every retired note
    (submitted and canonical vault-relative paths) to that note's title.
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
        if len(found) == 1 and found[0] in titles:
            return titles[found[0]]
        return match.group(0)

    return lint_mod.WIKILINK_INNER_RE.sub(replace, text)


def _retire_titles(vault: Vault, members: list[tuple[str, str]]) -> dict[str, str]:
    """Map every resolvable spelling of each member to its plain title."""
    titles: dict[str, str] = {}
    for rel, current in members:
        title = _note_title(current, rel)
        titles[Vault.normalize_rel(rel)] = title
        try:
            canonical = vault.canonical_rel(rel)
        except LexiconError:
            canonical = ""
        if canonical:
            titles.setdefault(canonical, title)
    return titles


def _frozen_inode_set(vault: Vault) -> set[tuple[int, int]]:
    """``(device, inode)`` of every file under the frozen trees.

    A hardlink under a writable name shares its frozen target's inode
    while presenting an unrelated path, so path checks alone cannot
    keep it frozen. Symlinked directories are not descended, matching
    the vault scan.
    """
    inodes: set[tuple[int, int]] = set()
    for base_rel in ("Sources/Chats", "Metadata/pending"):
        stack: list[str] = [str(vault.root / base_rel)]
        while stack:
            base = stack.pop()
            try:
                entries = list(os.scandir(base))
            except OSError:
                continue
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    stack.append(entry.path)
                else:
                    inodes.add((info.st_dev, info.st_ino))
    return inodes


def _check_member_canonical(
    vault: Vault, rel: str, expected: str
) -> str:
    """Return ``rel``'s canonical path, refusing a post-review swap.

    Raises ``stale`` when the file at ``rel`` now resolves somewhere
    other than the canonical path bound at submission — deleting
    through the submitted spelling would then unlink a file the
    owner never reviewed.
    """
    try:
        current = vault.canonical_rel(rel)
    except LexiconError as exc:
        raise LexiconError(exc.code, f"{rel}: {exc.message}") from exc
    if current != expected:
        raise LexiconError(
            "stale",
            f"{rel}: canonical path changed from {expected} to {current}",
        )
    return current


def _apply_retired_set(
    vault: Vault,
    session: WriteSession,
    members: list[tuple[str, str]],
    expected_canonicals: list[str] | None = None,
) -> dict:
    """Delete every member note and plain-text all incoming wikilinks.

    ``members`` is ``(submitted_rel, current_text)`` per note, already
    validated present and eligible by the caller.
    ``expected_canonicals`` is the submission-bound canonical path of
    each member, aligned with ``members``; every member is rechecked
    against it before the first mutation, and deletions go through
    those canonical paths, never through a submitted spelling that
    may since have been swapped for a symlink. One link index and one
    vault scan serve the whole set: every linking file is read and every
    rewrite computed in memory before the first deletion, because
    resolution needs the targets present. ``Sources/Chats/`` transcripts
    and ``Metadata/pending/`` records are frozen audit trail, so they are
    never rewritten — the approved proposal record keeps its original
    payload and embedded references. The frozen check applies to both
    the iterated spelling and its canonical path, before any read:
    an in-vault alias (``Alias/chat.md``) of a frozen file is frozen
    exactly like the file itself, and scheduling its rewrite under
    the canonical path means a write can never traverse an alias
    into frozen bytes. Files reached through a symlink
    that escapes the vault are never read or written. The deletions ride
    the caller's write session, so the post-write sync stages them
    (``git rm`` semantics) in the same commit as the decision.
    """
    if expected_canonicals is not None and len(expected_canonicals) == len(members):
        expected = [Vault.normalize_rel(c) for c in expected_canonicals]
    else:
        expected = []
        for rel, _current in members:
            try:
                expected.append(vault.canonical_rel(rel))
            except LexiconError:
                expected.append(Vault.normalize_rel(rel))
    for (rel, _current), canonical in zip(members, expected, strict=True):
        _check_member_canonical(vault, rel, canonical)
    titles = _retire_titles(vault, members)
    index = lint_mod.LinkIndex(vault.root)
    rewrites: list[tuple[str, str]] = []
    seen_canonical: set[str] = set()
    # Frozen inodes (plus the retired members' own inodes, reached
    # under a hardlink name) are never read for rewriting: a hardlink
    # presents an innocent path and canonical form while sharing the
    # frozen file's bytes.
    skip_inodes = _frozen_inode_set(vault)
    for canonical in expected:
        try:
            info = os.stat(vault.resolve_path(canonical))
        except (OSError, LexiconError):
            continue
        skip_inodes.add((info.st_dev, info.st_ino))
    for rel in lint_mod.iter_vault_files(vault.root):
        if not rel.endswith(".md") or rel in titles:
            continue
        if _is_frozen_backlink_path(rel):
            continue
        try:
            canonical = vault.canonical_rel(rel)
            resolved = vault.resolve_path(rel)
        except LexiconError:
            continue  # escaping symlink: never read or write through it
        if not canonical or _is_frozen_backlink_path(canonical):
            continue
        if canonical in titles or canonical in seen_canonical:
            continue
        try:
            info = os.stat(resolved)
        except OSError:
            continue
        if (info.st_dev, info.st_ino) in skip_inodes:
            continue
        seen_canonical.add(canonical)
        try:
            text = resolved.read_text(encoding="utf-8")
        except OSError:
            continue
        rewritten = _rewrite_retired_links(text, index, titles)
        if rewritten != text:
            rewrites.append((canonical, rewritten))
    # Mutations start only now, with every read and rewrite complete.
    # Recheck the bound canonical paths once more, immediately before
    # deleting, so a swap during the scan deletes nothing at all.
    for (rel, _current), canonical in zip(members, expected, strict=True):
        _check_member_canonical(vault, rel, canonical)
    deleted: set[str] = set()
    for canonical in expected:
        if canonical in deleted:
            continue  # same file reached through an alias spelling
        deleted.add(canonical)
        session.delete(canonical)
    for rel, rewritten in rewrites:
        session.write_text(rel, rewritten)
    applied = [rel for rel, _ in members]
    applied.extend(rel for rel, _ in rewrites if rel not in titles)
    return {"applied_paths": applied, "result_revision": None}


def _apply_retired(
    vault: Vault,
    session: WriteSession,
    target,
    current: str,
    expected_canonicals: list[str] | None = None,
) -> dict:
    """Delete a retired idea and plain-text its incoming wikilinks."""
    return _apply_retired_set(
        vault, session, [(str(target), current)], expected_canonicals
    )


def apply_record(
    vault: Vault,
    session: WriteSession,
    record: dict,
    *,
    owner_approved: bool = False,
    apply_to_current: bool = False,
    base_content: str | None = None,
) -> dict:
    """Apply a record's payload through ``session``.

    Returns ``{applied_paths, result_revision}``. ``decline`` records apply
    no knowledge change and return no paths. An ``idea_status`` record with
    ``payload.status == "retired"`` deletes its target and rewrites
    incoming wikilinks to plain text instead of editing frontmatter. A
    ``note_retire`` record deletes its whole fixed target set the same
    way, with one shared link scan. That deletion runs only when
    ``owner_approved`` is set — the direct owner approval of that very
    record — never from submission, rejection, or a released dependent.
    With ``apply_to_current`` the proposal is applied to the target's
    current content: full-content edits are three-way merged against
    ``base_content`` so intervening edits survive, appends/status edits
    compute from current text, repairs skip bullets already fixed, and
    retirements delete the current file at each submitted path (a member
    already gone is simply done).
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
    if is_evidence_repair(change_type) and not owner_approved:
        raise LexiconError(
            "owner_approval_required",
            f"repairing evidence in {target} requires explicit owner approval of that record",
        )
    if change_type == "note_retire":
        members: list[tuple[str, str]] = []
        member_bound: list[str] = []
        bound = retire_canonical_targets(record)
        for rel, canonical in zip(retire_targets(record), bound, strict=True):
            if apply_to_current:
                # Apply to current content: a member that is protected
                # or whose canonical path no longer matches the
                # reviewed identity deletes nothing — and, like every
                # member already gone, never turns a decision on a
                # known record into an error. Only an unknown record
                # ID produces a decision error. If any member cannot
                # be retired the whole set stays put (no partial
                # deletion), mirroring the reviewed batch semantics.
                if retire_blocked_reason(vault, rel) is not None:
                    return {"applied_paths": [], "result_revision": None}
                try:
                    _check_member_canonical(vault, rel, canonical)
                except LexiconError:
                    return {"applied_paths": [], "result_revision": None}
                path = vault.resolve_path(rel)
                current = path.read_text(encoding="utf-8") if path.is_file() else None
                if current is not None:
                    members.append((rel, current))
                    member_bound.append(canonical)
                continue
            blocked = retire_blocked_reason(vault, rel)
            if blocked is not None:
                raise LexiconError("protected_target", blocked)
            _check_member_canonical(vault, rel, canonical)
            path = vault.resolve_path(rel)
            current = path.read_text(encoding="utf-8") if path.is_file() else None
            if current is None:
                raise LexiconError("not_found", f"no such file: {rel}")
            members.append((rel, current))
            member_bound.append(canonical)
        if not members:
            if apply_to_current:
                return {"applied_paths": list(retire_targets(record)), "result_revision": None}
            raise LexiconError("missing_field", "note_retire needs at least one target")
        return _apply_retired_set(vault, session, members, member_bound)
    try:
        path = vault.resolve_path(target)
    except LexiconError:
        # A submitted path swapped for a symlink escaping the vault
        # (evidence repair, retirement, or any other known record):
        # resolving it raises ``path_outside_vault`` before the guarded
        # canonical checks below can run. In current-content mode the
        # decision on a known record still applies (audited, writing
        # nothing through the swapped path); only an unknown record ID
        # produces a decision error.
        if apply_to_current:
            return {"applied_paths": [], "result_revision": None}
        raise
    current = path.read_text(encoding="utf-8") if path.is_file() else None
    if is_retirement(change_type, payload):
        if current is None:
            if apply_to_current:
                return {"applied_paths": [target], "result_revision": None}
            raise LexiconError("not_found", f"no such file: {target}")
        bound = retire_canonical_targets(record)
        # The reviewed canonical path identity binds in both modes;
        # applying to current content only drops content-version checks.
        # In current-content mode a canonical mismatch deletes nothing
        # and is not a decision error for a known record.
        if apply_to_current:
            if retire_blocked_reason(vault, str(target)) is not None:
                return {"applied_paths": [], "result_revision": None}
            try:
                _check_member_canonical(vault, str(target), bound[0])
            except LexiconError:
                return {"applied_paths": [], "result_revision": None}
        else:
            _check_member_canonical(vault, str(target), bound[0])
        return _apply_retired(vault, session, target, current, bound)
    if apply_to_current and current is None and change_type == "idea_status":
        current = ""
    if (
        apply_to_current
        and base_content is not None
        and current is not None
        and change_type in ("idea_create", "synthesis_edit", "direction_edit", "objectives_edit")
    ):
        proposed = three_way_merge(
            base_content, current, str(payload.get("content", ""))
        )
        session.write_text(target, proposed)
        return {"applied_paths": [target], "result_revision": vault.revision(target)}
    proposed = compute_proposal(
        str(change_type),
        dict(payload),
        current,
        str(target),
        tolerate_repairs=apply_to_current,
    )
    if is_evidence_repair(change_type):
        # The canonical Evidence path bound at submission still binds
        # (even when applying to current content): write through it,
        # never through a spelling swapped for a symlink since review.
        # In current-content mode a canonical mismatch writes nothing
        # through the swapped spelling and is not a decision error for
        # a known record — the decision applies (audited, no paths),
        # mirroring the retire handling above. Only an unknown record
        # ID produces a decision error.
        bound = repair_canonical_targets(record)
        try:
            canonical = check_repair_canonical(
                vault,
                str(target),
                bound[0] if bound else "",
                repair_area(record),
            )
        except LexiconError:
            if apply_to_current:
                return {"applied_paths": [], "result_revision": None}
            raise
        session.write_text(canonical, proposed)
    else:
        session.write_text(target, proposed)
    return {"applied_paths": [target], "result_revision": vault.revision(target)}
