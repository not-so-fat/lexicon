"""Triage queue: source revisions still awaiting triage.

A source revision is handled when it appears in some record's
``plan_sources`` and every record from plans listing it is terminal, or
when it equals the ``result_revision`` of an applied record
(engine-written Ideas). Anything else under ``Sources/`` is queued as
``new`` (never triaged) or ``in_progress`` (a plan mentioned it but some
record is still open).

The synthesis-staleness section compares the synthesis stamp against the
newest evidence bullet; entity proposals, usage telemetry, and harness
triage protocols are deliberately out of scope.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from lexicon import lint as lint_mod
from lexicon.triage.records import TERMINAL_STATUSES, load_records
from lexicon.vault import Vault

EVIDENCE_BULLET_DATE_RE = re.compile(r"^\s*-\s*(\d{4}-\d{2}-\d{2})")
STALE_DAYS = 21

_TITLE_RE = re.compile(r"^title:\s*(.+?)\s*$", re.MULTILINE)


def _days_between(older: str, newer: str) -> int:
    return (
        datetime.strptime(newer, "%Y-%m-%d") - datetime.strptime(older, "%Y-%m-%d")
    ).days


def synthesis_status(vault: Vault, area: str) -> dict:
    """Stamp vs evidence: what has accumulated since the last rewrite."""
    synth_rel = f"Synthesis/{area}.md"
    synth_path = vault.root / synth_rel
    stamp = ""
    if synth_path.is_file():
        stamp = lint_mod.fm_date(
            lint_mod.frontmatter_block(lint_mod.read_text(synth_path)), "synthesized"
        )

    evidence_dir = vault.root / "Evidence" / area
    per_file: list[dict] = []
    newest = ""
    if evidence_dir.is_dir():
        for fpath in sorted(evidence_dir.rglob("*.md")):
            if fpath.name.lower() == "readme.md":
                continue
            try:
                lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            new_count = 0
            file_newest = ""
            for line in lines:
                match = EVIDENCE_BULLET_DATE_RE.match(line)
                if not match:
                    continue
                dated = match.group(1)
                file_newest = max(file_newest, dated)
                if not stamp or dated > stamp:
                    new_count += 1
            newest = max(newest, file_newest)
            if new_count:
                per_file.append(
                    {
                        "path": fpath.relative_to(vault.root).as_posix(),
                        "new_bullets": new_count,
                        "newest": file_newest,
                    }
                )

    lag = _days_between(stamp, newest) if stamp and newest else None
    stale = bool(newest) and (not stamp or (lag or 0) > STALE_DAYS)
    return {
        "synthesis_file": synth_rel if synth_path.is_file() else "",
        "synthesized": stamp,
        "newest_evidence": newest,
        "lag_days": lag,
        "stale": stale,
        "new_evidence": per_file,
    }


def _iter_source_files(root: Path) -> list[str]:
    """Sorted vault-relative ``*.md`` paths under ``Sources/`` (no README)."""
    base = root / "Sources"
    if not base.is_dir():
        return []
    out: list[str] = []
    stack = [base]
    while stack:
        current = stack.pop()
        try:
            entries = sorted(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if entry.is_dir() and not entry.is_symlink():
                stack.append(entry)
                continue
            if not entry.is_file() or entry.suffix != ".md":
                continue
            if entry.name.lower() == "readme.md":
                continue
            out.append(entry.relative_to(root).as_posix())
    return sorted(out)


def _source_meta(vault: Vault, rel: str) -> tuple[str, str]:
    """Capture ``(date, title)`` for a source file (frontmatter, then filename)."""
    path = vault.root / rel
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "", path.stem
    block = lint_mod.frontmatter_block(text)
    date = ""
    if block:
        for key in ("date", "created", "published"):
            match = re.search(rf"^{key}:\s*(\S+)", block, re.MULTILINE)
            if match:
                date = lint_mod.normalize_date(match.group(1).strip().strip("'\""))
                if date:
                    break
    if not date:
        match = lint_mod.FILENAME_DATE_RE.match(path.name)
        if match:
            date = match.group(1)
    title = path.stem
    if block:
        match = _TITLE_RE.search(block)
        if match:
            title = match.group(1).strip().strip("'\"") or title
    return date, title


def build_queue(vault: Vault, area: str | None = None) -> dict:
    """List source revisions still awaiting triage, optionally for one area."""
    records = load_records(vault)
    listed: dict[tuple[str, str | None], list[dict]] = {}
    for record in records:
        plan_sources = record.get("plan_sources") or []
        if not isinstance(plan_sources, list):
            continue
        for entry in plan_sources:
            if not isinstance(entry, dict):
                continue
            key = (str(entry.get("path", "")), entry.get("revision"))
            listed.setdefault(key, []).append(record)
    applied_revisions = {
        (record.get("result") or {}).get("result_revision")
        for record in records
        if record.get("status") == "applied"
    }
    applied_revisions.discard(None)

    queue: list[dict] = []
    for rel in _iter_source_files(vault.root):
        item_area = vault.source_area(rel)
        if area is not None and (item_area or "").lower() != area.lower():
            continue
        revision = vault.revision(rel)
        if revision in applied_revisions:
            continue
        mentions = listed.get((rel, revision), [])
        if mentions and all(r.get("status") in TERMINAL_STATUSES for r in mentions):
            continue
        parts = rel.split("/")
        kind = parts[1] if len(parts) > 1 else "Sources"
        date, title = _source_meta(vault, rel)
        queue.append(
            {
                "path": rel,
                "revision": revision,
                "kind": kind,
                "area": item_area,
                "date": date or "(undated)",
                "title": title,
                "status": "in_progress" if mentions else "new",
            }
        )
    queue.sort(key=lambda item: item["path"])

    if area is not None:
        pending_count = sum(
            1
            for record in records
            if record.get("status") == "pending"
            and str(record.get("area", "")).lower() == area.lower()
        )
        synthesis = synthesis_status(vault, area)
    else:
        pending_count = sum(1 for record in records if record.get("status") == "pending")
        synthesis = None
    pending_items = [
        {
            "id": record.get("id"),
            "status": record.get("status"),
            "summary": record.get("summary"),
            "ask": record.get("ask"),
        }
        for record in records
        if record.get("status") in ("pending", "waiting")
        and (
            area is None
            or str(record.get("area", "")).lower() == area.lower()
        )
    ]
    return {
        "ok": True,
        "area": area,
        "queue": queue,
        "synthesis": synthesis,
        "pending_count": pending_count,
        "pending_items": pending_items,
    }
