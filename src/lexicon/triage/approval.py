"""Owner approval: review pending items, approve or reject one revision.

The agent submits plans through :mod:`lexicon.triage.submit`; the owner
decides them here. :func:`list_pending` shows each waiting item with its
diff and sources. :func:`approve` revalidates and applies exactly the
submitted revision, then releases dependents. :func:`reject` records the
decision and cancels dependents. :func:`supersede` marks one pending
duplicate superseded by a verified applied replacement, even when their
targets differ. Approval never runs over MCP. The CLI
requires either interactive owner confirmation on a TTY or a signed,
one-time owner-chat attestation (see :mod:`lexicon.commands.triage`).

A pending change never alters the vault before approval, and retries never
duplicate: approving an applied record (or rejecting a rejected one) is a
no-op that changes no file or record.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

from lexicon import lint as lint_mod
from lexicon.capture.formats import resolve_actor
from lexicon.errors import LexiconError
from lexicon.triage import policy as policy_mod
from lexicon.triage import source_evidence as source_evidence_mod
from lexicon.triage.apply import (
    apply_record,
    check_repair_canonical,
    compute_proposal,
    is_evidence_repair,
    is_retirement,
    normalize_repairs,
    repair_area,
    repair_canonical_targets,
    retire_blocked_reason,
    retire_canonical_targets,
    retire_targets,
    source_link_error,
)
from lexicon.triage.dedupe import canonical_target, is_pending_triage, mark_superseded
from lexicon.triage.logs import log_rel
from lexicon.triage.records import dump_record, load_records, record_rel
from lexicon.vault import Vault
from lexicon.writes import vault_lock, write_session

_NO_CHANGE = {"status": "skipped", "reason": "no_changes"}

#: Statuses the ``pending`` list shows by default (undecided items).
OPEN_FOR_REVIEW = ("pending", "waiting")

#: Statuses an owner decision can act on.
DECIDABLE = frozenset({"pending", "waiting"})


def _skipped() -> tuple[dict, dict]:
    return dict(_NO_CHANGE), dict(_NO_CHANGE)


def _one_line(value: object) -> str:
    """Collapse ``value`` to a single whitespace-separated line."""
    return " ".join(str(value or "").split())


def _decision_record(
    decision: str,
    decided_by: str,
    stamped: str,
    note: str | None,
    attestation: dict | None,
) -> dict:
    value = {"decision": decision, "by": decided_by, "at": stamped, "note": note}
    if attestation is not None:
        value["attestation"] = dict(attestation)
    return value


def _audit_log_suffix(attestation: dict | None) -> str:
    if attestation is None:
        return ""
    quote = str(attestation["owner_quote"])
    indented = "\n".join(f"    {line}" for line in quote.split("\n"))
    if attestation.get("mode") == "source":
        return (
            f"\n  - owner source: {attestation['source_ref']}"
            f"\n  - verified approver: {attestation['approver']}"
            f"\n  - channel: {attestation['channel']}"
            f"\n  - verbatim owner quote:\n{indented}"
        )
    return (
        f"\n  - owner attestation: {attestation['evidence_id']}"
        f"\n  - verified approver: {attestation['approver']}"
        f"\n  - channel: {attestation['channel']}"
        f"\n  - owner time: {attestation['owner_time']}"
        f"\n  - verbatim owner quote:\n{indented}"
    )


def _commit_message(action: str, op_id: str, attestation: dict | None, detail: str = "") -> str:
    subject = f"{action} {op_id}{detail}"
    if attestation is None:
        return subject
    if attestation.get("mode") == "source":
        return (
            f"{subject}\n\n"
            f"Owner-source: {attestation['source_ref']}\n"
            f"Owner-approver: {attestation['approver']}\n"
            f"Owner-channel: {attestation['channel']}\n"
            f"Owner-quote:\n{attestation['owner_quote']}"
        )
    return (
        f"{subject}\n\n"
        f"Owner-attestation: {attestation['evidence_id']}\n"
        f"Owner-approver: {attestation['approver']}\n"
        f"Owner-channel: {attestation['channel']}\n"
        f"Owner-time: {attestation['owner_time']}\n"
        f"Owner-quote:\n{attestation['owner_quote']}"
    )


def _claude_transcript_root() -> Path | None:
    """Best-effort trusted transcript root for canonicalizing old records.

    Verification already resolved the path against this root, so it is
    available whenever a source attestation arrives through the CLI. A
    missing or invalid config only skips root resolution; it never
    grants or widens replay scope.
    """
    try:
        return source_evidence_mod._trusted_source_config().claude_transcript_root
    except (LexiconError, OSError, ValueError):
        return None


def _canonical_source_ref(raw: object) -> str | None:
    """Collapse equivalent spellings of one Claude message to one identity.

    Relative paths resolve against the trusted transcript root (the same
    base verification uses); absolute paths resolve directly. Resolution
    collapses dot segments and follows symlinks, so relative, absolute,
    dot-segment, and symlink forms of one transcript share a key. Other
    source kinds keep their verified reference unchanged.
    """
    if not isinstance(raw, str) or not raw:
        return None
    prefix = source_evidence_mod.CLAUDE_SOURCE_PREFIX
    if not raw.startswith(prefix):
        return raw
    try:
        path_text, message_uuid = raw.removeprefix(prefix).rsplit("#", 1)
    except ValueError:
        return raw
    if not path_text or not message_uuid:
        return raw
    candidate = Path(path_text)
    if not candidate.is_absolute():
        root = _claude_transcript_root()
        if root is None:
            return f"{prefix}{os.path.normpath(path_text)}#{message_uuid}"
        candidate = root / candidate
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        resolved = Path(os.path.normpath(str(candidate)))
    return f"{prefix}{resolved}#{message_uuid}"


def _source_key(attestation: dict) -> str | None:
    """Identify the verified source message behind an attestation, if any.

    Prefer the canonical ``source_key`` persisted during verification;
    records written before it existed fall back to deriving the same
    canonical form from their stored ``source_ref``.
    """
    raw = (
        attestation.get("source_key")
        or attestation.get("source_ref")
        or attestation.get("evidence_id")
    )
    return _canonical_source_ref(raw)


def _is_source_attestation(attestation: dict) -> bool:
    # Only the explicit source schema counts: verified source evidence
    # carries mode/source_ref, while a signed attestation carries neither
    # and may use any nonblank evidence_id, even one that starts with a
    # source prefix. Classifying by evidence_id prefix would let reused
    # signed evidence skip the global one-time check below.
    return attestation.get("mode") == "source" or bool(attestation.get("source_ref"))


def _ensure_attestation_unused(
    by_id: dict[str, dict], attestation: dict | None, op_id: str
) -> None:
    """Recheck one-time evidence while holding the vault write lock.

    Signed evidence stays one-time globally. A verified source message
    may approve each distinct proposal in a saved ask, so its replay
    scope is (source message, proposal ID): reusing that pair is a
    replay, even when the decision note changes. Source messages are
    compared by canonical identity (:func:`_source_key`), so equivalent
    spellings of one message — relative, absolute, dot-segment, or
    symlink aliases — count as the same source message.
    """
    if attestation is None:
        return
    if _is_source_attestation(attestation):
        source = _source_key(attestation)
        if source:
            prior = by_id.get(op_id) or {}
            used = ((prior.get("decision") or {}).get("attestation") or {})
            if _source_key(used) == source:
                raise LexiconError(
                    "owner_attestation_replayed",
                    "owner attestation evidence has already been used",
                )
        return
    evidence_id = attestation.get("evidence_id")
    for prior in by_id.values():
        used = ((prior.get("decision") or {}).get("attestation") or {}).get("evidence_id")
        if used == evidence_id:
            raise LexiconError(
                "owner_attestation_replayed",
                "owner attestation evidence has already been used",
            )


def _parse_moment(value: object) -> datetime | None:
    normalized = source_evidence_mod.normalize_source_time(value)
    if not normalized:
        return None
    try:
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def _ensure_ask_answers(record: dict, attestation: dict | None) -> None:
    """Prove a verified source reply answers this record's recorded ask.

    Only source-mode attestations are bound: the verified words must come
    strictly after the ask stored on this exact pending revision. No ask,
    an unparseable ask time, or a source message whose timestamp is
    missing/unparseable refuses fail-closed — the reply cannot be shown
    to answer an ask for this proposal. Signed-channel attestations and
    interactive TTY decisions keep their existing paths.
    """
    if attestation is None or not _is_source_attestation(attestation):
        return
    op_id = record.get("id")
    ask = record.get("ask")
    ask_at = _parse_moment(ask.get("at")) if isinstance(ask, dict) else None
    if ask_at is None:
        raise LexiconError(
            "owner_ask_missing",
            f"{op_id} has no recorded owner ask; "
            "record one with `lexicon triage ask` before deciding it",
        )
    owner_at = _parse_moment(attestation.get("owner_time"))
    if owner_at is None:
        raise LexiconError(
            "owner_message_time_unknown",
            f"verified source message for {op_id} carries no timestamp, "
            "so it cannot be shown to answer the ask",
        )
    if owner_at <= ask_at:
        raise LexiconError(
            "owner_reply_before_ask",
            f"verified owner message for {op_id} is not later than its ask",
        )


def record_ask(
    vault: Vault,
    op_ids: list[str],
    recommend: str,
    actor: str | None = None,
    now: datetime | None = None,
) -> tuple[dict, int]:
    """Record an owner ask on each named pending record, under the lock.

    The ask stamps Lexicon's clock (UTC), the recommendation put to the
    owner (``approve`` or ``reject``), and the asking actor
    (``--actor``/``LEXICON_ACTOR``, else ``agent``). Every named record
    must exist and be pending/waiting; any failure raises and writes
    nothing, so a batch ask is all-or-nothing. A new revision is a new
    record and starts with no ask — the ask never carries over.
    ``now`` fixes the ask timestamp (default: UTC now).
    """
    if recommend not in ("approve", "reject"):
        raise LexiconError(
            "invalid_recommendation",
            f"--recommend must be approve or reject, got {recommend!r}",
        )
    if not op_ids:
        raise LexiconError("invalid_ask", "at least one proposal id is required")
    asking_actor = resolve_actor(actor) or "agent"
    if now is None:
        moment = datetime.now(timezone.utc)
    elif now.tzinfo is None:
        moment = now.replace(tzinfo=timezone.utc)
    else:
        moment = now.astimezone(timezone.utc)
    stamped = moment.isoformat()
    ask = {"at": stamped, "recommend": recommend, "by": asking_actor}
    with vault_lock(vault):
        by_id = {r["id"]: r for r in load_records(vault) if "id" in r}
        records: list[dict] = []
        for op_id in op_ids:
            record = by_id.get(op_id)
            if record is None:
                raise LexiconError("not_found", f"no such approval item: {op_id}")
            if record.get("status") not in DECIDABLE:
                raise LexiconError(
                    "not_pending",
                    f"{op_id} is {record.get('status')}, not pending approval",
                )
            records.append(record)
        with write_session(vault, f"triage ask {', '.join(op_ids)}") as session:
            for record in records:
                record["ask"] = dict(ask)
                record["updated_at"] = stamped
                session.write_text(record_rel(str(record["id"])), dump_record(record))
        assert session.result is not None
        return {
            "ok": True,
            "action": "ask",
            "asked": [
                {"id": str(record["id"]), "ask": dict(ask)} for record in records
            ],
            "sync": session.result["sync"],
            "index": session.result["index"],
        }, 0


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
                "ask": record.get("ask"),
            }
        )
    items.sort(key=lambda item: str(item["id"]))
    return {"ok": True, "items": items}


def _new_errors(vault: Vault, target: str, before: str | None, after: str) -> list[dict]:
    """Error-level lint issues the proposal adds over the current content."""
    proposed = [i for i in lint_mod.lint_text(vault, target, after) if i["level"] == "error"]
    if not proposed:
        return []
    baseline = {
        (i["level"], i["path"], i["line"], i["code"], i["message"])
        for i in lint_mod.lint_text(vault, target, before or "")
        if i["level"] == "error"
    }
    return [
        i
        for i in proposed
        if (i["level"], i["path"], i["line"], i["code"], i["message"]) not in baseline
    ]


def _revalidate(vault: Vault, record: dict, by_id: dict[str, dict]) -> list[dict]:
    """Check a record is still applicable; every failure is returned.

    The target's current revision must equal ``expected_revision``, every
    prerequisite must be ``applied``, and the proposal must introduce no
    error-level lint findings (absolute for edits, new-over-baseline for
    evidence appends, matching submit).
    """
    errors: list[dict] = []
    prerequisites = record.get("prerequisites") or []
    unmet = sorted(p for p in prerequisites if by_id.get(p, {}).get("status") != "applied")
    if unmet:
        errors.append(
            {
                "code": "prerequisites_not_applied",
                "message": f"prerequisites not applied: {', '.join(unmet)}",
            }
        )
    target = record.get("target")
    change_type = record.get("change_type")
    if change_type == "note_retire":
        # The decision binds the whole fixed set: recheck every member's
        # protection (lexical and canonical, so a post-submission swap to
        # a protected note or an escaping symlink fails) and expected
        # revision under the write lock. Any failure leaves the entire
        # set untouched — a stale member prevents every deletion.
        payload = record.get("payload") or {}
        targets = retire_targets(record)
        revisions = payload.get("expected_revisions")
        if not isinstance(revisions, list) or len(revisions) != len(targets):
            revisions = [record.get("expected_revision")] * len(targets)
        canonicals = retire_canonical_targets(record)
        for rel, expected, bound in zip(targets, revisions, canonicals, strict=True):
            blocked = retire_blocked_reason(vault, rel)
            if blocked is not None:
                errors.append({"code": "protected_target", "message": blocked})
                continue
            # Canonical identity bound at submission: a member swapped
            # for a symlink to an unlisted note can still match its
            # expected revision when the bytes are identical, so the
            # content hash alone must never authorize the deletion.
            try:
                current_canonical = vault.canonical_rel(rel)
            except LexiconError as exc:
                errors.append({"code": exc.code, "message": f"{rel}: {exc.message}"})
                continue
            if current_canonical != bound:
                errors.append(
                    {
                        "code": "stale",
                        "message": (
                            f"{rel}: canonical path changed from {bound} "
                            f"to {current_canonical}"
                        ),
                    }
                )
                continue
            try:
                found = vault.revision(rel)
            except LexiconError as exc:
                errors.append({"code": exc.code, "message": f"{rel}: {exc.message}"})
                continue
            if expected != found:
                errors.append(
                    {
                        "code": "stale",
                        "message": f"{rel}: expected revision {expected}, found {found}",
                    }
                )
        return errors
    current: str | None = None
    revision_ok = True
    if target is not None:
        path = vault.resolve_path(str(target))
        found = vault.revision(str(target))
        if record.get("expected_revision") != found:
            errors.append(
                {
                    "code": "stale",
                    "message": (
                        f"expected revision {record.get('expected_revision')}, "
                        f"found {found}"
                    ),
                }
            )
            revision_ok = False
        if is_retirement(change_type, record.get("payload") or {}):
            # A retiring idea_status binds its canonical path exactly
            # like note_retire: identical bytes behind a swapped
            # symlink must never authorize deleting the unlisted file.
            bound = retire_canonical_targets(record)
            try:
                current_canonical = vault.canonical_rel(str(target))
            except LexiconError as exc:
                errors.append({"code": exc.code, "message": exc.message})
                revision_ok = False
            else:
                if bound and current_canonical != bound[0]:
                    errors.append(
                        {
                            "code": "stale",
                            "message": (
                                f"{target}: canonical path changed from "
                                f"{bound[0]} to {current_canonical}"
                            ),
                        }
                    )
                    revision_ok = False
        if is_evidence_repair(change_type):
            # A repair binds its canonical Evidence path exactly like a
            # retirement binds its members: identical bytes behind a
            # swapped symlink must never authorize writing the unlisted
            # file, and the bound path must stay inside Evidence/<area>/.
            bound = repair_canonical_targets(record)
            try:
                check_repair_canonical(
                    vault,
                    str(target),
                    bound[0] if bound else "",
                    repair_area(record),
                )
            except LexiconError as exc:
                errors.append({"code": exc.code, "message": exc.message})
                revision_ok = False
        try:
            current = path.read_text(encoding="utf-8") if path.is_file() else None
        except OSError:
            current = None
    if target is not None and revision_ok and change_type not in (None, "decline"):
        proposed = None
        source_ok = True
        if is_evidence_repair(change_type):
            # Revalidate the supplied source at approval time, exactly as
            # submission did: the link must still resolve uniquely to one
            # of this record's declared sources.
            try:
                repairs = normalize_repairs((record.get("payload") or {}).get("repairs"))
            except LexiconError as exc:
                errors.append({"code": exc.code, "message": exc.message})
                source_ok = False
            else:
                for repair in repairs:
                    problem = source_link_error(
                        vault,
                        str(target),
                        repair["source_link"],
                        list(record.get("sources") or []),
                    )
                    if problem is not None:
                        errors.append({"code": "bad_source_link", "message": problem})
                        source_ok = False
        if source_ok:
            try:
                proposed = compute_proposal(
                    str(change_type), dict(record.get("payload") or {}), current, str(target)
                )
            except LexiconError as exc:
                errors.append({"code": exc.code, "message": exc.message})
                proposed = None
        if proposed is not None:
            if change_type in ("new_evidence", "evidence_source_repair"):
                issues = _new_errors(vault, str(target), current, proposed)
            else:
                issues = [
                    i
                    for i in lint_mod.lint_text(vault, str(target), proposed)
                    if i["level"] == "error"
                ]
            for issue in issues:
                where = issue["path"] + (
                    f":{issue['line']}" if issue["line"] is not None else ""
                )
                errors.append(
                    {"code": "lint_failed", "message": f"{issue['code']} {where} — {issue['message']}"}
                )
    return errors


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


def _not_pending(action: str, record: dict) -> tuple[dict, int]:
    status = record.get("status")
    op_id = record.get("id")
    sync_result, index_result = _skipped()
    return {
        "ok": False,
        "action": action,
        "id": op_id,
        "status": status,
        "decision": record.get("decision"),
        "reason": "not_pending",
        "error": {
            "code": "not_pending",
            "message": f"{op_id} is {status}, not pending approval",
        },
        "applied_paths": [],
        "cancelled": [],
        "released": [],
        "log_path": None,
        "sync": sync_result,
        "index": index_result,
    }, 1


def approve(
    vault: Vault,
    op_id: str,
    decided_by: str,
    note: str | None = None,
    now: datetime | None = None,
    attestation: dict | None = None,
) -> tuple[dict, int]:
    """Approve one pending item: revalidate and apply exactly that revision.

    On success the record becomes ``applied`` and waiting dependents whose
    prerequisites are now all applied are released (auto policy applies
    them, require policy moves them to ``pending``; a retiring
    ``idea_status`` always moves to ``pending`` so only its own owner
    approval can delete the note). When revalidation
    fails the record becomes ``stale`` — no knowledge file is written —
    and the result carries ``returned_to_agent: true`` with exit 1.
    Approving an applied record is a no-op; approving anything else that
    is not pending or waiting exits 1 with ``not_pending``. ``now`` fixes
    the log timestamp (default: local now).
    """
    moment = now or datetime.now()
    with vault_lock(vault):
        by_id = {r["id"]: r for r in load_records(vault) if "id" in r}
        _ensure_attestation_unused(by_id, attestation, op_id)
        record = by_id.get(op_id)
        if record is None:
            raise LexiconError("not_found", f"no such approval item: {op_id}")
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
                "sync": sync_result,
                "index": index_result,
            }, 0
        if record.get("status") not in DECIDABLE:
            return _not_pending("approve", record)

        _ensure_ask_answers(record, attestation)
        errors = _revalidate(vault, record, by_id)
        stamped = datetime.now(timezone.utc).isoformat()
        decision = _decision_record("approved", decided_by, stamped, note, attestation)
        if errors:
            reason = str(errors[0]["code"])
            record["status"] = "stale"
            record["decision"] = decision
            record.setdefault("errors", []).extend(errors)
            record["updated_at"] = stamped
            stamp = moment.strftime("%Y-%m-%d %H:%M")
            detail = _one_line(f"{errors[0]['code']}: {errors[0]['message']}")
            line = f"- {stamp} stale {op_id} by {decided_by}: {detail}"
            if note:
                line += f" — note: {_one_line(note)}"
            line += _audit_log_suffix(attestation)
            message = _commit_message("approve", op_id, attestation, " (stale)")
            with write_session(vault, message) as session:
                session.write_text(record_rel(op_id), dump_record(record))
                log_path = _append_log_line(session, vault, record, moment, line)
            assert session.result is not None
            return {
                "ok": False,
                "action": "approve",
                "id": op_id,
                "status": "stale",
                "decision": decision,
                "reason": reason,
                "errors": errors,
                "returned_to_agent": True,
                "applied_paths": [],
                "cancelled": [],
                "released": [],
                "log_path": log_path,
                "sync": session.result["sync"],
                "index": session.result["index"],
            }, 1

        with write_session(vault, _commit_message("approve", op_id, attestation)) as session:
            applied = apply_record(vault, session, record, owner_approved=True)
            record["status"] = "applied"
            record["decision"] = decision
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
                        release_errors = _revalidate(vault, candidate, by_id)
                        if release_errors:
                            candidate["status"] = "stale"
                            candidate.setdefault("errors", []).extend(release_errors)
                        else:
                            auto = apply_record(vault, session, candidate)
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
            line += _audit_log_suffix(attestation)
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


def reject(
    vault: Vault,
    op_id: str,
    decided_by: str,
    note: str | None = None,
    now: datetime | None = None,
    attestation: dict | None = None,
) -> tuple[dict, int]:
    """Reject one pending item and cancel its dependents transitively.

    The proposed knowledge change stays unapplied: only the record and the
    decision log line are written. Rejecting a rejected record is a no-op;
    rejecting anything that is not pending or waiting exits 1 with
    ``not_pending``. ``now`` fixes the log timestamp (default: local now).
    """
    moment = now or datetime.now()
    with vault_lock(vault):
        by_id = {r["id"]: r for r in load_records(vault) if "id" in r}
        _ensure_attestation_unused(by_id, attestation, op_id)
        record = by_id.get(op_id)
        if record is None:
            raise LexiconError("not_found", f"no such approval item: {op_id}")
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
                "sync": sync_result,
                "index": index_result,
            }, 0
        if record.get("status") not in DECIDABLE:
            return _not_pending("reject", record)

        _ensure_ask_answers(record, attestation)
        stamped = datetime.now(timezone.utc).isoformat()
        decision = _decision_record("rejected", decided_by, stamped, note, attestation)
        record["status"] = "rejected"
        record["decision"] = decision
        record["updated_at"] = stamped
        cancelled: list[str] = []
        for dependent_id in _transitive_dependents(by_id, op_id):
            dependent = by_id[dependent_id]
            if dependent.get("status") not in DECIDABLE:
                continue
            dependent["status"] = "cancelled"
            dependent.setdefault("errors", []).append(
                {
                    "code": "cancelled",
                    "message": f"prerequisite {op_id} was rejected",
                }
            )
            dependent["updated_at"] = stamped
            cancelled.append(dependent_id)
        stamp = moment.strftime("%Y-%m-%d %H:%M")
        line = (
            f"- {stamp} rejected {op_id} by {decided_by}: "
            f"{_one_line(record.get('summary'))}"
        )
        if note:
            line += f" — note: {_one_line(note)}"
        if cancelled:
            line += f" — cancelled: {', '.join(cancelled)}"
        line += _audit_log_suffix(attestation)
        with write_session(vault, _commit_message("reject", op_id, attestation)) as session:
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
            "sync": session.result["sync"],
            "index": session.result["index"],
        }, 0


def withdraw(
    vault: Vault,
    op_id: str,
    actor: str | None = None,
    note: str | None = None,
    now: datetime | None = None,
) -> tuple[dict, int]:
    """Withdraw the caller's own submitted record without owner attestation.

    Allowed when the record is ``pending``/``waiting``/``invalid``/``stale``
    and its ``submitted_by`` equals the caller's actor, or when a legacy
    record has no ``submitted_by`` and is ``invalid``/``stale`` (such
    records never reached the owner as decidable items and never changed
    the vault). On success the record is ``cancelled`` with a ``withdrawn``
    error and decision, waiting/pending dependents are cancelled
    transitively like :func:`reject`, and one recap line is appended; no
    knowledge file is touched. Any other case exits 1 with
    ``not_withdrawable`` and changes nothing. Withdrawing an
    already-withdrawn record is a no-op with exit 0. ``now`` fixes the
    log timestamp (default: local now).
    """
    moment = now or datetime.now()
    caller = resolve_actor(actor)
    with vault_lock(vault):
        by_id = {r["id"]: r for r in load_records(vault) if "id" in r}
        record = by_id.get(op_id)
        if record is None:
            raise LexiconError("not_found", f"no such approval item: {op_id}")
        stored_decision = record.get("decision") or {}
        stored_errors = record.get("errors") or []
        already_withdrawn = record.get("status") == "cancelled" and (
            stored_decision.get("action") == "withdrawn"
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
                "sync": sync_result,
                "index": index_result,
            }, 0
        submitted_by = record.get("submitted_by")
        has_submitter = isinstance(submitted_by, str) and submitted_by != ""
        status = record.get("status")
        if has_submitter:
            allowed = (
                status in ("pending", "waiting", "invalid", "stale")
                and caller is not None
                and submitted_by == caller
            )
        else:
            allowed = status in ("invalid", "stale")
        if not allowed:
            sync_result, index_result = _skipped()
            return {
                "ok": False,
                "action": "withdraw",
                "id": op_id,
                "status": status,
                "decision": record.get("decision"),
                "reason": "not_withdrawable",
                "error": {
                    "code": "not_withdrawable",
                    "message": f"{op_id} is not withdrawable (status {status})",
                },
                "applied_paths": [],
                "cancelled": [],
                "released": [],
                "log_path": None,
                "sync": sync_result,
                "index": index_result,
            }, 1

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
        record["status"] = "cancelled"
        record["decision"] = decision
        record.setdefault("errors", []).append(
            {"code": "withdrawn", "message": f"withdrawn by {decided_by}"}
        )
        record["updated_at"] = stamped
        cancelled: list[str] = []
        for dependent_id in _transitive_dependents(by_id, op_id):
            dependent = by_id[dependent_id]
            if dependent.get("status") not in DECIDABLE:
                continue
            dependent["status"] = "cancelled"
            dependent.setdefault("errors", []).append(
                {
                    "code": "cancelled",
                    "message": f"prerequisite {op_id} was withdrawn",
                }
            )
            dependent["updated_at"] = stamped
            cancelled.append(dependent_id)
        stamp = moment.strftime("%Y-%m-%d %H:%M")
        line = (
            f"- {stamp} withdrawn {op_id} by {decided_by}: "
            f"{_one_line(record.get('summary'))}"
        )
        if note:
            line += f" — note: {_one_line(note)}"
        if cancelled:
            line += f" — cancelled: {', '.join(cancelled)}"
        with write_session(vault, f"withdraw {op_id}") as session:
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
            "sync": session.result["sync"],
            "index": session.result["index"],
        }, 0


def _is_related_replacement(record: dict, replacement: dict, vault: Vault) -> bool:
    """Whether an applied record can legitimately replace ``record``.

    Being applied is not enough: an applied record from another area or
    workflow must never retire this proposal. A replacement is related
    when it targets the same canonical file (the mechanical dedupe rule),
    or — for the cross-target case this explicit path exists for — when
    it shares the record's kind and area and was built from a common
    source or plan. Anything else is unrelated and changes nothing.
    """
    target = canonical_target(record, vault)
    if target is not None and target == canonical_target(replacement, vault):
        return True
    kind = record.get("kind")
    if not isinstance(kind, str) or not kind or replacement.get("kind") != kind:
        return False
    area = str(record.get("area") or "").strip().lower()
    if not area or area != str(replacement.get("area") or "").strip().lower():
        return False
    plan_id = record.get("plan_id")
    if isinstance(plan_id, str) and plan_id and plan_id == replacement.get("plan_id"):
        return True
    sources = {
        source
        for source in record.get("sources") or []
        if isinstance(source, str) and source
    }
    replacement_sources = {
        source
        for source in replacement.get("sources") or []
        if isinstance(source, str) and source
    }
    return bool(sources & replacement_sources)


def supersede(
    vault: Vault,
    op_id: str,
    decided_by: str,
    replacement_id: str,
    note: str | None = None,
    now: datetime | None = None,
    attestation: dict | None = None,
) -> tuple[dict, int]:
    """Supersede one pending triage proposal by a verified applied record.

    The automatic supersession paths only group proposals by target, so a
    pending duplicate whose target differs from the applied replacement's
    target stays actionable forever. This explicit owner decision closes
    that gap: under the vault lock the replacement must exist, be
    ``applied``, and be related to the duplicate (see
    :func:`_is_related_replacement`) — a missing, unapplied, or unrelated
    replacement raises and changes nothing — and only a pending triage
    record is marked, exactly as the mechanical paths mark it
    (``status``/``superseded_by``/
    ``superseded_at``), plus a ``superseded`` decision record carrying the
    authorizer, note, and attestation. An attestation, when present, must
    be bound to this exact ``replacement_id`` (see
    :mod:`lexicon.triage.attestation`); evidence issued for another
    replacement — or carrying no replacement binding at all — raises
    ``invalid_owner_attestation`` and changes nothing. Waiting dependents are left
    waiting: their prerequisite check still fails closed because a
    superseded prerequisite is never ``applied``. Repeating the same
    supersession is a no-op; a different replacement after the fact is an
    error, so the audit trail is never rewritten. ``now`` fixes the log
    timestamp (default: local now).
    """
    moment = now or datetime.now()
    with vault_lock(vault):
        by_id = {r["id"]: r for r in load_records(vault) if "id" in r}
        if (
            attestation is not None
            and attestation.get("replacement_id") != replacement_id
        ):
            raise LexiconError(
                "invalid_owner_attestation",
                "owner attestation does not match replacement_id",
            )
        _ensure_attestation_unused(by_id, attestation, op_id)
        record = by_id.get(op_id)
        if record is None:
            raise LexiconError("not_found", f"no such approval item: {op_id}")
        if replacement_id == op_id:
            raise LexiconError(
                "invalid_replacement", "a proposal cannot supersede itself"
            )
        replacement = by_id.get(replacement_id)
        if replacement is None:
            raise LexiconError(
                "replacement_not_found",
                f"no such replacement record: {replacement_id}",
            )
        if replacement.get("status") != "applied":
            raise LexiconError(
                "replacement_not_applied",
                f"replacement {replacement_id} is "
                f"{replacement.get('status')}, not applied",
            )
        if not _is_related_replacement(record, replacement, vault):
            raise LexiconError(
                "unrelated_replacement",
                f"replacement {replacement_id} is unrelated to {op_id}",
            )
        if record.get("status") == "superseded":
            if record.get("superseded_by") == replacement_id:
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
                    "sync": sync_result,
                    "index": index_result,
                }, 0
            raise LexiconError(
                "already_superseded",
                f"{op_id} already superseded by {record.get('superseded_by')}",
            )
        if not is_pending_triage(record):
            result, code = _not_pending("supersede", record)
            result["superseded_by"] = record.get("superseded_by")
            return result, code

        stamped = datetime.now(timezone.utc).isoformat()
        decision = _decision_record("superseded", decided_by, stamped, note, attestation)
        marked = mark_superseded(record, replacement_id, stamped)
        marked["decision"] = decision
        if note:
            marked["superseded_reason"] = note
        stamp = moment.strftime("%Y-%m-%d %H:%M")
        line = f"- {stamp} superseded {op_id} by {replacement_id} by {decided_by}"
        if note:
            line += f": {_one_line(note)}"
        line += _audit_log_suffix(attestation)
        message = _commit_message(
            "supersede", op_id, attestation, f" by {replacement_id}"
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
            "sync": session.result["sync"],
            "index": session.result["index"],
        }, 0
