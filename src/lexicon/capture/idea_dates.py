"""Repair idea filenames carrying a UTC date or a doubled date prefix.

Before NOT-793, ``lexicon capture --kind idea`` dated the filename from
the UTC capture timestamp and prepended it to the full title slug, so

* an idea captured on the evening of December 8 in Los Angeles was named
  ``2026-12-09-...`` (UTC already read December 9), and
* a title that began with a date produced two prefixes, e.g.
  ``2026-12-09-2026-12-08-arms-lab-prd-v2-....md``.

This migration scans every note under ``Sources/Ideas/`` recursively (all
areas and subfolders) and renames each affected note to one prefix: the
note's correct calendar date in the vault timezone. The date comes from
the note's own capture metadata:

* ``captured`` (the UTC capture instant) and ``created`` (the date capture
  wrote). When ``created`` equals the UTC date of ``captured`` the note
  took the buggy default, so the correct date is ``captured`` in the vault
  timezone. Otherwise ``created`` was an explicit ``--date`` and wins.
* A note with a single prefix is only touched when that prefix is the
  UTC date the bug would have produced and the vault-timezone date
  differs, so explicit dates and hand-named notes stay as they are.
* A doubled prefix without usable ``captured`` metadata uses ``created``,
  or the prefixes when they all agree; otherwise it is reported as an
  ambiguous date and left alone.

A rename keeps the note's bytes, except that a ``created`` value equal to
the wrong UTC date is corrected to the new date (the body and
``content_sha256`` are unchanged). Vault-wide wikilinks, embeds, and
relative Markdown links that point at a renamed note are rewritten with
aliases, heading and block references intact.

Collisions (the target already exists, or two notes want the same target)
and ambiguous dates are reported and never changed. :func:`plan` is
read-only; :func:`apply` re-plans under the vault write lock and writes
through one engine write session, so the normal vault sync commits and
pushes the result. A second run finds nothing to do.
"""

from __future__ import annotations

import re
from datetime import timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from lexicon.capture.fireflies_migrate import (
    _link_resolver,
    _repair_markdown,
    _restore,
    _split_front,
    _vault_notes,
)
from lexicon.capture.store import (
    is_valid_date,
    parse_frontmatter,
    parse_instant,
    split_leading_dates,
)
from lexicon.errors import LexiconError
from lexicon.writes import vault_lock, write_session

IDEAS_ROOT = "Sources/Ideas"

_CREATED_LINE_RE = re.compile(r"^created:[ \t]*(.*?)[ \t]*$")


def resolve_zone(vault, name: str | None = None) -> tzinfo:
    """``name`` (an IANA zone) when given, else the vault timezone."""
    if name is None:
        return vault.config.timezone
    if name == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise LexiconError("invalid_params", f"unknown timezone {name!r}") from exc


def _zone_name(zone: tzinfo) -> str:
    return getattr(zone, "key", None) or str(zone)


def _idea_notes(vault) -> list[str]:
    """Markdown files under ``Sources/Ideas`` (recursive, no symlinks/dot dirs)."""
    base = vault.root.resolve() / IDEAS_ROOT
    if not base.is_dir() or base.resolve() != base:
        return []
    out = []
    for path in sorted(base.rglob("*.md"), key=lambda p: p.as_posix()):
        relative = path.relative_to(base)
        if any(part.startswith(".") for part in relative.parts):
            continue
        if any((base / parent).is_symlink() for parent in relative.parents):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        out.append(f"{IDEAS_ROOT}/{relative.as_posix()}")
    return out


def _clean(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def correct_date(stem: str, front: dict, zone: tzinfo) -> tuple[str | None, str, str | None]:
    """Decide one note's correct date.

    Returns ``(date, source, wrong_created)``: ``date`` is ``None`` when
    the note needs no change; ``source`` names the evidence (or the reason
    the note is ambiguous, with ``date`` ``None``); ``wrong_created`` is the
    ``created`` value to correct, when it carries the UTC error.
    """
    prefixes, _ = split_leading_dates(stem)
    if not prefixes:
        return None, "undated", None
    doubled = len(prefixes) > 1
    created = _clean(front.get("created"))
    if created is not None and not is_valid_date(created):
        created = None
    instant = parse_instant(_clean(front.get("captured")))
    if instant is not None:
        utc_date = instant.astimezone(timezone.utc).date().isoformat()
        local = instant.astimezone(zone).date().isoformat()
        if created is None:
            if prefixes[0] in (utc_date, local):
                return local, "captured", None
            if doubled:
                return None, (
                    "ambiguous: no created date and the prefixes match neither "
                    f"captured UTC ({utc_date}) nor local ({local})"
                ), None
            return None, "unchanged", None
        if created == utc_date:
            wrong = created if created != local else None
            if not doubled and prefixes[0] != utc_date:
                return None, "unchanged", None
            return local, "captured", wrong
        if doubled:
            return created, "created", None
        return None, "unchanged", None
    if not doubled:
        return None, "unchanged", None
    if created is not None:
        return created, "created (no captured timestamp)", None
    if len(set(prefixes)) == 1:
        return prefixes[0], "prefix", None
    return None, "ambiguous: no captured or created date and the prefixes disagree", None


def _new_stem(stem: str, date: str) -> str:
    _, rest = split_leading_dates(stem)
    return f"{date}-{rest}" if rest else date


def _fix_created(text: str, wrong: str, date: str) -> str:
    front, body = _split_front(text)
    if not front:
        return text
    lines = front.splitlines(keepends=True)
    for index, line in enumerate(lines):
        match = _CREATED_LINE_RE.match(line.rstrip("\r\n"))
        if match and match.group(1).strip("\"'") == wrong:
            ending = line[len(line.rstrip("\r\n")):]
            lines[index] = f'created: "{date}"{ending}'
            break
    return "".join(lines) + body


def plan(vault, zone: tzinfo | None = None) -> dict:
    """Read-only migration plan for every idea under ``Sources/Ideas``."""
    zone = zone or vault.config.timezone
    renames: list[dict] = []
    ambiguous_dates: list[dict] = []
    collisions: list[dict] = []
    texts: dict[str, str] = {}
    ideas = _idea_notes(vault)
    for rel in ideas:
        path = vault.resolve_path(rel)
        stem = path.stem
        prefixes, _ = split_leading_dates(stem)
        if not prefixes:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            if len(prefixes) > 1:
                ambiguous_dates.append({"path": rel, "reason": "unreadable note"})
            continue
        front = parse_frontmatter(text)
        date, source, wrong = correct_date(stem, front, zone)
        if date is None:
            if source.startswith("ambiguous"):
                ambiguous_dates.append({"path": rel, "reason": source})
            continue
        new_rel = f"{Path(rel).parent.as_posix()}/{_new_stem(stem, date)}.md"
        if new_rel == rel and wrong is None:
            continue
        texts[rel] = text
        renames.append({
            "source": rel, "target": new_rel, "date": date, "evidence": source,
            "captured": _clean(front.get("captured")),
            "created": _clean(front.get("created")),
            "fix_created": wrong is not None,
            "doubled": len(prefixes) > 1,
        })

    # Collisions: a target that exists and is not itself moving away, a
    # case-variant of an existing file, or two notes claiming one target.
    all_notes = _vault_notes(vault)
    moving = {r["source"] for r in renames if r["target"] != r["source"]}
    existing = {rel.lower(): rel for rel in all_notes if rel not in moving}
    claims: dict[str, list[dict]] = {}
    for r in renames:
        claims.setdefault(r["target"].lower(), []).append(r)
    blocked: set[str] = set()
    for key, group in claims.items():
        holder = existing.get(key)
        others = [r for r in group if r["source"] != holder]
        if holder is not None and others:
            for r in others:
                collisions.append({
                    "path": r["source"], "target": r["target"],
                    "reason": f"target already exists: {holder}",
                })
                blocked.add(r["source"])
        elif len(group) > 1:
            names = ", ".join(r["source"] for r in group)
            for r in group:
                collisions.append({
                    "path": r["source"], "target": r["target"],
                    "reason": f"several notes would share this name: {names}",
                })
                blocked.add(r["source"])
    renames = [r for r in renames if r["source"] not in blocked]

    moves = {r["source"]: r["target"] for r in renames if r["target"] != r["source"]}
    note_paths = set(all_notes)
    stem_owners: dict[str, set[str]] = {}
    for rel in [r for r in all_notes if r not in moves] + list(moves):
        stem_owners.setdefault(Path(rel).stem.lower(), set()).add(rel)

    contents: dict[str, str] = {}
    link_updates: list[dict] = []
    ambiguous_links: list[dict] = []
    for r in renames:
        text = texts[r["source"]]
        if r["fix_created"]:
            text = _fix_created(text, r["created"], r["date"])
        contents[r["source"]] = text
    if moves:
        resolve = _link_resolver(moves, stem_owners)
        for rel in all_notes:
            if rel in contents:
                text = contents[rel]
            else:
                try:
                    text = vault.resolve_path(rel).read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
            new_text, count, amb = resolve(text, rel, note_paths)
            new_text, markdown = _repair_markdown(new_text, rel, moves, note_paths)
            count += markdown
            ambiguous_links.extend({"path": rel, "link": item} for item in amb)
            if count:
                link_updates.append({
                    "path": rel, "links": count,
                    "rewrites": _link_diff(text, new_text),
                })
                contents[rel] = new_text

    summary = {
        "scanned": len(ideas),
        "renamed": len(moves),
        "doubled_prefix": sum(1 for r in renames if r["doubled"]),
        "utc_date": sum(1 for r in renames if not r["doubled"]),
        "created_fixed": sum(1 for r in renames if r["fix_created"]),
        "link_files": len(link_updates),
        "links": sum(u["links"] for u in link_updates),
        "collisions": len(collisions),
        "ambiguous_dates": len(ambiguous_dates),
        "ambiguous_links": len(ambiguous_links),
    }
    return {
        "timezone": _zone_name(zone),
        "renames": renames,
        "link_updates": link_updates,
        "collisions": collisions,
        "ambiguous_dates": ambiguous_dates,
        "ambiguous_links": ambiguous_links,
        "contents": contents,
        "summary": summary,
    }


_LINK_RE = re.compile(r"!?\[\[[^\[\]\n]+?\]\]|\]\([^)\n]*\)")


def _link_diff(old: str, new: str) -> list[str]:
    """``old -> new`` pairs for the links that changed, in order."""
    before = _LINK_RE.findall(old)
    after = _LINK_RE.findall(new)
    if len(before) != len(after):
        return []
    return [f"{a} -> {b}" for a, b in zip(before, after) if a != b]


def apply(vault, zone: tzinfo | None = None, *, skip_review: bool = False) -> dict:
    """Re-plan under the write lock and apply through one engine session."""
    with vault_lock(vault):
        result = plan(vault, zone)
        flagged = (
            len(result["collisions"])
            + len(result["ambiguous_dates"])
            + len(result["ambiguous_links"])
        )
        if flagged and not skip_review:
            raise LexiconError(
                "migration_conflicts",
                f"{flagged} item(s) need review (collisions, ambiguous dates or "
                "ambiguous links); "
                "resolve them or rerun with --apply --skip-review to migrate the rest.",
            )
        if not result["contents"]:
            result["applied"] = False
            result["sync"] = None
            return result
        moves = {r["source"]: r["target"] for r in result["renames"]
                 if r["target"] != r["source"]}
        with write_session(vault, "repair idea filename dates") as session:
            # Write every target and link repair first, then remove the old
            # names; any failure restores the touched files.
            backups: dict[str, bytes | None] = {}
            try:
                for rel, text in result["contents"].items():
                    dest = moves.get(rel, rel)
                    path = vault.resolve_path(dest)
                    backups.setdefault(dest, path.read_bytes() if path.is_file() else None)
                    session.write_text(dest, text)
                for rel in moves:
                    path = vault.resolve_path(rel)
                    backups.setdefault(rel, path.read_bytes())
                    session.delete(rel)
            except BaseException:
                _restore(vault, backups)
                raise
        assert session.result is not None
        result["applied"] = True
        result["sync"] = session.result["sync"]
        result["index"] = session.result["index"]
        return result


def render(result: dict) -> str:
    applied = result.get("applied")
    lines = [
        "Idea filename date repair "
        + ("(applied through the engine)" if applied else "(dry run; no changes written)"),
        f"timezone: {result['timezone']}",
    ]
    for r in result["renames"]:
        why = "doubled prefix" if r["doubled"] else "UTC date"
        if r["source"] == r["target"]:
            lines.append(f"  created  {r['source']}: {r['created']} -> {r['date']}")
            continue
        lines.append(
            f"  rename   {r['source']} -> {r['target']} "
            f"({why}; date from {r['evidence']}; captured={r['captured'] or '-'})"
        )
        if r["fix_created"]:
            lines.append(f"           created: {r['created']} -> {r['date']}")
    for u in result["link_updates"]:
        lines.append(f"  links    {u['path']} ({u['links']} link(s))")
        lines.extend(f"           {item}" for item in u["rewrites"])
    for c in result["collisions"]:
        lines.append(f"  collision {c['path']} -> {c['target']}: {c['reason']}")
    for a in result["ambiguous_dates"]:
        lines.append(f"  ambiguous {a['path']}: {a['reason']}")
    for a in result["ambiguous_links"]:
        lines.append(f"  ambiguous link [[{a['link']}]] in {a['path']} (left unchanged)")
    s = result["summary"]
    lines.append("summary: " + " ".join(f"{k}={v}" for k, v in s.items()))
    if applied:
        sync = result.get("sync") or {}
        lines.append(f"sync: {sync.get('status')} commit={sync.get('commit')}")
    elif result["renames"]:
        lines.append("Review the plan, then rerun with --apply to write it through the engine.")
    else:
        lines.append("Nothing to migrate.")
    return "\n".join(lines)


def public(result: dict) -> dict:
    """JSON-safe result without file contents."""
    return {k: v for k, v in result.items() if k != "contents"}
