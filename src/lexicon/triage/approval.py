"""Owner approval: review pending items, approve or reject one revision.

The agent submits plans through :mod:`lexicon.triage.submit`; decisions
are applied here. A decision always takes effect: ``approve`` applies the
proposal to the target's *current* content (rebased, preserving
intervening edits), ``reject`` records the rejection and cancels
dependents, ``supersede`` marks a duplicate superseded by a replacement,
and ``withdraw`` cancels a record. Authority, evidence and proposal
versions are audit metadata, not permission gates: the optional
``--owner-quote`` / ``--source`` / ``--channel`` values are recorded
exactly as supplied, never verified, and never block a decision. Git
history makes every decision reversible (``git revert`` of the decision
commit), and :func:`decision_history` exposes the append-only audit view
(time, actor, action, record ID, supplied quote/source/note, resulting
vault commit). Only an unknown record ID produces a decision error.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from datetime import datetime, timezone

from lexicon.capture.formats import resolve_actor
from lexicon.errors import LexiconError
from lexicon.triage import policy as policy_mod
from lexicon.triage.apply import (
    apply_record,
    is_evidence_repair,
    is_retirement,
    retire_targets,
)
from lexicon.triage.dedupe import mark_superseded
from lexicon.triage.logs import log_rel
from lexicon.triage.records import dump_record, load_records, record_rel
from lexicon.vault import Vault
from lexicon.writes import vault_lock, write_session

_NO_CHANGE = {"status": "skipped", "reason": "no_changes"}

#: Statuses the ``pending`` list shows by default (undecided items).
OPEN_FOR_REVIEW = ("pending", "waiting")

#: Statuses an owner decision can act on without any further transition.
DECIDABLE = frozenset({"pending", "waiting"})

#: Dependent statuses cancelled when their prerequisite is rejected or
#: withdrawn.
_CANCELLABLE = ("pending", "waiting", "stale", "invalid")

_VERB_BY_DECISION = {
    "approved": "approve",
    "approve": "approve",
    "rejected": "reject",
    "reject": "reject",
    "withdrawn": "withdraw",
    "withdraw": "withdraw",
    "superseded": "supersede",
    "supersede": "supersede",
}


def _skipped() -> tuple[dict, dict]:
    return dict(_NO_CHANGE), dict(_NO_CHANGE)


def _one_line(value: object) -> str:
    """Collapse ``value`` to a single whitespace-separated line."""
    return " ".join(str(value or "").split())


def _audit_fields(attestation: dict | None, audit: dict | None) -> dict:
    """Supplied audit metadata (quote/source/channel), recorded verbatim.

    Values are kept exactly as supplied by the decider. They are never
    verified against a transcript, channel or keyring, and their absence
    or mismatch never blocks the decision.
    """
    fields: dict = {}
    if attestation:
        if attestation.get("owner_quote") is not None:
            fields["owner_quote"] = attestation["owner_quote"]
        source = attestation.get("source_ref")
        if source is None:
            source = attestation.get("source")
        if source is not None:
            fields["source"] = source
        if attestation.get("channel") is not None:
            fields["channel"] = attestation["channel"]
    if audit:
        for key in ("owner_quote", "source", "channel"):
            if audit.get(key) is not None:
                fields[key] = audit[key]
    return fields


def _decision_record(
    decision: str,
    decided_by: str,
    stamped: str,
    note: str | None,
    attestation: dict | None = None,
    audit: dict | None = None,
) -> dict:
    value = {
        "decision": decision,
        "by": decided_by,
        "actor": decided_by,
        "at": stamped,
        "note": note,
    }
    for key, field_value in _audit_fields(attestation, audit).items():
        value[key] = field_value
    if attestation is not None:
        value["attestation"] = dict(attestation)
    return value


def _append_decision(record: dict, decision: dict) -> None:
    """Record ``decision`` as the latest decision and append it to the trail.

    ``record["decision"]`` always holds the newest decision (the shape
    existing readers use), while ``record["decisions"]`` is the
    append-only trail :func:`decision_history` reads, so a reject
    followed by an approve shows both entries instead of the second
    overwriting the first. A legacy record carrying only ``decision``
    seeds the trail with that decision before the new one is appended.
    """
    trail = record.get("decisions")
    trail = list(trail) if isinstance(trail, list) else []
    if not trail:
        prior = record.get("decision")
        if isinstance(prior, dict) and prior:
            trail.append(dict(prior))
    trail.append(dict(decision))
    record["decisions"] = trail
    record["decision"] = decision


def _audit_log_suffix(decision: dict) -> str:
    """Audit lines (quote/source/channel) appended to a decision log line."""
    lines = ""
    attestation = decision.get("attestation") or {}
    if attestation.get("evidence_id") and attestation.get("mode") != "source":
        lines += f"\n  - owner attestation: {attestation['evidence_id']}"
    if decision.get("source"):
        lines += f"\n  - owner source: {decision['source']}"
    if decision.get("channel"):
        lines += f"\n  - channel: {decision['channel']}"
    quote = decision.get("owner_quote")
    if quote:
        indented = "\n".join(f"    {line}" for line in str(quote).split("\n"))
        lines += f"\n  - verbatim owner quote:\n{indented}"
    return lines


def _commit_message(
    action: str,
    op_id: str,
    decision: dict | None = None,
    detail: str = "",
) -> str:
    subject = f"{action} {op_id}{detail}"
    if decision is None:
        return subject
    body: list[str] = []
    attestation = decision.get("attestation") or {}
    if attestation.get("evidence_id") and attestation.get("mode") != "source":
        body.append(f"Owner-attestation: {attestation['evidence_id']}")
    if decision.get("by"):
        body.append(f"Decision-by: {decision['by']}")
    if decision.get("source"):
        body.append(f"Owner-source: {decision['source']}")
    if decision.get("channel"):
        body.append(f"Owner-channel: {decision['channel']}")
    if decision.get("note"):
        body.append(f"Decision-note: {decision['note']}")
    if decision.get("owner_quote"):
        body.append(f"Owner-quote:\n{decision['owner_quote']}")
    if not body:
        return subject
    return subject + "\n\n" + "\n".join(body)


def _git(vault: Vault, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=vault.root, capture_output=True, text=True
    )


def _base_from_proposed_diff(record: dict) -> str | None:
    """Reconstruct the reviewed base from a legacy record's diff.

    Older records carry ``proposed_diff`` (base -> proposed) and the
    payload's full proposed content but no ``base_content``; when the
    reviewed blob is absent from git history (never committed) the
    base is recovered by reversing that diff against the proposed
    content, so approval can still three-way merge onto current
    content instead of overwriting intervening edits. The result is
    only trusted when its sha256 matches ``expected_revision``.
    """
    payload = record.get("payload") or {}
    proposed = payload.get("content")
    diff = record.get("proposed_diff")
    if not isinstance(proposed, str) or not isinstance(diff, str):
        return None
    if not diff:
        reconstructed = proposed
    else:
        proposed_lines = proposed.splitlines(keepends=True)
        base_lines: list[str] = []
        proposed_idx = 0
        lines = diff.splitlines(keepends=True)
        index = 0
        while index < len(lines):
            line = lines[index]
            if line.startswith("@@"):
                match = re.search(r"\+(\d+)(?:,(\d+))?", line)
                if match is None:
                    return None
                plus_start = int(match.group(1))
                plus_count = int(match.group(2)) if match.group(2) else 1
                target_idx = plus_start - 1 if plus_count else plus_start
                if target_idx < proposed_idx:
                    return None
                base_lines.extend(proposed_lines[proposed_idx:target_idx])
                proposed_idx = target_idx
                index += 1
                while index < len(lines) and not lines[index].startswith("@@"):
                    hunk = lines[index]
                    if hunk.startswith("\\"):
                        index += 1
                        continue
                    prefix, content = hunk[:1], hunk[1:]
                    if prefix == " ":
                        base_lines.append(content)
                        proposed_idx += 1
                    elif prefix == "-":
                        base_lines.append(content)
                    elif prefix == "+":
                        proposed_idx += 1
                    else:
                        break
                    index += 1
                continue
            index += 1
        base_lines.extend(proposed_lines[proposed_idx:])
        reconstructed = "".join(base_lines)
    expected = record.get("expected_revision")
    if isinstance(expected, str) and expected.startswith("sha256:"):
        wanted = expected.removeprefix("sha256:")
        if hashlib.sha256(reconstructed.encode("utf-8")).hexdigest() != wanted:
            return None
    return reconstructed


def _base_content(vault: Vault, record: dict) -> str | None:
    """Content the proposal was reviewed against, if recoverable.

    New records carry ``base_content`` from submission. Older records
    fall back to the vault's git history: the committed blob of the
    target whose sha256 matches ``expected_revision``. The search
    covers the target's full history (a backlog proposal's reviewed
    version may be far older than the newest 100 commits); failing
    that, the base is reconstructed from the record's own
    ``proposed_diff`` so intervening edits are never overwritten by a
    full replacement when the reviewed blob was never committed.
    """
    stored = record.get("base_content")
    if isinstance(stored, str):
        return stored
    expected = record.get("expected_revision")
    target = record.get("target")
    if isinstance(expected, str) and expected.startswith("sha256:") and isinstance(target, str) and target:
        proc = _git(vault, "log", "--format=%H", "--", target)
        if proc.returncode == 0:
            wanted = expected.removeprefix("sha256:")
            for commit in proc.stdout.splitlines():
                commit = commit.strip()
                if not commit:
                    continue
                shown = _git(vault, "show", f"{commit}:{target}")
                if shown.returncode != 0:
                    continue
                if hashlib.sha256(shown.stdout.encode("utf-8")).hexdigest() == wanted:
                    return shown.stdout
    return _base_from_proposed_diff(record)


def _session_commit(session) -> str | None:
    result = session.result or {}
    return (result.get("sync") or {}).get("commit")


def list_pending(vault: Vault, area: str | None = None, include_all: bool = False) -> dict:
    """List approval items with diffs, sources, and prerequisites.

    By default only ``pending`` and ``waiting`` records are shown (waiting
    ones carry their prerequisites so the owner sees what blocks them);
    ``include_all`` adds every resolved record. ``area`` limits the list
    to one area slug (case-insensitive).
    """
    items = []
    for record in load_records(vault):
        status = record.get("status")
        if not include_all and status not in OPEN_FOR_REVIEW:
            continue
        if area is not None and str(record.get("area", "")).lower() != area.lower():
            continue
        targets = retire_targets(record) if record.get("change_type") == "note_retire" else []
        items.append(
            {
                "id": record.get("id"),
                "change_type": record.get("change_type"),
                "target": record.get("target"),
                "targets": targets,
                "target_count": len(targets) if targets else (1 if record.get("target") else 0),
                "summary": record.get("summary"),
                "proposed_diff": record.get("proposed_diff", ""),
                "sources": list(record.get("sources") or []),
                "prerequisites": list(record.get("prerequisites") or []),
                "status": status,
                "created_at": record.get("created_at"),
                "superseded_by": record.get("superseded_by"),
                "superseded_at": record.get("superseded_at"),
                "superseded_reason": record.get("superseded_reason"),
            }
        )
    items.sort(key=lambda item: str(item["id"]))
    return {"ok": True, "items": items}


def _append_log_line(
    session, vault: Vault, record: dict, moment: datetime, line: str
) -> str:
    """Append one dated decision line to the plan's recap or review log."""
    log_path = log_rel(
        str(record.get("kind") or "triage"),
        str(record.get("area") or "general"),
        moment,
    )
    try:
        previous = vault.resolve_path(log_path).read_text(encoding="utf-8")
    except OSError:
        previous = ""
    if previous and not previous.endswith("\n"):
        previous += "\n"
    session.write_text(log_path, previous + line + "\n")
    return log_path


def _not_found(op_id: str) -> LexiconError:
    return LexiconError("not_found", f"approval item not found: {op_id}")


def approve(
    vault: Vault,
    op_id: str,
    decided_by: str,
    note: str | None = None,
    now: datetime | None = None,
    attestation: dict | None = None,
    audit: dict | None = None,
) -> tuple[dict, int]:
    """Approve one item: apply its proposal to the current content.

    The proposal is rebased onto whatever the target contains now, so
    intervening edits survive and a moved base never closes the item.
    Approving an already-applied record is a no-op. Only an unknown ID
    is an error. ``now`` fixes the log timestamp (default: local now).
    """
    moment = now or datetime.now()
    with vault_lock(vault):
        by_id = {r["id"]: r for r in load_records(vault) if "id" in r}
        record = by_id.get(op_id)
        if record is None:
            raise _not_found(op_id)
        if record.get("status") == "applied":
            stored = record.get("result") or {}
            sync_result, index_result = _skipped()
            return {
                "ok": True,
                "action": "approve",
                "id": op_id,
                "status": "applied",
                "decision": record.get("decision"),
                "result": record.get("result"),
                "applied_paths": list(stored.get("applied_paths", [])),
                "cancelled": [],
                "released": [],
                "log_path": None,
                "commit": decision_history_commit(vault, op_id, "approve"),
                "sync": sync_result,
                "index": index_result,
            }, 0

        stamped = datetime.now(timezone.utc).isoformat()
        decision = _decision_record(
            "approved", decided_by, stamped, note, attestation, audit
        )
        base_content = _base_content(vault, record)
        with write_session(
            vault, _commit_message("approve", op_id, decision)
        ) as session:
            applied = apply_record(
                vault,
                session,
                record,
                owner_approved=True,
                apply_to_current=True,
                base_content=base_content,
            )
            record["status"] = "applied"
            _append_decision(record, decision)
            record["result"] = {
                "applied_paths": applied["applied_paths"],
                "result_revision": applied["result_revision"],
            }
            record["updated_at"] = stamped
            session.write_text(record_rel(op_id), dump_record(record))
            applied_paths = list(applied["applied_paths"])
            released: list[str] = []
            progress = True
            while progress:
                progress = False
                for cand_id in sorted(by_id):
                    candidate = by_id[cand_id]
                    if candidate.get("status") != "waiting":
                        continue
                    prereqs = candidate.get("prerequisites") or []
                    if not all(
                        by_id.get(p, {}).get("status") == "applied" for p in prereqs
                    ):
                        continue
                    if (
                        policy_mod.policy_for(vault.config, str(candidate.get("change_type")))
                        == policy_mod.AUTO_APPROVE
                        and not is_retirement(
                            candidate.get("change_type"), candidate.get("payload") or {}
                        )
                        and not is_evidence_repair(candidate.get("change_type"))
                    ):
                        try:
                            auto = apply_record(
                                vault,
                                session,
                                candidate,
                                apply_to_current=True,
                                base_content=_base_content(vault, candidate),
                            )
                        except LexiconError:
                            # Still decidable directly; never a dead end.
                            candidate["status"] = "pending"
                        else:
                            candidate["status"] = "applied"
                            candidate["result"] = {
                                "applied_paths": auto["applied_paths"],
                                "result_revision": auto["result_revision"],
                            }
                            for rel in auto["applied_paths"]:
                                if rel not in applied_paths:
                                    applied_paths.append(rel)
                    else:
                        candidate["status"] = "pending"
                    candidate["updated_at"] = stamped
                    session.write_text(record_rel(cand_id), dump_record(candidate))
                    released.append(cand_id)
                    progress = True
            stamp = moment.strftime("%Y-%m-%d %H:%M")
            line = (
                f"- {stamp} approved {op_id} by {decided_by}: "
                f"{_one_line(record.get('summary'))}"
            )
            if note:
                line += f" — note: {_one_line(note)}"
            if released:
                line += f" — released: {', '.join(released)}"
            line += _audit_log_suffix(decision)
            log_path = _append_log_line(session, vault, record, moment, line)
        assert session.result is not None
        return {
            "ok": True,
            "action": "approve",
            "id": op_id,
            "status": "applied",
            "decision": decision,
            "applied_paths": applied_paths,
            "cancelled": [],
            "released": released,
            "log_path": log_path,
            "commit": _session_commit(session),
            "sync": session.result["sync"],
            "index": session.result["index"],
        }, 0


def _transitive_dependents(by_id: dict[str, dict], op_id: str) -> list[str]:
    """IDs of records depending on ``op_id``, directly or transitively."""
    children: dict[str, list[str]] = {}
    for rid, record in by_id.items():
        for prerequisite in record.get("prerequisites") or []:
            children.setdefault(prerequisite, []).append(rid)
    seen: set[str] = set()
    stack = [op_id]
    while stack:
        current = stack.pop()
        for child in children.get(current, []):
            if child not in seen:
                seen.add(child)
                stack.append(child)
    return sorted(seen)


def _cancel_dependents(by_id: dict[str, dict], op_id: str, stamped: str, verb: str) -> list[str]:
    cancelled: list[str] = []
    for dependent_id in _transitive_dependents(by_id, op_id):
        dependent = by_id[dependent_id]
        if dependent.get("status") not in _CANCELLABLE:
            continue
        dependent["status"] = "cancelled"
        dependent.setdefault("errors", []).append(
            {
                "code": "cancelled",
                "message": f"prerequisite {op_id} was {verb}",
            }
        )
        dependent["updated_at"] = stamped
        cancelled.append(dependent_id)
    return cancelled


def reject(
    vault: Vault,
    op_id: str,
    decided_by: str,
    note: str | None = None,
    now: datetime | None = None,
    attestation: dict | None = None,
    audit: dict | None = None,
) -> tuple[dict, int]:
    """Reject one item and cancel its dependents transitively.

    The proposed knowledge change stays unapplied: only the record and
    the decision log line are written. Rejecting a rejected record is a
    no-op. Only an unknown ID is an error. ``now`` fixes the log
    timestamp (default: local now).
    """
    moment = now or datetime.now()
    with vault_lock(vault):
        by_id = {r["id"]: r for r in load_records(vault) if "id" in r}
        record = by_id.get(op_id)
        if record is None:
            raise _not_found(op_id)
        if record.get("status") == "rejected":
            sync_result, index_result = _skipped()
            return {
                "ok": True,
                "action": "reject",
                "id": op_id,
                "status": "rejected",
                "decision": record.get("decision"),
                "applied_paths": [],
                "cancelled": [],
                "released": [],
                "log_path": None,
                "commit": decision_history_commit(vault, op_id, "reject"),
                "sync": sync_result,
                "index": index_result,
            }, 0

        stamped = datetime.now(timezone.utc).isoformat()
        decision = _decision_record(
            "rejected", decided_by, stamped, note, attestation, audit
        )
        record["status"] = "rejected"
        _append_decision(record, decision)
        record["updated_at"] = stamped
        cancelled = _cancel_dependents(by_id, op_id, stamped, "rejected")
        stamp = moment.strftime("%Y-%m-%d %H:%M")
        line = (
            f"- {stamp} rejected {op_id} by {decided_by}: "
            f"{_one_line(record.get('summary'))}"
        )
        if note:
            line += f" — note: {_one_line(note)}"
        if cancelled:
            line += f" — cancelled: {', '.join(cancelled)}"
        line += _audit_log_suffix(decision)
        with write_session(
            vault, _commit_message("reject", op_id, decision)
        ) as session:
            session.write_text(record_rel(op_id), dump_record(record))
            for dependent_id in cancelled:
                session.write_text(record_rel(dependent_id), dump_record(by_id[dependent_id]))
            log_path = _append_log_line(session, vault, record, moment, line)
        assert session.result is not None
        return {
            "ok": True,
            "action": "reject",
            "id": op_id,
            "status": "rejected",
            "decision": decision,
            "applied_paths": [],
            "cancelled": cancelled,
            "released": [],
            "log_path": log_path,
            "commit": _session_commit(session),
            "sync": session.result["sync"],
            "index": session.result["index"],
        }, 0


def withdraw(
    vault: Vault,
    op_id: str,
    actor: str | None = None,
    note: str | None = None,
    now: datetime | None = None,
    owner_quote: str | None = None,
    source: str | None = None,
    channel: str | None = None,
    audit: dict | None = None,
) -> tuple[dict, int]:
    """Withdraw a record: cancel it, whoever the caller is.

    Any actor (owner, leader, worker, or the original submitter) may
    withdraw any existing record; no knowledge file changes. Dependents
    are cancelled transitively like :func:`reject`, and one recap line
    is appended. Withdrawing an already-withdrawn record is a no-op.
    Only an unknown ID is an error. ``now`` fixes the log timestamp
    (default: local now).
    """
    moment = now or datetime.now()
    caller = resolve_actor(actor)
    merged_audit = {
        key: value
        for key, value in {
            "owner_quote": owner_quote,
            "source": source,
            "channel": channel,
            **(audit or {}),
        }.items()
        if value is not None
    }
    with vault_lock(vault):
        by_id = {r["id"]: r for r in load_records(vault) if "id" in r}
        record = by_id.get(op_id)
        if record is None:
            raise _not_found(op_id)
        stored_decision = record.get("decision") or {}
        stored_errors = record.get("errors") or []
        already_withdrawn = record.get("status") == "cancelled" and (
            stored_decision.get("action") == "withdrawn"
            or stored_decision.get("decision") == "withdrawn"
            or any(
                isinstance(entry, dict) and entry.get("code") == "withdrawn"
                for entry in stored_errors
            )
        )
        if already_withdrawn:
            sync_result, index_result = _skipped()
            return {
                "ok": True,
                "action": "withdraw",
                "id": op_id,
                "status": "cancelled",
                "decision": record.get("decision"),
                "applied_paths": [],
                "cancelled": [],
                "released": [],
                "log_path": None,
                "commit": decision_history_commit(vault, op_id, "withdraw"),
                "sync": sync_result,
                "index": index_result,
            }, 0

        stamped = datetime.now(timezone.utc).isoformat()
        decided_by = caller or "agent"
        decision = {
            "action": "withdrawn",
            "decision": "withdrawn",
            "by": decided_by,
            "actor": caller,
            "at": stamped,
            "note": note,
        }
        for key, value in merged_audit.items():
            decision[key] = value
        record["status"] = "cancelled"
        _append_decision(record, decision)
        record.setdefault("errors", []).append(
            {"code": "withdrawn", "message": f"withdrawn by {decided_by}"}
        )
        record["updated_at"] = stamped
        cancelled = _cancel_dependents(by_id, op_id, stamped, "withdrawn")
        stamp = moment.strftime("%Y-%m-%d %H:%M")
        line = (
            f"- {stamp} withdrawn {op_id} by {decided_by}: "
            f"{_one_line(record.get('summary'))}"
        )
        if note:
            line += f" — note: {_one_line(note)}"
        if cancelled:
            line += f" — cancelled: {', '.join(cancelled)}"
        line += _audit_log_suffix(decision)
        with write_session(
            vault, _commit_message("withdraw", op_id, decision)
        ) as session:
            session.write_text(record_rel(op_id), dump_record(record))
            for dependent_id in cancelled:
                session.write_text(
                    record_rel(dependent_id), dump_record(by_id[dependent_id])
                )
            log_path = _append_log_line(session, vault, record, moment, line)
        assert session.result is not None
        return {
            "ok": True,
            "action": "withdraw",
            "id": op_id,
            "status": "cancelled",
            "decision": decision,
            "applied_paths": [],
            "cancelled": cancelled,
            "released": [],
            "log_path": log_path,
            "commit": _session_commit(session),
            "sync": session.result["sync"],
            "index": session.result["index"],
        }, 0


def supersede(
    vault: Vault,
    op_id: str,
    decided_by: str,
    replacement_id: str,
    note: str | None = None,
    now: datetime | None = None,
    attestation: dict | None = None,
    audit: dict | None = None,
) -> tuple[dict, int]:
    """Supersede one proposal by an existing replacement record.

    The replacement must exist (an unknown replacement ID is a
    ``not found`` error, like an unknown proposal ID); beyond that the
    decision applies as recorded, with the supplied quote/source/note
    kept in the audit trail. Repeating the same supersession is a
    no-op. ``now`` fixes the log timestamp (default: local now).
    """
    moment = now or datetime.now()
    with vault_lock(vault):
        by_id = {r["id"]: r for r in load_records(vault) if "id" in r}
        record = by_id.get(op_id)
        if record is None:
            raise _not_found(op_id)
        if replacement_id == op_id:
            raise LexiconError(
                "invalid_replacement", "a proposal cannot supersede itself"
            )
        replacement = by_id.get(replacement_id)
        if replacement is None:
            raise LexiconError(
                "not_found", f"replacement record not found: {replacement_id}"
            )
        if (
            record.get("status") == "superseded"
            and record.get("superseded_by") == replacement_id
        ):
            sync_result, index_result = _skipped()
            return {
                "ok": True,
                "action": "supersede",
                "id": op_id,
                "status": "superseded",
                "superseded_by": replacement_id,
                "decision": record.get("decision"),
                "applied_paths": [],
                "cancelled": [],
                "released": [],
                "log_path": None,
                "commit": decision_history_commit(vault, op_id, "supersede"),
                "sync": sync_result,
                "index": index_result,
            }, 0

        stamped = datetime.now(timezone.utc).isoformat()
        decision = _decision_record(
            "superseded", decided_by, stamped, note, attestation, audit
        )
        marked = mark_superseded(record, replacement_id, stamped)
        _append_decision(marked, decision)
        if note:
            marked["superseded_reason"] = note
        stamp = moment.strftime("%Y-%m-%d %H:%M")
        line = f"- {stamp} superseded {op_id} by {replacement_id} by {decided_by}"
        if note:
            line += f": {_one_line(note)}"
        line += _audit_log_suffix(decision)
        message = _commit_message(
            "supersede", op_id, decision, f" by {replacement_id}"
        )
        with write_session(vault, message) as session:
            session.write_text(record_rel(op_id), dump_record(marked))
            log_path = _append_log_line(session, vault, marked, moment, line)
        assert session.result is not None
        return {
            "ok": True,
            "action": "supersede",
            "id": op_id,
            "status": "superseded",
            "superseded_by": replacement_id,
            "decision": decision,
            "applied_paths": [],
            "cancelled": [],
            "released": [],
            "log_path": log_path,
            "commit": _session_commit(session),
            "sync": session.result["sync"],
            "index": session.result["index"],
        }, 0


def _git_subjects(vault: Vault) -> list[tuple[str, str]]:
    """``(commit, subject)`` pairs from the vault's git history, newest first."""
    proc = _git(vault, "log", "--format=%H %s")
    if proc.returncode != 0:
        return []
    pairs: list[tuple[str, str]] = []
    for line in proc.stdout.splitlines():
        commit, sep, subject = line.partition(" ")
        if sep and commit:
            # Sync commits as ``lexicon: <message>``.
            if subject.startswith("lexicon: "):
                subject = subject.removeprefix("lexicon: ")
            pairs.append((commit, subject))
    return pairs


def decision_history_commit(vault: Vault, op_id: str, verb: str) -> str | None:
    """Newest vault commit whose subject records ``verb op_id``, if any."""
    prefix = f"{verb} {op_id}"
    for commit, subject in _git_subjects(vault):
        if subject == prefix or subject.startswith(prefix + " "):
            return commit
    return None


def decision_history(vault: Vault, op_id: str | None = None) -> dict:
    """Audit view of applied triage decisions.

    One entry per applied decision: decision time, actor, action,
    record ID, the supplied quote/source/note, and the resulting vault
    commit (resolved from git log by the decision commit subject).
    Every decision ever taken on a record appears — the view reads the
    append-only ``decisions`` trail (falling back to the single latest
    ``decision`` on legacy records), so a reject followed by an approve
    shows both entries, each matched to its own decision commit.
    ``op_id`` limits the view to one record.
    """
    subjects = _git_subjects(vault)
    # Newest-first commits per (verb, record ID), consumed from the
    # newest decision backwards so repeated verbs on one record each
    # resolve to their own commit.
    commits_by_key: dict[tuple[str, str], list[str]] = {}
    for commit, subject in subjects:
        verb, sep, rid = subject.partition(" ")
        if sep and verb in ("approve", "reject", "withdraw", "supersede"):
            commits_by_key.setdefault((verb, rid.split(" ")[0]), []).append(commit)
    collected: list[tuple[int, dict]] = []
    seq = 0
    for record in load_records(vault):
        rid = record.get("id")
        if op_id is not None and rid != op_id:
            continue
        trail = record.get("decisions")
        if isinstance(trail, list) and trail:
            decisions = [d for d in trail if isinstance(d, dict) and d]
        else:
            decision = record.get("decision")
            decisions = [decision] if isinstance(decision, dict) and decision else []
        # Assign commits newest-decision-first within this record.
        used: dict[tuple[str, str], int] = {}
        commit_for: list[str | None] = [None] * len(decisions)
        for index in range(len(decisions) - 1, -1, -1):
            raw = decisions[index].get("decision") or decisions[index].get("action") or ""
            verb = _VERB_BY_DECISION.get(str(raw), str(raw))
            key = (verb, str(rid))
            position = used.get(key, 0)
            pool = commits_by_key.get(key, [])
            if position < len(pool):
                commit_for[index] = pool[position]
            used[key] = position + 1
        for index, decision in enumerate(decisions):
            raw_action = decision.get("decision") or decision.get("action") or ""
            verb = _VERB_BY_DECISION.get(str(raw_action), str(raw_action))
            attestation = decision.get("attestation") or {}

            def _supplied(key: str, *fallbacks: str):
                value = decision.get(key)
                if value is not None:
                    return value
                for fallback in fallbacks:
                    value = attestation.get(fallback)
                    if value is not None:
                        return value
                return None

            collected.append((seq, {
                "id": rid,
                "action": verb,
                "actor": decision.get("by") or decision.get("actor"),
                "at": decision.get("at"),
                "note": decision.get("note"),
                "owner_quote": _supplied("owner_quote", "owner_quote"),
                "source": _supplied("source", "source_ref", "source"),
                "channel": _supplied("channel", "channel"),
                "commit": commit_for[index],
                "status": record.get("status"),
            }))
            seq += 1
    collected.sort(key=lambda pair: (str(pair[1]["at"] or ""), pair[0]))
    return {"ok": True, "entries": [entry for _seq, entry in collected]}
