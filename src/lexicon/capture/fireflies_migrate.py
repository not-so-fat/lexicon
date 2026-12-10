"""Engine-owned migration of historical Fireflies transcript paths.

Scope includes meeting notes and transcripts. Fireflies transcripts
under ``Sources/Transcripts/Fireflies/`` receive canonical name migration:

* bare-ID files (``<id>.md``, ``<id>.r<n>.md``) are renamed to
  ``YYYY-MM-DD_<Title>_<id>.md`` from their frontmatter date and title;
* nested files created by ``/`` in titles are flattened to that name;
* several files holding the same Fireflies ID are consolidated into one,
  dropping bodies whose text is identical (newline style aside) and
  appending distinct bodies so no content is lost;
* vault-local links and embeds pointing at a moved file are rewritten with their
  headings, block references, and aliases intact.

Top-level notes with legacy spellings are renamed from their stored title.
When a meeting start is available, filename and frontmatter dates use the
Pacific calendar.

:func:`plan` is read-only. :func:`apply` re-plans under the vault write
lock and writes through one engine write session (commit, sync, index).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote as url_quote
from urllib.parse import unquote, urlsplit

from lexicon.capture import meeting_archive
from lexicon.capture.fireflies_names import (
    LEGACY_NAME_RE,
    PACIFIC,
    canonical_filename,
    front_id,
    iter_notes,
    meeting_date,
    meeting_start,
    name_id,
    normalize_date,
    revision_of,
)
from lexicon.capture.formats import ACCOUNT_RE
from lexicon.capture.store import parse_frontmatter, quote, safe_id, transcript_dir
from lexicon.errors import LexiconError
from lexicon.writes import vault_lock, write_session

FIREFLIES_ROOT = transcript_dir("fireflies")
MERGE_MARKER = "## Merged copy:"
MERGE_METADATA_MARKER = "## Merged metadata:"

_MARKDOWN_LINK_RE = re.compile(
    r"(\]\(\s*)(<[^>\n]+>|(?:[^()\s]|\([^()\n]*\))+)(?=\s|\))"
)
_WIKILINK_RE = re.compile(r"(!?)\[\[([^\[\]\n]+?)\]\]")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _split_front(text: str) -> tuple[str, str]:
    """Return (frontmatter block incl. fences, body)."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        return "", text
    for index in range(1, len(lines)):
        if lines[index].rstrip("\r\n") == "---":
            return "".join(lines[: index + 1]), "".join(lines[index + 1 :])
    return "", text


#: Per-copy bookkeeping keys that describe one capture, not the meeting;
#: they are never carried over from a non-primary copy.
_BOOKKEEPING_KEYS = {"revision", "captured", "content_sha256", "previous"}


def _front_entries(front_block: str) -> list[tuple[str, str]]:
    """Ordered ``(key, raw lines)`` entries of a frontmatter block.

    A key's raw text includes its continuation lines (indented lines and
    ``- item`` list entries), so block lists such as ``participants:``
    survive verbatim. Comment/blank lines attach to the preceding entry.
    """
    if not front_block:
        return []
    lines = front_block.splitlines(keepends=True)[1:-1]
    entries: list[list[str]] = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        is_key = (
            stripped
            and not stripped[0].isspace()
            and not stripped.startswith(("-", "#"))
            and ":" in stripped
        )
        if is_key:
            entries.append([stripped.partition(":")[0].strip(), line])
        elif entries:
            entries[-1][1] += line
        else:
            entries.append(["", line])
    out = []
    for key, raw in entries:
        if not raw.endswith("\n"):
            raw += "\n"
        out.append((key, raw))
    return out


def _entry_value(raw: str) -> str:
    """Comparable value of a raw entry (key stripped, whitespace normalized)."""
    first, _, rest = raw.partition("\n")
    value = first.partition(":")[2].strip().strip('"').strip("'")
    tail = [line.strip() for line in rest.splitlines() if line.strip()]
    return "\n".join([value, *tail]).strip()


def _merge_front(primary: dict, others: list[dict]) -> tuple[str, list[tuple[str, str]]]:
    """Combine frontmatter of every copy into the primary's block.

    Keys only another copy carries (``participants``, ``meeting_link``,
    ``source``, a legacy ``fireflies_id``/``date`` …) are appended in the
    order first seen. When a copy holds a different value for a key the
    primary already has, that value cannot share the key, so it is
    returned as ``(rel, raw lines)`` for the body's merged-metadata
    section. Per-capture bookkeeping keys are not carried over.
    """
    merged = _front_entries(primary["front_block"])
    have: dict[str, set[str]] = {}
    for key, raw in merged:
        have.setdefault(key, set()).add(_entry_value(raw))
    leftovers: list[tuple[str, str]] = []
    for member in others:
        extra = ""
        for key, raw in _front_entries(member["front_block"]):
            if not key or key in _BOOKKEEPING_KEYS:
                continue
            value = _entry_value(raw)
            if key not in have:
                merged.append((key, raw))
                have[key] = {value}
            elif value not in have[key]:
                have[key].add(value)
                extra += raw
        if extra:
            leftovers.append((member["rel"], extra))
    if not merged:
        return "", leftovers
    return "---\n" + "".join(raw for _, raw in merged) + "---\n", leftovers


def _redate_front(front_block: str, date: str, start: datetime) -> str:
    """Update date fields while retaining the raw text of other entries."""
    entries = _front_entries(front_block)
    date_keys = {"date", "created", "meeting_date"}
    additions = {}
    if not any(key in date_keys for key, _ in entries):
        additions["date"] = date
    if not any(key == "started_at" for key, _ in entries):
        additions["started_at"] = start.isoformat()
    lines = []
    usable_start = meeting_start(parse_frontmatter(front_block).get("started_at"))
    for key, raw in entries:
        if key in date_keys or (key == "started_at" and usable_start is None):
            value = start.isoformat() if key == "started_at" else date
            first, _, continuation = raw.partition("\n")
            _, comment, tail = first.partition(" #")
            raw = f"{key}: {quote(value)}{comment}{tail}\n{continuation}"
        lines.append(raw)
    lines.extend(f"{key}: {quote(value)}\n" for key, value in additions.items())
    return "---\n" + "".join(lines) + "---\n"


def _norm_body(body: str) -> str:
    """Duplicate key for a body: exact text, newline style normalized only.

    CRLF/CR become LF and the blank lines that surround the body (fence
    padding the merge itself adds) are ignored. Every other character,
    including trailing spaces that form a Markdown hard line break, is
    significant, so bodies that differ in any other byte are both kept.
    """
    return body.replace("\r\n", "\n").replace("\r", "\n").strip("\n")


def _noext(rel: str) -> str:
    return rel[:-3] if rel.lower().endswith(".md") else rel


def _account_dirs(vault, accounts: list[str] | None, parent: str = FIREFLIES_ROOT) -> list[str]:
    """Account folders to migrate: direct, non-symlink children of the root.

    ``--account`` values must be account slugs (``ACCOUNT_RE``); anything
    else (``../Manual``, ``a/b``) is rejected so a migration can never
    reach outside ``Sources/Transcripts/Fireflies/``.
    """
    if accounts:
        for account in accounts:
            if not isinstance(account, str) or not ACCOUNT_RE.fullmatch(account):
                raise LexiconError(
                    "invalid_account",
                    f"--account must match {ACCOUNT_RE.pattern}: {account!r}",
                )
    base = vault.root.resolve() / parent
    if not base.is_dir() or base.resolve() != base:
        return []
    root = base.resolve()

    def ok(path: Path) -> bool:
        return (
            not path.is_symlink()
            and path.is_dir()
            and path.resolve().parent == root
        )

    if accounts:
        names = list(dict.fromkeys(accounts))
    else:
        names = sorted(
            p.name for p in base.iterdir() if not p.name.startswith(".") and p.name != "archive"
        )
    return [f"{parent}/{name}" for name in names if name != "archive" and ok(base / name)]


def _vault_notes(vault) -> list[str]:
    """Every Markdown file in the vault outside dot-directories."""
    root = vault.root
    out = []
    for path in sorted(root.rglob("*.md"), key=lambda p: p.as_posix()):
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts[:-1]):
            continue
        if not path.is_symlink() and path.is_file():
            out.append(rel.as_posix())
    return out


# ---------------------------------------------------------------------------
# planning
# ---------------------------------------------------------------------------


def _member(dir_rel: str, path: Path, base: Path) -> dict:
    relative = path.relative_to(base)
    rel = f"{dir_rel}/{relative.as_posix()}"
    parts = relative.parts[2:] if meeting_archive.archive_path(relative.parts) else relative.parts
    inner = "/".join(parts)
    text = path.read_text(encoding="utf-8")
    front = parse_frontmatter(text)
    stem = path.name[:-3]
    joined = _noext(inner)  # nested names rejoin their "/"-split title
    fid = front_id(front)
    parsed = LEGACY_NAME_RE.match(joined)
    nid = parsed.group(3) if parsed else None
    nested = "/" in inner
    if fid is not None and nid is not None and nid not in (fid, safe_id(fid)):
        # The trailing segment may just be part of a title; only a real
        # conflict when the name does not encode the frontmatter ID at all.
        if name_id(stem, fid) is None and name_id(joined, fid) is None:
            return {"rel": rel, "conflict": f"frontmatter id {fid!r} != name id {nid!r}"}
    ident = fid or nid
    if ident is None:
        return {"rel": rel, "conflict": "no Fireflies ID in frontmatter or name"}
    date = meeting_date(front) or (parsed.group(1) if parsed else None)
    title = front.get("title") if isinstance(front.get("title"), str) else None
    if title is None and parsed:
        title = parsed.group(2)
    revision = front.get("revision")
    if not isinstance(revision, int):
        revision = revision_of(stem)
    front_block, body = _split_front(text)
    return {
        "rel": rel,
        "id": ident,
        "text": text,
        "front_block": front_block,
        "body": body,
        "nested": nested,
        "revision": max(revision, revision_of(stem)),
        "date": date,
        "name_date": parsed.group(1) if parsed else None,
        "date_fields": {
            key: normalize_date(front[key])
            for key in ("date", "created", "meeting_date") if key in front
        },
        "start": _start(front),
        "has_started_at": meeting_start(front.get("started_at")) is not None,
        "title": title,
        "captured": front.get("captured") or "",
    }


def _needs_date(member: dict, date: str) -> bool:
    return (
        (member["name_date"] is not None and member["name_date"] != date)
        or not member["date_fields"]
        or any(value != date for value in member["date_fields"].values())
    )


def _choose_target(
    members: list[dict], dir_rel: str, local_date: str | None, cutoff: date
) -> tuple[str | None, str | None]:
    """Return (target rel, conflict reason)."""
    primary = _primary(members)
    date = local_date or primary["date"] or next((m["date"] for m in members if m["date"]), None)
    title = primary["title"]
    if title is None:
        title = next((m["title"] for m in members if m["title"] is not None), None)
    if date is None or title is None:
        return None, "missing meeting date or title in frontmatter"
    try:
        destination = meeting_archive.destination(dir_rel, date, cutoff)
        return f"{destination}/{canonical_filename(date, title, primary['id'])}", None
    except ValueError:
        return None, f"invalid meeting date: {date!r}"
    except LexiconError as exc:
        return None, exc.message


def _primary(members: list[dict]) -> dict:
    return sorted(
        members,
        key=lambda m: (m["revision"], m["captured"], len(m["body"]), m["rel"]),
    )[-1]


def _retention_candidates(vault, dirs, cutoff, conflicts, *, repair_names):
    """Move independent meeting notes and transcripts without merging their bodies."""
    for directory in dirs:
        base = vault.resolve_path(directory)
        if repair_names and directory.startswith("Sources/Meetings/"):
            paths = iter_notes(base)
        else:
            paths = (
                path for folder in meeting_archive.retention_dirs(base)
                for path in sorted(folder.glob("*.md"))
                if path.is_file() and not path.is_symlink() and path.name.lower() != "readme.md"
            )
        for path in paths:
            relative = path.relative_to(base)
            if any(part.startswith(".") for part in relative.parts):
                continue
            parts = relative.parts
            if meeting_archive.archive_path(parts):
                parts = parts[2:]
            nested = len(parts) > 1
            repair = repair_names and nested and directory.startswith("Sources/Meetings/")
            if nested and not repair:
                continue
            rel = f"{directory}/{relative.as_posix()}"
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                conflicts.append({"path": rel, "reason": f"unreadable: {exc}"})
                continue
            front = parse_frontmatter(text)
            start = _start(front)
            date = start.astimezone(PACIFIC).date().isoformat() if start else meeting_date(front)
            date = date or normalize_date(parts[0][:10])
            ident = front_id(front)
            if not date or (repair and not ident):
                if repair:
                    conflicts.append({"path": rel, "reason": "nested meeting lacks a date or Fireflies ID"})
                continue
            try:
                dest = meeting_archive.destination(directory, date, cutoff)
                title = front.get("title")
                if not isinstance(title, str):
                    title = "/".join(parts)[11:-3]
                name = canonical_filename(date, title, ident) if repair else path.name
            except (ValueError, LexiconError) as exc:
                conflicts.append({"path": rel, "reason": str(exc)})
                continue
            target = f"{dest}/{name}"
            if rel != target:
                yield directory, [{
                    "rel": rel, "id": ident, "nested": repair, "move_only": True,
                }], target


def _start(front: dict) -> datetime | None:
    return next(
        (start for key in ("started_at", "timestamp", "date", "created", "meeting_date")
         if (start := meeting_start(front.get(key))) is not None),
        None,
    )


def _safe_targets(vault, pending, conflicts):
    counts: dict[str, int] = {}
    for _, _, target in pending:
        key = target.casefold()
        counts[key] = counts.get(key, 0) + 1
    for directory, members, target in pending:
        path = vault.root / target
        if (counts[target.casefold()] > 1 or path.is_symlink()
                or path.resolve().parent != path.parent
                or (path.exists() and target not in {m["rel"] for m in members})):
            conflicts.append({"path": target, "reason": "target exists or collides"})
        else:
            yield directory, members, target


def plan(
    vault,
    accounts: list[str] | None = None,
    *,
    lookup_dates: Callable[[str, list[str]], dict[str, datetime]] | None = None,
    archive_only: bool = False,
) -> dict:
    """Plan meeting and transcript retention, with optional canonical name repair."""
    groups_out: list[dict] = []
    conflicts: list[dict] = []
    pending: list[tuple[str, list[dict], str]] = []
    dates: dict[str, tuple[str, datetime]] = {}
    undated: list[str] = []
    dirs = _account_dirs(vault, accounts)
    other_dirs = _account_dirs(vault, accounts, "Sources/Meetings")
    for origin in _account_dirs(vault, None, "Sources/Transcripts"):
        if origin == FIREFLIES_ROOT:
            continue
        other_dirs.extend(_account_dirs(vault, accounts, origin))
        if accounts is None:
            other_dirs.append(origin)  # Includes shared, unscoped HiDock notes.
    cutoff = meeting_archive.retention_cutoff()
    for dir_rel in ([] if archive_only else dirs):
        base = vault.resolve_path(dir_rel)
        by_id: dict[str, list[dict]] = {}
        for path in iter_notes(base):
            if any(part.startswith(".") for part in path.relative_to(base).parts):
                continue
            try:
                member = _member(dir_rel, path, base)
            except (OSError, UnicodeDecodeError) as exc:
                conflicts.append({"path": f"{dir_rel}/{path.relative_to(base).as_posix()}",
                                  "reason": f"unreadable: {exc}"})
                continue
            if "conflict" in member:
                # A top-level note without any Fireflies ID is out of scope
                # (left alone, not reported); nested ones and ID mismatches
                # need a human decision.
                top_level_no_id = "no Fireflies ID" in member["conflict"] and (
                    "/" not in member["rel"][len(dir_rel) + 1 :]
                )
                if not top_level_no_id:
                    conflicts.append({"path": member["rel"], "reason": member["conflict"]})
                continue
            by_id.setdefault(member["id"], []).append(member)
        missing = [
            ident for ident, members in by_id.items() if not any(m["start"] for m in members)
        ]
        starts = lookup_dates(dir_rel.rsplit("/", 1)[-1], missing) if lookup_dates and missing else {}
        for ident, members in sorted(by_id.items()):
            primary = _primary(members)
            start = starts.get(ident) or primary["start"] or next(
                (m["start"] for m in members if m["start"]), None
            )
            local_date = start.astimezone(PACIFIC).date().isoformat() if start else None
            if start is None:
                undated.extend(m["rel"] for m in members)
            needs_date = local_date is not None and any(
                _needs_date(m, local_date)
                for m in members
            )
            # A start fetched from the API must be persisted even when the
            # local date is already right, or every later lookup repeats it.
            if starts.get(ident) is not None and not any(m["has_started_at"] for m in members):
                needs_date = True
            target, reason = _choose_target(members, dir_rel, local_date, cutoff)
            if target is None:
                conflicts.append(
                    {"path": ", ".join(m["rel"] for m in members), "id": ident,
                     "reason": reason}
                )
                continue
            if len(members) == 1 and members[0]["rel"] == target and not needs_date:
                continue
            if start is not None and local_date is not None:
                dates[target] = (local_date, start)
            pending.append((dir_rel, members, target))

    pending.extend(_retention_candidates(
        vault, other_dirs + (dirs if archive_only else []), cutoff, conflicts,
        repair_names=not archive_only,
    ))
    pending = list(_safe_targets(vault, pending, conflicts))

    # Link repair runs over every note (members included) before merging,
    # so merged bodies carry repaired links too. A bare link that several
    # notes could answer cannot be repaired safely; moving any old file it
    # might mean would leave it broken or pointing at an unrelated note,
    # so those groups are blocked as conflicts and the scan repeats.
    all_notes = _vault_notes(vault) if pending else []
    note_paths = set(all_notes)
    while True:
        moves = {
            m["rel"]: target
            for _, members, target in pending
            for m in members
            if m["rel"] != target
        }
        stem_owners: dict[str, set[str]] = {}
        for rel in [r for r in all_notes if r not in moves] + list(moves):
            stem_owners.setdefault(Path(rel).stem.lower(), set()).add(rel)
        repaired: dict[str, str] = {}
        link_updates: list[dict] = []
        ambiguous: list[dict] = []
        if moves:
            wikilinks = _link_resolver(moves, stem_owners)
            for rel in all_notes:
                try:
                    text = vault.resolve_path(rel).read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                new_text, count, amb = wikilinks(text, rel, note_paths)
                new_text, markdown_count = _repair_markdown(new_text, rel, moves, note_paths)
                count += markdown_count
                for item in amb:
                    ambiguous.append({"path": rel, "link": item})
                if count:
                    repaired[rel] = new_text
                    link_updates.append({"path": rel, "links": count})
        blocked = _blocked_by_ambiguity(pending, moves, ambiguous)
        if not blocked:
            break
        for index in sorted(blocked, reverse=True):
            dir_rel, members, target = pending.pop(index)
            links = blocked[index]
            conflicts.append(
                {"path": ", ".join(m["rel"] for m in members),
                 "id": members[0]["id"],
                 "reason": "ambiguous link(s) "
                 + ", ".join(f"[[{a['link']}]] in {a['path']}" for a in links)
                 + " may mean this note; make the link a full path first"}
            )

    for dir_rel, members, target in pending:
        archived = [
            m["rel"] for m in members
            if meeting_archive.archive_path(Path(target).relative_to(dir_rel).parts)
            and not meeting_archive.archive_path(Path(m["rel"]).relative_to(dir_rel).parts)
        ]
        flattened = [m["rel"] for m in members if m["nested"]]
        if members[0].get("move_only"):
            member = members[0]
            source = member["rel"]
            content = repaired.get(source)
            if content is None:
                content = vault.resolve_path(source).read_text(encoding="utf-8")
            groups_out.append({
                "action": "flatten" if flattened else "archive",
                "account": dir_rel.rsplit("/", 1)[-1],
                "directory": dir_rel,
                "id": member["id"], "target": target, "sources": [source],
                "archived": archived, "flattened": flattened, "redated": [],
                "duplicates": 0, "distinct_content_from": [],
                "content": content, "rewrite_target": True,
            })
            continue
        for m in members:
            if m["rel"] in repaired:
                m["text"] = repaired[m["rel"]]
                m["front_block"], m["body"] = _split_front(m["text"])
        primary = _primary(members)
        others = sorted(
            (m for m in members if m is not primary),
            key=lambda m: (m["revision"], m["rel"]),
        )
        distinct: list[str] = []
        seen = {_norm_body(primary["body"])}
        body = primary["body"]
        for m in others:
            key = _norm_body(m["body"])
            if key in seen or not key.strip():
                continue
            seen.add(key)
            distinct.append(m["rel"])
            body = body.rstrip("\n") + f"\n\n{MERGE_MARKER} {m['rel']}\n\n" + m["body"].strip("\n") + "\n"
        front_block, leftovers = _merge_front(primary, others)
        for rel, raw in leftovers:
            body = (
                body.rstrip("\n")
                + f"\n\n{MERGE_METADATA_MARKER} {rel}\n\n```yaml\n{raw}```\n"
            )
        date_entry = dates.get(target)
        redated = []
        if date_entry is not None:
            local_date, start = date_entry
            redated = [
                m["rel"] for m in members if _needs_date(m, local_date)
            ]
            front_block = _redate_front(front_block, local_date, start)
        if front_block and moves:
            front_block = _drop_self_previous(
                front_block, {m["rel"] for m in members} | {target}
            )
        if front_block and not primary["front_block"] and not body.startswith("\n"):
            body = "\n" + body
        content = front_block + body if front_block else body
        target_member = next((m for m in members if m["rel"] == target), None)
        sources = [m["rel"] for m in members if m["rel"] != target]
        rewrite = target_member is None or target_member["text"] != content
        if not sources and not rewrite:
            continue
        if len(members) == 1:
            if not sources:
                action = "update"
            else:
                action = "flatten" if flattened else "rename"
                if not flattened and Path(sources[0]).name == Path(target).name:
                    action = "archive"
        else:
            action = "merge"
        groups_out.append(
            {
                "action": action,
                "account": dir_rel.rsplit("/", 1)[-1],
                "directory": dir_rel,
                "archived": archived,
                "flattened": flattened,
                "id": primary["id"],
                "target": target,
                "sources": sources,
                "redated": redated,
                "duplicates": len(members) - 1,
                "distinct_content_from": distinct,
                "content": content,
                "rewrite_target": rewrite,
            }
        )

    summary = {
        "redated": sum(len(g["redated"]) for g in groups_out),
        "missing_start": len(undated),
        "renamed": sum(1 for g in groups_out if g["action"] == "rename"),
        "flattened": sum(len(g["flattened"]) for g in groups_out),
        "archived": sum(len(g["archived"]) for g in groups_out),
        "merged_groups": sum(1 for g in groups_out if g["action"] == "merge"),
        "duplicates_removed": sum(g["duplicates"] for g in groups_out),
        "distinct_merged": sum(len(g["distinct_content_from"]) for g in groups_out),
        "link_files": len(link_updates),
        "links": sum(u["links"] for u in link_updates),
        "conflicts": len(conflicts),
        "ambiguous_links": len(ambiguous),
    }
    return {
        "accounts": [d.rsplit("/", 1)[-1] for d in dirs],
        "groups": groups_out,
        "link_updates": link_updates,
        "repaired": repaired,
        "conflicts": conflicts,
        "ambiguous_links": ambiguous,
        "missing_start": undated,
        "summary": summary,
    }


def _blocked_by_ambiguity(
    pending: list[tuple[str, list[dict], str]],
    moves: dict[str, str],
    ambiguous: list[dict],
) -> dict[int, list[dict]]:
    """Pending group index -> ambiguous links that may mean one of its moved files."""
    blocked: dict[int, list[dict]] = {}
    for item in ambiguous:
        key = _noext(item["link"].strip()).lower().lstrip("/")
        for index, (_, members, target) in enumerate(pending):
            if any(
                m["rel"] in moves and _matches_partial_path(m["rel"], key)
                for m in members
            ):
                blocked.setdefault(index, []).append(item)
    return blocked


def _drop_self_previous(front_block: str, rels: set[str]) -> str:
    """Drop a ``previous:`` link that points at a consolidated copy.

    After consolidation the earlier revision no longer exists on its own
    (its link was repaired to the target itself), so the link is removed.
    """
    names = {Path(r).stem.lower() for r in rels} | {_noext(r).lower() for r in rels}
    out = []
    for line in front_block.splitlines(keepends=True):
        if line.startswith("previous:"):
            match = re.search(r"\[\[([^\]|#]+)", line)
            if match and _noext(match.group(1).strip()).lower() in names:
                continue
        out.append(line)
    return "".join(out)


# ---------------------------------------------------------------------------
# link repair
# ---------------------------------------------------------------------------


def _matches_partial_path(rel: str, key: str) -> bool:
    path = _noext(rel).lower()
    return path == key or path.endswith("/" + key)


def repair_links(
    text: str, moves: dict[str, str], stem_owners: dict[str, set[str]]
) -> tuple[str, int, list[str]]:
    """Rewrite wikilinks/embeds that resolve to a moved file.

    A link matches by vault path (with or without ``.md``), by a trailing
    path suffix, or by bare file name when exactly one vault note carries
    that name. Headings (``#…``), block refs (``#^…``), aliases (``|…``),
    table-escaped pipes (``\\|``), and the ``!`` embed marker are kept.
    Returns (new_text, rewritten_count, ambiguous_links).
    """
    return _link_resolver(moves, stem_owners)(text)


def link_repairs(vault, moves: dict[str, str]) -> tuple[dict[str, str], list[dict]]:
    """Repaired text of every vault note linking to a moved file.

    Returns ``({rel: new_text}, ambiguous)``: wikilinks, embeds, and
    vault-local Markdown links resolving to a key of ``moves`` are
    rewritten to its value; ``ambiguous`` lists ``{"path", "link"}`` for
    bare links that several notes could answer (left unchanged).
    """
    all_notes = _vault_notes(vault)
    note_paths = set(all_notes)
    stem_owners: dict[str, set[str]] = {}
    for rel in [r for r in all_notes if r not in moves] + list(moves):
        stem_owners.setdefault(Path(rel).stem.lower(), set()).add(rel)
    wikilinks = _link_resolver(moves, stem_owners)
    repaired: dict[str, str] = {}
    ambiguous: list[dict] = []
    for rel in all_notes:
        try:
            text = vault.resolve_path(rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        new_text, count, amb = wikilinks(text, rel, note_paths)
        new_text, markdown_count = _repair_markdown(new_text, rel, moves, note_paths)
        ambiguous.extend({"path": rel, "link": item} for item in amb)
        if count + markdown_count:
            repaired[rel] = new_text
    return repaired, ambiguous


def _link_resolver(moves, stem_owners):
    by_path = {_noext(old).lower(): new for old, new in moves.items()}
    by_stem: dict[str, list[str]] = {}
    for old in moves:
        by_stem.setdefault(Path(old).stem.lower(), []).append(old)

    def repair(text, source=None, note_paths=None):
        return _repair_wikilinks(text, moves, stem_owners, by_path, by_stem, source, note_paths)

    return repair


def _repair_wikilinks(text, moves, stem_owners, by_path, by_stem, source, note_paths):
    count = 0
    ambiguous: list[str] = []

    def resolve(target: str) -> str | None:
        key = _noext(target.strip()).lower().lstrip("/")
        if not key:
            return None
        if key in by_path:
            return by_path[key]
        if "/" in key:
            owners = stem_owners.get(key.rsplit("/", 1)[-1], set())
            hits = [old for old in owners if _matches_partial_path(old, key)]
            moved = [old for old in hits if old in moves]
            if len(hits) == 1 and moved:
                return moves[moved[0]]
            if moved:
                ambiguous.append(target)
            return None
        olds = by_stem.get(key)
        if not olds:
            return None
        owners = stem_owners.get(key, set())
        if len(olds) == 1 and len(owners) <= 1:
            return moves[olds[0]]
        if any(Path(moves[old]).stem.lower() != key for old in olds):
            ambiguous.append(target)
        return None

    def replace(match: re.Match) -> str:
        nonlocal count
        bang, inner = match.group(1), match.group(2)
        target_part, sep, alias = inner.partition("|")
        escaped = target_part.endswith("\\")
        if escaped:
            target_part = target_part[:-1]
        candidates = [(target_part, "")]
        if "#" in target_part:
            head, _, tail = target_part.partition("#")
            candidates.append((head, "#" + tail))
        for target, suffix in candidates:
            raw = target.strip()
            if source and raw.startswith(("./", "../")):
                replacement = _relative_target(raw, source, moves, note_paths)
                if replacement is None:
                    continue
            else:
                new = resolve(target)
                if new is None:
                    continue
                if "/" in raw:
                    replacement = new if raw.lower().endswith(".md") else _noext(new)
                else:
                    name = Path(new).name
                    replacement = name if raw.lower().endswith(".md") else name[:-3]
            if replacement == raw:
                return match.group(0)
            count += 1
            rebuilt = replacement + suffix + ("\\" if escaped else "")
            return f"{bang}[[{rebuilt}{sep}{alias}]]"
        return match.group(0)

    new_text = _WIKILINK_RE.sub(replace, text)
    return new_text, count, ambiguous


def _relative_target(path, source, moves, note_paths):
    old_parent = posixpath.dirname(source)
    new_parent = posixpath.dirname(moves.get(source, source))
    absolute = path.startswith("/")
    old_target = (
        path[1:] if absolute else posixpath.normpath(posixpath.join(old_parent, path))
    )
    extensionless = old_target not in note_paths and old_target + ".md" in note_paths
    if extensionless:
        old_target += ".md"
    if old_target not in note_paths:
        return None
    if old_target not in moves and old_parent == new_parent:
        return None
    target = moves.get(old_target, old_target)
    if extensionless:
        target = _noext(target)
    if absolute:
        return "/" + target
    relative = posixpath.relpath(target, new_parent or ".")
    if path.startswith(("./", "../")) and not relative.startswith("../"):
        return "./" + relative
    return relative


def _repair_markdown(text, source, moves, note_paths):
    """Keep vault-local Markdown URLs relative to the note's new location."""
    count = 0

    def replace(match):
        nonlocal count
        original = match[2]
        angled = original.startswith("<")
        raw = original[1:-1] if angled else original
        try:
            url = urlsplit(raw)
        except ValueError:
            return match[0]
        if url.scheme or url.netloc or not url.path:
            return match[0]
        path = unquote(url.path)
        replacement = _relative_target(path, source, moves, note_paths)
        if replacement is None or replacement == path:
            return match[0]
        encoded = url_quote(replacement, safe="/:-._~")
        suffix = raw[len(url.path):]
        count += 1
        return match[1] + (f"<{encoded}{suffix}>" if angled else encoded + suffix)

    return _MARKDOWN_LINK_RE.sub(replace, text), count


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------


def apply(
    vault,
    accounts: list[str] | None = None,
    *,
    skip_conflicts: bool = False,
    lookup_dates: Callable[[str, list[str]], dict[str, datetime]] | None = None,
    archive_only: bool = False,
) -> dict:
    """Re-plan under the write lock and apply through one engine session."""
    with vault_lock(vault):
        result = plan(vault, accounts, lookup_dates=lookup_dates, archive_only=archive_only)
        if result["conflicts"] and not skip_conflicts:
            raise LexiconError(
                "migration_conflicts",
                f"{len(result['conflicts'])} conflict(s) need review; resolve them "
                "or rerun with --apply --skip-conflicts to migrate the rest.",
            )
        if not result["groups"]:
            result["applied"] = False
            result["sync"] = None
            return result
        member_rels = {
            rel for g in result["groups"] for rel in [g["target"], *g["sources"]]
        }
        writes = [
            (g["target"], g["content"])
            for g in result["groups"]
            if g["rewrite_target"] or g["sources"]
        ] + [
            (rel, text)
            for rel, text in result["repaired"].items()
            if rel not in member_rels
        ]
        targets = {
            source: g["target"] for g in result["groups"] for source in g["sources"]
        }
        deletes = list(targets)
        with write_session(vault, "archive and migrate meeting notes") as session:
            # Every replacement and link repair is persisted before any old
            # source is removed; on any failure the files touched so far are
            # restored, so no transcript is ever lost.
            backups: dict[str, bytes | None] = {}
            try:
                for rel, text in writes:
                    path = vault.resolve_path(rel)
                    backups.setdefault(rel, path.read_bytes() if path.is_file() else None)
                    session.write_text(rel, text)
                for rel in deletes:
                    path = vault.resolve_path(rel)
                    if _same_file(path, vault.resolve_path(targets[rel])):
                        continue  # case-only rename on a case-insensitive FS
                    backups.setdefault(rel, path.read_bytes())
                    session.delete(rel)
                _prune_empty_dirs(vault, deletes, {g["directory"] for g in result["groups"]})
            except BaseException:
                _restore(vault, backups)
                raise
        assert session.result is not None
        result["applied"] = True
        result["sync"] = session.result["sync"]
        result["index"] = session.result["index"]
        return result


def _same_file(a: Path, b: Path) -> bool:
    try:
        return a.exists() and b.exists() and a.samefile(b)
    except OSError:
        return False


def _restore(vault, backups: dict[str, bytes | None]) -> None:
    """Best-effort rollback of a failed apply to the pre-apply bytes."""
    for rel, data in reversed(list(backups.items())):
        path = vault.resolve_path(rel)
        try:
            if data is None:
                if path.is_file():
                    path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        except OSError:
            continue


def _prune_empty_dirs(vault, deleted: list[str], roots: set[str]) -> None:
    boundaries = {vault.resolve_path(root) for root in roots}
    for rel in deleted:
        path = vault.resolve_path(rel).parent
        while path not in boundaries and path.is_dir() and not any(path.iterdir()):
            path.rmdir()
            path = path.parent


def render(result: dict) -> str:
    """Human-readable preview/apply report."""
    applied = result.get("applied")
    lines = [
        "Fireflies name migration "
        + ("(applied through the engine)" if applied else "(preview; no changes written)")
    ]
    lines.append("accounts: " + (", ".join(result["accounts"]) or "(none)"))
    for g in result["groups"]:
        if g["action"] == "merge":
            note = " (distinct content kept from: " + ", ".join(
                g["distinct_content_from"]) + ")" if g["distinct_content_from"] else ""
            srcs = ", ".join(g["sources"]) or "(target already canonical)"
            lines.append(f"  merge    {srcs} -> {g['target']}{note}")
        elif g["action"] == "update":
            lines.append(f"  update   {g['target']}")
        else:
            lines.append(f"  {g['action']:<8} {g['sources'][0]} -> {g['target']}")
    for u in result["link_updates"]:
        lines.append(f"  links    {u['path']} ({u['links']} link(s))")
    for c in result["conflicts"]:
        lines.append(f"  conflict {c['path']}: {c['reason']}")
    for a in result["ambiguous_links"]:
        lines.append(f"  ambiguous link [[{a['link']}]] in {a['path']} (left unchanged)")
    s = result["summary"]
    lines.append(
        "summary: "
        f"redated={s['redated']} missing_start={s['missing_start']} "
        f"renamed={s['renamed']} flattened={s['flattened']} "
        f"merged_groups={s['merged_groups']} duplicates_removed={s['duplicates_removed']} "
        f"distinct_merged={s['distinct_merged']} link_files={s['link_files']} "
        f"links={s['links']} conflicts={s['conflicts']} "
        f"ambiguous_links={s['ambiguous_links']} archived={s['archived']}"
    )
    if applied:
        sync = result.get("sync") or {}
        lines.append(f"sync: {sync.get('status')} commit={sync.get('commit')}")
    elif result["groups"]:
        lines.append("Rerun with --apply to write these changes through the engine.")
    else:
        lines.append("Nothing to migrate.")
    return "\n".join(lines)


def public(result: dict) -> dict:
    """JSON-safe result without file contents."""
    out = {k: v for k, v in result.items() if k != "repaired"}
    out["groups"] = [
        {k: v for k, v in g.items() if k != "content"} for g in result["groups"]
    ]
    return out
