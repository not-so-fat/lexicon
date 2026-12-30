"""Supersession of duplicate pending triage proposals.

A newer validated pending proposal for a target replaces every older
pending triage proposal for the same canonical vault-relative target:
the older records stay on disk with status ``superseded`` and a
``superseded_by`` successor ID, so exactly one proposal per file stays
actionable. The canonical target is derived from the vault-resolved
path, so in-vault symlink aliases group with the file they point to;
records always keep their original target string. Waiting, decided,
and review-kind records are never touched. :func:`dedupe_pending`
applies the same rule to the existing queue (newest ``created_at``
instant wins; ties break on the greatest operation ID, so repeat runs
are stable and idempotent).
"""

from __future__ import annotations

from datetime import datetime, timezone

from lexicon.errors import LexiconError
from lexicon.triage.logs import log_rel
from lexicon.triage.records import dump_record, load_records, record_rel
from lexicon.vault import Vault
from lexicon.writes import vault_lock, write_session

_NO_CHANGE = {"status": "skipped", "reason": "no_changes"}
_MIN_INSTANT = datetime.min.replace(tzinfo=timezone.utc)


def canonical_target(record: dict, vault: Vault | None = None) -> str | None:
    """The record's target in canonical vault-relative form, or ``None``.

    With ``vault``, the key comes from the vault-resolved path relative
    to the resolved vault root, so in-vault symlink aliases (for
    example ``Alias/acme.md`` pointing at ``Synthesis/acme.md``) group
    with their real target. The record's own ``target`` string is never
    rewritten. Without a vault — or when the target does not resolve
    inside the vault (absolute, escaping, or a symlink out of the vault)
    — the lexical normalized form is the key, so legacy records still
    group together instead of breaking the cleanup.
    """
    target = record.get("target")
    if not isinstance(target, str) or not target.strip():
        return None
    lexical = Vault.normalize_rel(target.strip()) or None
    if lexical is None or vault is None:
        return lexical
    try:
        return vault.canonical_rel(lexical) or None
    except (LexiconError, OSError, ValueError):
        return lexical


def is_pending_triage(record: dict) -> bool:
    """Whether a record is an actionable pending triage proposal."""
    return record.get("status") == "pending" and record.get("kind") == "triage"


def parse_instant(value: object) -> datetime:
    """Parse an ISO timestamp to an aware UTC instant (minimum when unusable)."""
    if not isinstance(value, str) or not value.strip():
        return _MIN_INSTANT
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return _MIN_INSTANT
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def newest_key(record: dict) -> tuple[datetime, str]:
    """Ordering key for "newest wins": created instant, then operation ID."""
    return (parse_instant(record.get("created_at")), str(record.get("id", "")))


def pending_triage_groups(
    records: list[dict], vault: Vault | None = None
) -> dict[str, list[dict]]:
    """Pending triage records grouped by canonical target."""
    groups: dict[str, list[dict]] = {}
    for record in records:
        if not is_pending_triage(record):
            continue
        if record.get("change_type") in ("note_retire", "evidence_source_repair"):
            # A retire set is bound to its exact reviewed membership;
            # per-file supersession must never shrink or kill it. An
            # evidence source repair is likewise bound to its exact
            # reviewed bullets against one expected revision: several
            # repair batches for one log may pend at once, and approval
            # (not supersession) decides which are stale.
            continue
        target = canonical_target(record, vault)
        if target is not None:
            groups.setdefault(target, []).append(record)
    return groups


def mark_superseded(record: dict, successor_id: str, stamped: str) -> dict:
    """Return a copy of ``record`` marked superseded by ``successor_id``."""
    marked = dict(record)
    marked["status"] = "superseded"
    marked["superseded_by"] = successor_id
    marked["superseded_at"] = stamped
    marked["updated_at"] = stamped
    return marked


def snapshot_files(vault: Vault, rels: list[str]) -> dict[str, bytes | None]:
    """Capture current bytes (``None`` when absent) for rollback."""
    snapshot: dict[str, bytes | None] = {}
    for rel in dict.fromkeys(rels):
        path = vault.resolve_path(rel)
        try:
            snapshot[rel] = path.read_bytes() if path.is_file() else None
        except OSError:
            snapshot[rel] = None
    return snapshot


def restore_files(vault: Vault, snapshot: dict[str, bytes | None]) -> None:
    """Best-effort restore of :func:`snapshot_files` contents."""
    for rel, data in snapshot.items():
        path = vault.resolve_path(rel)
        try:
            if data is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
        except OSError:
            continue


def dedupe_pending(
    vault: Vault, apply: bool = False, now: datetime | None = None
) -> tuple[dict, int]:
    """Preview or apply supersession of duplicate pending triage proposals.

    Re-reads the pending queue under the vault write lock, groups pending
    triage records by canonical (vault-resolved) target — in-vault
    symlink aliases group with their real target — and keeps the newest
    proposal per target (greatest ``created_at`` instant; deterministic
    ID tie-break).
    Dry run (default) writes nothing. With ``apply=True`` one write
    session marks the older records superseded and appends one audit
    line per record to its own recap/review log; a failed write restores
    the prior record and log files before the error propagates.
    """
    moment = now or datetime.now()
    with vault_lock(vault):
        records = load_records(vault)
        groups_map = pending_triage_groups(records, vault)
        pending_before = sum(len(members) for members in groups_map.values())

        detail: list[dict] = []
        losers: list[tuple[dict, str]] = []
        for target in sorted(groups_map):
            members = groups_map[target]
            if len(members) < 2:
                continue
            keeper = max(members, key=newest_key)
            keeper_id = str(keeper.get("id", ""))
            superseded_ids = sorted(
                str(member.get("id", ""))
                for member in members
                if member is not keeper
            )
            detail.append(
                {
                    "target": target,
                    # Original target strings, kept for the audit trail
                    # when members reached the file through symlink
                    # aliases; records themselves are never rewritten.
                    "targets": sorted(
                        {
                            str(member.get("target"))
                            for member in members
                            if isinstance(member.get("target"), str)
                        }
                    ),
                    "keep": keeper_id,
                    "supersede": superseded_ids,
                }
            )
            for member in members:
                if member is not keeper:
                    losers.append((member, keeper_id))

        superseded_count = len(losers)
        result: dict = {
            "ok": True,
            "dry_run": not apply,
            "pending_before": pending_before,
            "pending_after": pending_before - superseded_count,
            "superseded_count": superseded_count,
            "superseded_ids": sorted(str(r.get("id", "")) for r, _ in losers),
            "duplicate_groups_before": len(detail),
            "duplicate_groups_after_apply": 0,
            "groups": detail,
            "changed_paths": [],
            "log_paths": [],
            "sync": dict(_NO_CHANGE),
            "index": dict(_NO_CHANGE),
        }
        if not apply or not losers:
            return result, 0

        stamped = datetime.now(timezone.utc).isoformat()
        stamp = moment.strftime("%Y-%m-%d %H:%M")
        log_lines: dict[str, list[str]] = {}
        for record, keeper_id in losers:
            path = log_rel(
                str(record.get("kind") or "triage"),
                str(record.get("area") or "general"),
                moment,
            )
            log_lines.setdefault(path, []).append(
                f"- {stamp} superseded {record.get('id')} by {keeper_id}"
                " (triage dedupe)"
            )
        rels = [record_rel(str(r.get("id", ""))) for r, _ in losers] + sorted(log_lines)
        snapshot = snapshot_files(vault, rels)
        try:
            with write_session(
                vault, f"triage dedupe supersede {superseded_count}"
            ) as session:
                for record, keeper_id in losers:
                    marked = mark_superseded(record, keeper_id, stamped)
                    session.write_text(
                        record_rel(str(record.get("id", ""))), dump_record(marked)
                    )
                for path in sorted(log_lines):
                    try:
                        previous = vault.resolve_path(path).read_text(encoding="utf-8")
                    except OSError:
                        previous = ""
                    if previous and not previous.endswith("\n"):
                        previous += "\n"
                    if previous.strip():
                        previous += "\n"
                    session.write_text(
                        path, previous + "\n".join(log_lines[path]) + "\n"
                    )
        except Exception:
            restore_files(vault, snapshot)
            raise
        assert session.result is not None
        result["changed_paths"] = session.result["changed"]
        result["sync"] = session.result["sync"]
        result["index"] = session.result["index"]
        result["log_paths"] = sorted(log_lines)
        return result, 0
