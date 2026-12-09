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
  wrote). For a doubled prefix, ``created`` equal to the UTC date of
  ``captured`` means the buggy default, so the correct date is
  ``captured`` in the vault timezone; any other ``created`` was an
  explicit ``--date`` and wins.
* A single prefix equal to the UTC capture day (local day differs) is what
  the bug produced, but an explicit ``--date`` of that same day leaves the
  same metadata and history, so such notes are reported as uncertain and
  only renamed once the reviewer confirms them (``--confirm-date``).
  Other single prefixes are left as they are.
* A doubled prefix without usable ``captured`` metadata uses ``created``,
  or the prefixes when they all agree; otherwise it is reported as an
  ambiguous date and left alone.

A rename keeps the note's bytes, except that a ``created`` value equal to
the wrong UTC date is corrected to the new date (the body and
``content_sha256`` are unchanged). Vault-wide wikilinks, embeds, and
relative Markdown links that point at a renamed note are rewritten with
aliases, heading and block references intact.

Collisions (the target already exists, even when that note is itself
being renamed, or two notes want the same target), renames an ambiguous
link may refer to, and ambiguous or uncertain dates are reported and never
changed. :func:`plan` is read-only; :func:`apply` re-plans under the vault
write lock and writes files only: no commit, push or index update. The
vault's normal sync commits and pushes the result. A second run finds
nothing to do.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import timezone, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from lexicon.capture.fireflies_migrate import (
    _link_resolver,
    _matches_partial_path,
    _noext,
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
from lexicon.vault import Vault
from lexicon.writes import vault_lock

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


def correct_date(
    stem: str, front: dict, zone: tzinfo, *, confirmed: bool = False
) -> tuple[str | None, str, str | None]:
    """Decide one note's correct date.

    Returns ``(date, source, wrong_created)``: ``date`` is ``None`` when
    the note needs no change; ``source`` names the evidence (or, with
    ``date`` ``None``, why the note is ``ambiguous``/``uncertain``);
    ``wrong_created`` is the ``created`` value to correct, when it carries
    the UTC error.

    A single prefix equal to the UTC capture day (with ``created`` equal to
    it or missing) is what the old default produced, but an explicit
    ``--date`` of that same day leaves identical metadata, so the note is
    reported as ``uncertain`` and left alone unless ``confirmed`` by the
    reviewer.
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
        utc_default = created is None or created == utc_date
        if not doubled:
            if prefixes[0] != utc_date or local == utc_date or not utc_default:
                return None, "unchanged", None
            if not confirmed:
                return None, (
                    f"uncertain: prefix {utc_date} is the UTC day of captured "
                    f"(local {local}); an explicit --date {utc_date} leaves the same "
                    f"metadata. Confirm with --confirm-date {{path}} to rename"
                ), None
            return local, "captured (confirmed by reviewer)", created
        if created is None:
            if prefixes[0] in (utc_date, local):
                return local, "captured", None
            return None, (
                "ambiguous: no created date and the prefixes match neither "
                f"captured UTC ({utc_date}) nor local ({local})"
            ), None
        if created == utc_date:
            return local, "captured", created if created != local else None
        return created, "created", None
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


def _read(vault, rel: str) -> str:
    """Exact note text (line endings kept)."""
    return vault.resolve_path(rel).read_bytes().decode("utf-8")


def plan(vault, zone: tzinfo | None = None, *, confirm: Iterable[str] = ()) -> dict:
    """Read-only migration plan for every idea under ``Sources/Ideas``.

    ``confirm`` lists idea paths whose uncertain single-prefix UTC date the
    reviewer has confirmed as the old default.
    """
    zone = zone or vault.config.timezone
    confirmed = {Vault.normalize_rel(c) for c in confirm}
    renames: list[dict] = []
    ambiguous_dates: list[dict] = []
    collisions: list[dict] = []
    texts: dict[str, str] = {}
    ideas = _idea_notes(vault)
    for rel in ideas:
        stem = Path(rel).stem
        prefixes, _ = split_leading_dates(stem)
        if not prefixes:
            continue
        try:
            text = _read(vault, rel)
        except (OSError, UnicodeDecodeError):
            if len(prefixes) > 1:
                ambiguous_dates.append({"path": rel, "reason": "unreadable note"})
            continue
        front = parse_frontmatter(text)
        date, source, wrong = correct_date(stem, front, zone, confirmed=rel in confirmed)
        if date is None:
            if source.startswith(("ambiguous", "uncertain")):
                ambiguous_dates.append({"path": rel, "reason": source.replace("{path}", rel)})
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

    # Collisions: any existing note at the target (including one this plan
    # would itself move away, so chains such as A->B, B->C never overwrite
    # B), a case-variant of one, or two notes claiming one target.
    all_notes = _vault_notes(vault)
    existing = {rel.lower(): rel for rel in all_notes}
    moving = {r["source"] for r in renames if r["target"] != r["source"]}
    claims: dict[str, list[dict]] = {}
    for r in renames:
        if r["source"] in moving:
            claims.setdefault(r["target"].lower(), []).append(r)
    blocked: set[str] = set()
    for key, group in claims.items():
        holder = existing.get(key)
        if len(group) > 1:
            names = ", ".join(r["source"] for r in group)
            reason = f"several notes would share this name: {names}"
        elif holder is not None and holder != group[0]["source"]:
            reason = f"target already exists: {holder}"
            if holder in moving:
                reason += " (itself being renamed; resolve it first, then rerun)"
        else:
            continue
        for r in group:
            collisions.append({"path": r["source"], "target": r["target"], "reason": reason})
            blocked.add(r["source"])

    # Link repair. A link several notes could answer cannot be rewritten
    # safely, and moving a note it may mean would break it, so every move
    # implicated by an ambiguous link is blocked and the scan repeats.
    note_paths = set(all_notes)
    ambiguous_links: list[dict] = []
    while True:
        active = [r for r in renames if r["source"] not in blocked]
        moves = {r["source"]: r["target"] for r in active if r["target"] != r["source"]}
        contents: dict[str, str] = {}
        for r in active:
            text = texts[r["source"]]
            if r["fix_created"]:
                text = _fix_created(text, r["created"], r["date"])
            contents[r["source"]] = text
        link_updates: list[dict] = []
        found: list[dict] = []
        if moves:
            stem_owners: dict[str, set[str]] = {}
            for rel in [r for r in all_notes if r not in moves] + list(moves):
                stem_owners.setdefault(Path(rel).stem.lower(), set()).add(rel)
            resolve = _link_resolver(moves, stem_owners)
            for rel in all_notes:
                if rel in contents:
                    text = contents[rel]
                else:
                    try:
                        text = _read(vault, rel)
                    except (OSError, UnicodeDecodeError):
                        continue
                new_text, count, amb = resolve(text, rel, note_paths)
                new_text, markdown = _repair_markdown(new_text, rel, moves, note_paths)
                count += markdown
                found.extend({"path": rel, "link": item} for item in amb)
                if count:
                    link_updates.append({
                        "path": rel, "links": count,
                        "rewrites": _link_diff(text, new_text),
                    })
                    contents[rel] = new_text
        if not found:
            break
        implicated: dict[str, list[dict]] = {}
        for item in found:
            key = _noext(item["link"].strip()).lower().lstrip("/")
            for source in moves:
                if _matches_partial_path(source, key):
                    implicated.setdefault(source, []).append(item)
        for item in found:
            if item not in ambiguous_links:
                ambiguous_links.append(item)
        if not implicated:
            # Fail closed: an ambiguous link no move explains.
            raise LexiconError(
                "migration_conflicts",
                "ambiguous link(s) could not be tied to a rename: "
                + ", ".join(f"[[{a['link']}]] in {a['path']}" for a in found),
            )
        for source, links in implicated.items():
            r = next(r for r in renames if r["source"] == source)
            collisions.append({
                "path": source, "target": r["target"],
                "reason": "ambiguous link(s) "
                + ", ".join(f"[[{a['link']}]] in {a['path']}" for a in links)
                + " may mean this note; make the link a full path first",
            })
            blocked.add(source)

    renames = [r for r in renames if r["source"] not in blocked]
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


def apply(
    vault,
    zone: tzinfo | None = None,
    *,
    skip_review: bool = False,
    confirm: Iterable[str] = (),
) -> dict:
    """Re-plan under the vault write lock and write the files in place.

    Filesystem only: no commit, sync or index hook runs here; the vault's
    normal sync (timer or ``lexicon sync``) commits and pushes the result.
    Notes flagged for review are never touched; without ``skip_review``
    any flag refuses the whole apply.
    """
    with vault_lock(vault):
        result = plan(vault, zone, confirm=confirm)
        flagged = len(result["collisions"]) + len(result["ambiguous_dates"])
        if flagged and not skip_review:
            raise LexiconError(
                "migration_conflicts",
                f"{flagged} item(s) need review (collisions, ambiguous or uncertain "
                "dates, ambiguous links); resolve them or rerun with --apply "
                "--skip-review to migrate the rest.",
            )
        result["applied"] = False
        result["changed"] = []
        if not result["contents"]:
            return result
        moves = {r["source"]: r["target"] for r in result["renames"]
                 if r["target"] != r["source"]}
        changed: list[str] = []
        # Write every target and link repair first, then remove the old
        # names; any failure restores the touched files.
        backups: dict[str, bytes | None] = {}
        try:
            for rel, text in result["contents"].items():
                dest = moves.get(rel, rel)
                path = vault.resolve_path(dest)
                if dest != rel and (path.exists() or path.is_symlink()):
                    raise LexiconError(
                        "migration_conflicts", f"rename target appeared: {dest}"
                    )
                backups.setdefault(dest, path.read_bytes() if path.is_file() else None)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(text.encode("utf-8"))
                changed.append(dest)
            for rel in moves:
                path = vault.resolve_path(rel)
                backups.setdefault(rel, path.read_bytes())
                path.unlink()
                changed.append(rel)
        except BaseException:
            _restore(vault, backups)
            raise
        result["applied"] = True
        result["changed"] = changed
        return result


def render(result: dict) -> str:
    applied = result.get("applied")
    lines = [
        "Idea filename date repair "
        + ("(applied; files written under the vault lock)" if applied
           else "(dry run; no changes written)"),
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
        lines.append(
            f"changed {len(result.get('changed', []))} file(s); the normal vault sync "
            "commits and pushes them (or run `lexicon sync`)."
        )
    elif result["renames"]:
        lines.append("Review the plan, then rerun with --apply to write it.")
    else:
        lines.append("Nothing to migrate.")
    return "\n".join(lines)


def public(result: dict) -> dict:
    """JSON-safe result without file contents."""
    return {k: v for k, v in result.items() if k != "contents"}
