"""Plan submission: validate, apply ``auto_approve`` changes, record the pass.

All writes of one submit — applied knowledge changes, pending-item records,
and the recap/review log entry — happen in a single
:func:`~lexicon.writes.write_session`, so they land as one commit and one
index refresh. Resubmitting an identical operation returns its existing
record without changes; a fully identical resubmit writes nothing at all.

A genuinely new pending triage proposal supersedes every older pending
triage proposal for the same target within the same session (see
:mod:`lexicon.triage.dedupe`), so one file keeps one actionable proposal.
"""

from __future__ import annotations

from datetime import datetime, timezone

from lexicon.capture.formats import resolve_actor
from lexicon.triage.apply import EVIDENCE_SOURCE_REPAIR, apply_record, is_retired_payload
from lexicon.triage.dedupe import (
    canonical_target,
    is_pending_triage,
    mark_superseded,
    restore_files,
    snapshot_files,
)
from lexicon.triage.logs import append_unresolved, log_rel, render_entry
from lexicon.triage.plan import (
    OP_ID_RE,
    EvaluatedOp,
    evaluate_plan,
    normalize_plan,
)
from lexicon.triage.records import dump_record, load_records, record_rel
from lexicon.vault import Vault
from lexicon.writes import vault_lock, write_session

_NO_CHANGE = {"status": "skipped", "reason": "no_changes"}


def _supersession_exempt(record: dict) -> bool:
    """Records per-file supersession must never trigger or receive.

    Retire sets are bound to their exact reviewed membership. Evidence
    source repairs are bound to their exact reviewed bullets against one
    expected revision, so several repair batches for one log may pend at
    once; approval revalidation, not supersession, marks a moved-on
    batch stale.
    """
    return record.get("change_type") in ("note_retire", "evidence_source_repair")


def _result_entry(op: EvaluatedOp) -> dict:
    if op.is_resubmission:
        record = op.existing_record or {}
        entry = {
            "id": record.get("id"),
            "change_type": record.get("change_type"),
            "target": record.get("target"),
            "summary": record.get("summary"),
        }
        successor = op.superseded_by or record.get("superseded_by")
        stored_note = record.get("self_retire_note")
        if isinstance(stored_note, str) and stored_note:
            entry["self_retire_note"] = stored_note
        if record.get("change_type") == "note_retire":
            payload = record.get("payload") or {}
            targets = list(record.get("targets") or payload.get("targets") or [])
            if not targets and record.get("target"):
                targets = [record["target"]]
            entry["targets"] = targets
            entry["target_count"] = len(targets)
    else:
        entry = {
            "id": op.op_id,
            "change_type": op.change_type,
            "target": op.target,
            "summary": op.summary,
        }
        successor = op.superseded_by
        if op.self_retire_note:
            entry["self_retire_note"] = op.self_retire_note
        if op.change_type == "note_retire":
            entry["targets"] = list(op.targets)
            entry["target_count"] = len(op.targets)
    if successor:
        entry["superseded_by"] = successor
    return entry


def _new_record(plan: dict, op: EvaluatedOp, stamped: str) -> dict | None:
    """Build the record for an evaluated op, or ``None`` when unwritable.

    Operations without a valid unique ID (a bad ID, or a repeated ID whose
    first occurrence already wrote) cannot own a record file and are skipped.
    """
    if op.is_resubmission or op.keep_existing_record or not OP_ID_RE.match(op.op_id):
        return None
    record = {
        "id": op.op_id,
        "plan_id": plan["plan_id"],
        "area": plan["area"],
        "kind": plan["kind"],
        "change_type": op.change_type,
        "target": op.target,
        "summary": op.summary,
        "sources": list(op.sources),
        "plan_sources": [dict(s) for s in plan["sources"]],
        "expected_revision": op.expected_revision,
        "payload": dict(op.payload),
        "proposed_diff": op.diff,
        "prerequisites": list(op.prerequisites),
        "status": op.status,
        "decision": dict(op.decision) if op.decision is not None else None,
        "result": dict(op.result) if op.result is not None else None,
        "errors": [dict(e) for e in op.errors],
        "created_at": stamped,
        "updated_at": stamped,
    }
    if op.submitted_by:
        record["submitted_by"] = op.submitted_by
    if op.self_retire_note:
        record["self_retire_note"] = op.self_retire_note
    if op.base_content is not None:
        # Content the proposal was reviewed against; approval rebases
        # the decision onto current content relative to this base.
        record["base_content"] = op.base_content
    if op.change_type == "note_retire":
        record["targets"] = list(op.targets)
        record["target_count"] = len(op.targets)
        record["expected_revisions"] = list(op.expected_revisions)
        # Canonical paths bound at submission; approval rechecks them
        # under the write lock so a post-review symlink swap (even to
        # an identical-content note) retires nothing.
        record["canonical_targets"] = list(op.canonical_targets) or list(op.targets)
    elif op.change_type == "idea_status" and is_retired_payload(op.payload):
        record["canonical_targets"] = list(op.canonical_targets) or (
            [op.target] if op.target else []
        )
    elif op.change_type == EVIDENCE_SOURCE_REPAIR:
        # Canonical Evidence path bound at submission; approval
        # rechecks it under the write lock so a post-review symlink
        # swap (even to an identical-content file outside the area)
        # repairs nothing.
        record["canonical_targets"] = list(op.canonical_targets) or (
            [op.target] if op.target else []
        )
    return record


def submit_plan(
    vault: Vault,
    plan: dict,
    now: datetime | None = None,
    actor: str | None = None,
) -> tuple[dict, int]:
    """Validate a plan, apply it under the vault policy, and record the pass.

    Record loading, expected-revision checks, and proposal computation all
    run under the vault write lock together with the writes, so concurrent
    submits serialize instead of overwriting each other's appends or
    claiming the same operation ID. Returns ``(result, exit_code)``; the
    exit code is 1 when any operation is invalid or stale. ``now`` fixes
    the log timestamp (default: local now).
    """
    normalized = normalize_plan(vault, plan)
    resolved_actor = resolve_actor(actor)
    moment = now or datetime.now()
    if now is None:
        eval_now = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        eval_now = now.replace(tzinfo=timezone.utc)
    else:
        eval_now = now
    with vault_lock(vault):
        existing_records = load_records(vault)
        existing = {
            record["id"]: record for record in existing_records if "id" in record
        }
        evaluated = evaluate_plan(
            vault, normalized, existing, actor=resolved_actor, eval_now=eval_now
        )

        stamped = datetime.now(timezone.utc).isoformat()
        new_records: list[dict] = []
        seen_ids: set[str] = set()
        for op in evaluated:
            record = _new_record(normalized, op, stamped)
            if record is not None and record["id"] not in seen_ids:
                seen_ids.add(record["id"])
                new_records.append(record)

        # A genuinely new pending triage proposal supersedes every older
        # pending triage proposal for the same canonical (vault-resolved)
        # target, in this same write session — in-vault symlink aliases
        # group with their real target, while each record keeps its
        # original target string. Within one plan the last pending
        # proposal per target wins. Resubmissions, stale/invalid replacements,
        # waiting/decided records, and review-kind records never trigger
        # or receive supersession here.
        superseded_existing: list[dict] = []
        superseded_by_id: dict[str, str] = {}
        if normalized["kind"] == "triage":
            # note_retire sets are bound to their exact reviewed
            # membership, so they never trigger or receive per-file
            # supersession: a newer proposal for one member must not
            # silently shrink or kill the batch awaiting approval.
            winners: dict[str, dict] = {}
            for record in new_records:
                if record.get("status") == "pending" and not _supersession_exempt(record):
                    target = canonical_target(record, vault)
                    if target is not None:
                        winners[target] = record
            for index, record in enumerate(new_records):
                if record.get("status") != "pending" or _supersession_exempt(record):
                    continue
                target = canonical_target(record, vault)
                if target is None or winners.get(target) is record:
                    continue
                successor_id = str(winners[target]["id"])
                new_records[index] = mark_superseded(record, successor_id, stamped)
                superseded_by_id[str(record["id"])] = successor_id
            new_ids = {str(record["id"]) for record in new_records}
            for record in existing_records:
                if not is_pending_triage(record) or _supersession_exempt(record):
                    continue
                if str(record.get("id")) in new_ids:
                    continue
                target = canonical_target(record, vault)
                winner = winners.get(target) if target is not None else None
                if winner is None:
                    continue
                successor_id = str(winner["id"])
                superseded_existing.append(
                    mark_superseded(record, successor_id, stamped)
                )
                superseded_by_id[str(record.get("id"))] = successor_id
            for op in evaluated:
                successor_id = superseded_by_id.get(op.op_id)
                if successor_id and op.status == "pending":
                    op.status = "superseded"
                    op.superseded_by = successor_id

        lint_findings = [
            {
                "id": op.op_id,
                "change_type": op.change_type,
                "target": op.target,
                "issues": [dict(i) for i in op.lint_issues],
            }
            for op in evaluated
            if op.lint_issues and not op.is_resubmission
        ]

        if new_records:
            log_path: str | None = log_rel(normalized["kind"], normalized["area"], moment)
            entry = append_unresolved(
                render_entry(
                    normalized["plan_id"],
                    normalized["kind"],
                    moment,
                    normalized["sources"],
                    evaluated,
                    superseded_records=[
                        {
                            "id": record.get("id"),
                            "summary": record.get("summary"),
                            "target": record.get("target"),
                            "superseded_by": record.get("superseded_by"),
                        }
                        for record in superseded_existing
                    ],
                ),
                normalized["unresolved"],
            )
            # Snapshot every record/log file this session writes so a
            # failed write restores the prior pending set before raising.
            retire_paths = [
                rel
                for op in evaluated
                if op.status == "applied" and op.self_retire_applied
                for rel in list(op.targets) + list(op.canonical_targets)
            ]
            snapshot = snapshot_files(
                vault,
                [record_rel(record["id"]) for record in new_records]
                + [
                    record_rel(str(record.get("id", "")))
                    for record in superseded_existing
                ]
                + retire_paths
                + [log_path],
            )
            try:
                with write_session(
                    vault, f"{normalized['kind']} submit {normalized['plan_id']}"
                ) as session:
                    record_by_id = {
                        str(record["id"]): record for record in new_records
                    }
                    for op in evaluated:
                        if op.status == "applied" and not op.is_resubmission:
                            if op.change_type == "note_retire" and op.self_retire_applied:
                                record = record_by_id[op.op_id]
                                applied = apply_record(
                                    vault, session, record, owner_approved=True
                                )
                                record["result"] = {
                                    "applied_paths": applied["applied_paths"],
                                    "result_revision": applied["result_revision"],
                                }
                                op.result = dict(record["result"])
                            else:
                                assert op.target is not None and op.proposed_text is not None
                                session.write_text(op.target, op.proposed_text)
                    for record in new_records:
                        session.write_text(record_rel(record["id"]), dump_record(record))
                    for record in superseded_existing:
                        session.write_text(
                            record_rel(str(record.get("id", ""))),
                            dump_record(record),
                        )
                    try:
                        previous = vault.resolve_path(log_path).read_text(encoding="utf-8")
                    except OSError:
                        previous = ""
                    if previous and not previous.endswith("\n"):
                        previous += "\n"
                    if previous.strip():
                        previous += "\n"
                    session.write_text(log_path, previous + entry)
            except Exception:
                restore_files(vault, snapshot)
                raise
            assert session.result is not None
            changed_paths = session.result["changed"]
            sync_result = session.result["sync"]
            index_result = session.result["index"]
        else:
            log_path = None
            changed_paths = []
            sync_result = dict(_NO_CHANGE)
            index_result = dict(_NO_CHANGE)

        buckets: dict[str, list[dict]] = {
            status: [] for status in (
                "applied", "pending", "superseded", "waiting", "declined",
                "duplicate", "invalid", "stale", "cancelled",
            )
        }
        for op in evaluated:
            buckets.setdefault(op.status, []).append(_result_entry(op))
        evaluated_superseded = {
            op.op_id for op in evaluated if op.status == "superseded"
        }
        for record in superseded_existing:
            if str(record.get("id")) in evaluated_superseded:
                continue
            buckets["superseded"].append(
                {
                    "id": record.get("id"),
                    "change_type": record.get("change_type"),
                    "target": record.get("target"),
                    "summary": record.get("summary"),
                    "superseded_by": record.get("superseded_by"),
                }
            )
        result = {
            "ok": not (buckets["invalid"] or buckets["stale"]),
            "plan_id": normalized["plan_id"],
            **buckets,
            "changed_paths": changed_paths,
            "lint": lint_findings,
            "log_path": log_path,
            "sync": sync_result,
            "index": index_result,
        }
        return result, 1 if (buckets["invalid"] or buckets["stale"]) else 0
