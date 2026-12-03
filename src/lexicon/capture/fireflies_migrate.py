"""Engine-owned migration of historical Fireflies transcript paths.

Scope (per account folder under ``Sources/Transcripts/Fireflies/``):

* bare-ID files (``<id>.md``, ``<id>.r<n>.md``) are renamed to
  ``YYYY-MM-DD_<Title>_<id>.md`` from their frontmatter date and title;
* nested files created by ``/`` in titles are flattened to that name;
* several files holding the same Fireflies ID are consolidated into one,
  dropping bodies whose text is identical (newline style aside) and
  appending distinct bodies so no content is lost;
* wikilinks and embeds pointing at a moved file are rewritten with their
  headings, block references, and aliases intact.

A healthy top-level note keeps its title spelling. When a meeting start
is available, the filename prefix and frontmatter dates are synchronized
to the vault calendar.

:func:`plan` is read-only. :func:`apply` re-plans under the vault write
lock and writes through one engine write session (commit, sync, index).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from lexicon.capture.fireflies_names import (
    LEGACY_NAME_RE,
    canonical_filename,
    front_id,
    iter_notes,
    meeting_date,
    meeting_start,
    name_id,
    normalize_date,
    revision_of,
    strip_revision,
)
from lexicon.capture.formats import ACCOUNT_RE
from lexicon.capture.store import parse_frontmatter, quote, safe_id, transcript_dir
from lexicon.errors import LexiconError
from lexicon.writes import vault_lock, write_session

FIREFLIES_ROOT = transcript_dir("fireflies")
MERGE_MARKER = "## Merged copy:"
MERGE_METADATA_MARKER = "## Merged metadata:"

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


def _account_dirs(vault, accounts: list[str] | None) -> list[str]:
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
    base = vault.root.resolve() / FIREFLIES_ROOT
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
            p.name for p in base.iterdir() if not p.name.startswith(".")
        )
    return [f"{FIREFLIES_ROOT}/{name}" for name in names if ok(base / name)]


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
    inner = path.relative_to(base).as_posix()
    rel = f"{dir_rel}/{inner}"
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
    bare = not nested and strip_revision(stem) in (ident, safe_id(ident))
    healthy = (
        not nested
        and revision_of(stem) == 1
        and LEGACY_NAME_RE.match(stem) is not None
        and name_id(stem, ident) is not None
    )
    date = meeting_date(front) or (parsed.group(1) if parsed else None)
    title = front.get("title") if isinstance(front.get("title"), str) else None
    if not title and parsed:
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
        "bare": bare,
        "healthy": healthy,
        "revision": max(revision, revision_of(stem)),
        "name_revision": revision_of(stem),
        "date": date,
        "name_date": parsed.group(1) if parsed else None,
        "date_fields": {
            key: normalize_date(front[key])
            for key in ("date", "created", "meeting_date") if key in front
        },
        "start": next(
            (start for key in ("started_at", "timestamp", "date", "created", "meeting_date")
             if (start := meeting_start(front.get(key))) is not None),
            None,
        ),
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
    members: list[dict], dir_rel: str, local_date: str | None
) -> tuple[str | None, str | None]:
    """Return (target rel, conflict reason)."""
    healthy = [m for m in members if m["healthy"]]
    primary = _primary(members)
    date = local_date or primary["date"] or next((m["date"] for m in members if m["date"]), None)
    title = primary["title"] or next((m["title"] for m in members if m["title"]), None)
    canonical = None
    if date and title:
        canonical = f"{dir_rel}/{canonical_filename(date, title, primary['id'])}"
    if local_date and healthy:
        # Keep existing title spelling and prefer a path already on the right day.
        original = min(healthy, key=lambda m: (m["name_date"] != local_date, m["rel"]))
        return f"{dir_rel}/{local_date}{Path(original['rel']).name[10:]}", None
    if canonical and any(m["rel"] == canonical for m in members):
        return canonical, None
    if healthy:
        return sorted(m["rel"] for m in healthy)[0], None
    if canonical is None:
        return None, "missing meeting date or title in frontmatter"
    return canonical, None


def _primary(members: list[dict]) -> dict:
    return sorted(
        members,
        key=lambda m: (m["revision"], m["captured"], len(m["body"]), m["rel"]),
    )[-1]


def plan(
    vault,
    accounts: list[str] | None = None,
    *,
    lookup_dates: Callable[[str, list[str]], dict[str, datetime]] | None = None,
) -> dict:
    """Read-only migration plan for the Fireflies account folders."""
    groups_out: list[dict] = []
    conflicts: list[dict] = []
    pending: list[tuple[str, list[dict], str]] = []
    dates: dict[str, tuple[str, datetime]] = {}
    undated: list[str] = []
    dirs = _account_dirs(vault, accounts)
    for dir_rel in dirs:
        base = vault.resolve_path(dir_rel)
        by_id: dict[str, list[dict]] = {}
        for path in iter_notes(base):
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
            local_date = start.astimezone(vault.config.timezone).date().isoformat() if start else None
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
            if len(members) == 1:
                only = members[0]
                if not (needs_date or only["bare"] or only["nested"] or only["name_revision"] > 1):
                    continue  # healthy (or out-of-scope) single copy
            target, reason = _choose_target(members, dir_rel, local_date)
            if target is None:
                conflicts.append(
                    {"path": ", ".join(m["rel"] for m in members), "id": ident,
                     "reason": reason}
                )
                continue
            occupied = vault.root / target
            if occupied.is_symlink() or (
                occupied.exists() and target not in {m["rel"] for m in members}
            ):
                conflicts.append(
                    {"path": target, "id": ident,
                     "reason": "target exists and holds a different note"}
                )
                continue
            if start is not None and local_date is not None:
                dates[target] = (local_date, start)
            pending.append((dir_rel, members, target))

    # Link repair runs over every note (members included) before merging,
    # so merged bodies carry repaired links too. A bare link that several
    # notes could answer cannot be repaired safely; moving any old file it
    # might mean would leave it broken or pointing at an unrelated note,
    # so those groups are blocked as conflicts and the scan repeats.
    all_notes = _vault_notes(vault)
    texts: dict[str, str] = {}
    for rel in all_notes:
        try:
            texts[rel] = vault.resolve_path(rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    while True:
        moves = {
            m["rel"]: target
            for _, members, target in pending
            for m in members
            if m["rel"] != target
        }
        member_rels = {m["rel"] for _, members, _ in pending for m in members}
        stem_owners: dict[str, set[str]] = {}
        for rel in [r for r in all_notes if r not in moves] + list(moves):
            stem_owners.setdefault(Path(rel).stem.lower(), set()).add(rel)
        repaired: dict[str, str] = {}
        link_updates: list[dict] = []
        ambiguous: list[dict] = []
        if moves:
            for rel, text in texts.items():
                new_text, count, amb = repair_links(text, moves, stem_owners)
                for item in amb:
                    ambiguous.append({"path": rel, "link": item})
                if count:
                    repaired[rel] = new_text
                    if rel not in member_rels:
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
                action = "flatten" if members[0]["nested"] else "rename"
        else:
            action = "merge"
        groups_out.append(
            {
                "action": action,
                "account": dir_rel.rsplit("/", 1)[-1],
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
        "flattened": sum(1 for g in groups_out if g["action"] == "flatten"),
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
    by_path = {_noext(old).lower(): new for old, new in moves.items()}
    by_stem: dict[str, list[str]] = {}
    for old, new in moves.items():
        by_stem.setdefault(Path(old).stem.lower(), []).append(old)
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
            new = resolve(target)
            if new is None:
                continue
            raw = target.strip()
            if "/" in raw.lstrip("/"):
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


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------


def apply(
    vault,
    accounts: list[str] | None = None,
    *,
    skip_conflicts: bool = False,
    lookup_dates: Callable[[str, list[str]], dict[str, datetime]] | None = None,
) -> dict:
    """Re-plan under the write lock and apply through one engine session."""
    with vault_lock(vault):
        result = plan(vault, accounts, lookup_dates=lookup_dates)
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
        deletes = [source for g in result["groups"] for source in g["sources"]]
        with write_session(vault, "migrate fireflies transcript names") as session:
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
                    if any(_same_file(path, vault.resolve_path(t)) for t, _ in writes):
                        continue  # case-only rename on a case-insensitive FS
                    backups.setdefault(rel, path.read_bytes())
                    session.delete(rel)
            except BaseException:
                _restore(vault, backups)
                raise
            _prune_empty_dirs(vault, result["accounts"])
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


def _prune_empty_dirs(vault, accounts: list[str]) -> None:
    for account in accounts:
        base = vault.resolve_path(f"{FIREFLIES_ROOT}/{account}")
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if not path.is_symlink() and path.is_dir() and not any(path.iterdir()):
                path.rmdir()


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
        f"ambiguous_links={s['ambiguous_links']}"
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
