"""Plan submission: validate, apply ``auto_approve`` changes, record the pass.

All writes of one submit — applied knowledge changes, pending-item records,
and the recap/review log entry — happen in a single
:func:`~lexicon.writes.write_session`, so they land as one commit and one
index refresh. Resubmitting an identical operation returns its existing
record without changes; a fully identical resubmit writes nothing at all.
"""

from __future__ import annotations

from datetime import datetime, timezone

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


def _result_entry(op: EvaluatedOp) -> dict:
    if op.is_resubmission:
        record = op.existing_record or {}
        return {
            "id": record.get("id"),
            "change_type": record.get("change_type"),
            "target": record.get("target"),
            "summary": record.get("summary"),
        }
    return {
        "id": op.op_id,
        "change_type": op.change_type,
        "target": op.target,
        "summary": op.summary,
    }


def _new_record(plan: dict, op: EvaluatedOp, stamped: str) -> dict | None:
    """Build the record for an evaluated op, or ``None`` when unwritable.

    Operations without a valid unique ID (a bad ID, or a repeated ID whose
    first occurrence already wrote) cannot own a record file and are skipped.
    """
    if op.is_resubmission or op.keep_existing_record or not OP_ID_RE.match(op.op_id):
        return None
    return {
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
        "decision": None,
        "result": dict(op.result) if op.result is not None else None,
        "errors": [dict(e) for e in op.errors],
        "created_at": stamped,
        "updated_at": stamped,
    }


def submit_plan(
    vault: Vault, plan: dict, now: datetime | None = None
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
    moment = now or datetime.now()
    with vault_lock(vault):
        existing = {
            record["id"]: record for record in load_records(vault) if "id" in record
        }
        evaluated = evaluate_plan(vault, normalized, existing)

        stamped = datetime.now(timezone.utc).isoformat()
        new_records: list[dict] = []
        seen_ids: set[str] = set()
        for op in evaluated:
            record = _new_record(normalized, op, stamped)
            if record is not None and record["id"] not in seen_ids:
                seen_ids.add(record["id"])
                new_records.append(record)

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
                ),
                normalized["unresolved"],
            )
            with write_session(
                vault, f"{normalized['kind']} submit {normalized['plan_id']}"
            ) as session:
                for op in evaluated:
                    if op.status == "applied" and not op.is_resubmission:
                        assert op.target is not None and op.proposed_text is not None
                        session.write_text(op.target, op.proposed_text)
                for record in new_records:
                    session.write_text(record_rel(record["id"]), dump_record(record))
                try:
                    previous = vault.resolve_path(log_path).read_text(encoding="utf-8")
                except OSError:
                    previous = ""
                if previous and not previous.endswith("\n"):
                    previous += "\n"
                if previous.strip():
                    previous += "\n"
                session.write_text(log_path, previous + entry)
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
                "applied", "pending", "waiting", "declined",
                "duplicate", "invalid", "stale", "cancelled",
            )
        }
        for op in evaluated:
            buckets.setdefault(op.status, []).append(_result_entry(op))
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
