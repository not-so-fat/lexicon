"""``lexicon triage``: queue, submit, decisions, and decision history.

Decisions (approve / reject / retire via approval / supersede /
withdraw) apply immediately for any actor and are recorded in the
audit trail: ``--owner-quote``, ``--source`` and ``--channel`` are
optional metadata stored exactly as supplied, and ``--note`` joins
them. Nothing verifies evidence or blocks a decision; every decision
commit is reversible with ``git revert``, and ``triage history``
shows who decided what, when, with the resulting vault commit.
"""

from __future__ import annotations

import getpass
import sys

from lexicon.capture.formats import resolve_actor
from lexicon.errors import LexiconError
from lexicon.triage.approval import (
    approve,
    decision_history,
    list_pending,
    reject,
    supersede,
    withdraw,
)
from lexicon.triage.dedupe import dedupe_pending
from lexicon.triage.plan import parse_plan
from lexicon.triage.queue import build_queue
from lexicon.triage.records import read_record
from lexicon.triage.submit import submit_plan
from lexicon.vault import resolve_root

CHANNELS = ("leader-chat", "huddo", "claude-transcript")
DECISION_HELP = (
    "Decisions apply immediately and are recorded in `triage history`; "
    "--owner-quote/--source/--note are audit metadata, stored as supplied."
)


def register(subparsers) -> None:
    parser = subparsers.add_parser("triage", help="Triage queue, plan submit, and approval.")
    parser.add_argument(
        "--owner-quote", dest="triage_owner_quote", default=None,
        help="Verbatim owner words for a signed chat-attested decision.",
    )
    parser.add_argument(
        "--channel", dest="triage_channel", choices=CHANNELS, default=None,
        help="Authenticated owner chat channel for --owner-quote.",
    )
    parser.add_argument(
        "--source", dest="triage_source", default=None,
        help="Verified owner message source for --owner-quote.",
    )
    nested = parser.add_subparsers(dest="triage_command", metavar="triage-command")
    nested.required = True
    queue_parser = nested.add_parser("queue", help="List source revisions awaiting triage.")
    queue_parser.add_argument("--area", default=None, help="Limit to one area slug.")
    queue_parser.set_defaults(func=run_queue)
    submit_parser = nested.add_parser("submit", help="Validate and apply a plan file (or - for stdin).")
    submit_parser.add_argument("plan", help="Plan JSON file, or - for stdin.")
    submit_parser.add_argument(
        "--actor", default=None,
        help="Submitter actor recorded as submitted_by "
        "(default: LEXICON_ACTOR).",
    )
    submit_parser.set_defaults(func=run_submit)
    withdraw_parser = nested.add_parser(
        "withdraw",
        help="Withdraw your own submitted item (no owner approval).",
        description=(
            "Cancel your own pending, waiting, invalid, or stale record "
            "(or a legacy invalid/stale record with no submitted_by). "
            "No knowledge file changes."
        ),
    )
    withdraw_parser.add_argument("id", help="Approval item ID.")
    withdraw_parser.add_argument(
        "--actor", default=None,
        help="Caller actor (default: LEXICON_ACTOR).",
    )
    withdraw_parser.add_argument("--note", default=None, help="Decision note for the log.")
    withdraw_parser.add_argument("--owner-quote", default=None, help="Owner words recorded with the decision.")
    withdraw_parser.add_argument("--channel", choices=CHANNELS, default=None, help="Owner chat channel recorded with the decision.")
    withdraw_parser.add_argument("--source", default=None, help="Owner message source recorded with the decision.")
    withdraw_parser.set_defaults(func=run_withdraw)
    pending_parser = nested.add_parser(
        "pending", help="List approval items with proposed diffs and sources."
    )
    pending_parser.add_argument("--area", default=None, help="Limit to one area slug.")
    pending_parser.add_argument(
        "--all", dest="include_all", action="store_true",
        help="Include resolved records, not just pending and waiting ones.",
    )
    pending_parser.set_defaults(func=run_pending)
    dedupe_parser = nested.add_parser(
        "dedupe",
        help="Supersede older duplicate pending triage proposals per file "
        "(dry run unless --apply).",
    )
    dedupe_parser.add_argument(
        "--apply", action="store_true",
        help="Write the supersessions; without it, only preview them.",
    )
    dedupe_parser.set_defaults(func=run_dedupe)
    history_parser = nested.add_parser(
        "history",
        help="Show the decision audit trail (time, actor, action, record, "
        "supplied quote/source/note, resulting vault commit).",
    )
    history_parser.add_argument("id", nargs="?", default=None, help="Limit to one approval item ID.")
    history_parser.set_defaults(func=run_history)
    approve_parser = nested.add_parser(
        "approve",
        help=f"Approve a pending change. {DECISION_HELP}",
        description=(
            "Apply the proposal to the target's current content (rebased, "
            f"preserving intervening edits). {DECISION_HELP}"
        ),
    )
    approve_parser.add_argument("id", help="Approval item ID.")
    approve_parser.add_argument("--note", default=None, help="Decision note for the log.")
    approve_parser.add_argument(
        "--actor", default=None,
        help="Deciding actor recorded in the audit trail (default: LEXICON_ACTOR).",
    )
    approve_parser.add_argument(
        "--owner-quote", default=None,
        help="Verbatim owner words, recorded as supplied.",
    )
    approve_parser.add_argument(
        "--channel", choices=CHANNELS, default=None,
        help="Owner chat channel, recorded as supplied.",
    )
    approve_parser.add_argument(
        "--source", default=None,
        help="Owner message source (e.g. claude-transcript:<path>#<uuid> or huddo:<room>/<message-id>), recorded as supplied.",
    )
    approve_parser.add_argument(
        "--yes", action="store_true",
        help="Accepted for compatibility; decisions apply without a prompt.",
    )
    approve_parser.set_defaults(func=run_approve)
    reject_parser = nested.add_parser(
        "reject",
        help=f"Reject a pending change. {DECISION_HELP}",
        description=(
            "Record a rejection and cancel dependents. The proposed knowledge "
            f"change stays unapplied. {DECISION_HELP}"
        ),
    )
    reject_parser.add_argument("id", help="Approval item ID.")
    reject_parser.add_argument("--note", default=None, help="Decision note for the log.")
    reject_parser.add_argument(
        "--actor", default=None,
        help="Deciding actor recorded in the audit trail (default: LEXICON_ACTOR).",
    )
    reject_parser.add_argument(
        "--owner-quote", default=None,
        help="Verbatim owner words, recorded as supplied.",
    )
    reject_parser.add_argument(
        "--channel", choices=CHANNELS, default=None,
        help="Owner chat channel, recorded as supplied.",
    )
    reject_parser.add_argument(
        "--source", default=None,
        help="Owner message source, recorded as supplied.",
    )
    reject_parser.add_argument(
        "--yes", action="store_true",
        help="Accepted for compatibility; decisions apply without a prompt.",
    )
    reject_parser.set_defaults(func=run_reject)
    supersede_parser = nested.add_parser(
        "supersede",
        help=f"Supersede a pending duplicate by a replacement record. {DECISION_HELP}",
        description=(
            "Mark a triage proposal superseded by an existing record. "
            f"{DECISION_HELP}"
        ),
    )
    supersede_parser.add_argument("id", help="Approval item ID to supersede.")
    supersede_parser.add_argument(
        "--by", dest="replacement_id", required=True,
        help="Applied record ID that replaces the duplicate.",
    )
    supersede_parser.add_argument("--note", default=None, help="Decision note for the log.")
    supersede_parser.add_argument(
        "--actor", default=None,
        help="Deciding actor recorded in the audit trail (default: LEXICON_ACTOR).",
    )
    supersede_parser.add_argument(
        "--owner-quote", default=None,
        help="Verbatim owner words, recorded as supplied.",
    )
    supersede_parser.add_argument(
        "--channel", choices=CHANNELS, default=None,
        help="Owner chat channel, recorded as supplied.",
    )
    supersede_parser.add_argument(
        "--source", default=None,
        help="Owner message source, recorded as supplied.",
    )
    supersede_parser.add_argument(
        "--yes", action="store_true",
        help="Accepted for compatibility; decisions apply without a prompt.",
    )
    supersede_parser.set_defaults(func=run_supersede)


def run_queue(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    return build_queue(vault, area=args.area), 0


def run_submit(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    if args.plan == "-":
        raw = sys.stdin.read()
    else:
        try:
            with open(args.plan, encoding="utf-8") as fh:
                raw = fh.read()
        except OSError as exc:
            raise LexiconError("not_found", f"cannot read plan file: {args.plan}") from exc
    return submit_plan(vault, parse_plan(raw), actor=getattr(args, "actor", None))


def run_withdraw(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    return withdraw(
        vault,
        args.id,
        actor=getattr(args, "actor", None),
        note=getattr(args, "note", None),
        owner_quote=_supplied(args, "owner_quote"),
        source=_supplied(args, "source"),
        channel=_supplied(args, "channel"),
    )


def run_pending(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    return list_pending(vault, area=args.area, include_all=args.include_all), 0


def run_dedupe(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    return dedupe_pending(vault, apply=args.apply)


def run_history(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    return decision_history(vault, op_id=getattr(args, "id", None)), 0


def _supplied(args, name: str):
    """Subcommand value if given, else the ``lexicon triage``-level value."""
    value = getattr(args, name, None)
    if value is not None:
        return value
    return getattr(args, f"triage_{name}", None)


def _audit_metadata(args) -> dict:
    """Optional quote/source/channel recorded exactly as supplied."""
    return {
        key: value
        for key, value in {
            "owner_quote": _supplied(args, "owner_quote"),
            "source": _supplied(args, "source"),
            "channel": _supplied(args, "channel"),
        }.items()
        if value
    }


def _decide(args, verb: str, decide) -> tuple[dict, int]:
    """Apply a decision immediately; evidence is audit metadata only."""
    vault = resolve_root(explicit=args.root)
    actor = resolve_actor(getattr(args, "actor", None)) or getpass.getuser()
    return decide(
        vault,
        args.id,
        actor,
        note=getattr(args, "note", None),
        audit=_audit_metadata(args),
    )


def run_approve(args) -> tuple[dict, int]:
    return _decide(args, "approve", approve)


def run_reject(args) -> tuple[dict, int]:
    return _decide(args, "reject", reject)


def run_supersede(args) -> tuple[dict, int]:
    return _decide(
        args,
        "supersede",
        lambda vault, oid, by, note=None, audit=None: supersede(
            vault,
            oid,
            by,
            args.replacement_id,
            note=note,
            audit=audit,
        ),
    )


def _render_queue(result: dict) -> str:
    lines = []
    scope = result["area"] or "all areas"
    lines.append(f"triage queue ({scope}): {len(result['queue'])} item(s)")
    for item in result["queue"]:
        lines.append(
            f"- [{item['status']}] {item['path']} — {item['title']} "
            f"({item['kind']}, {item['date']})"
        )
    synthesis = result.get("synthesis")
    if synthesis is not None:
        stamp = synthesis["synthesized"] or "no synthesized: stamp"
        lines.append(f"synthesis: {synthesis['synthesis_file'] or '(none)'} — {stamp}")
        if synthesis["newest_evidence"]:
            lines.append(f"newest evidence: {synthesis['newest_evidence']}")
        if synthesis["stale"]:
            lines.append("STALE — rewrite the synthesis or defer explicitly")
        for entry in synthesis["new_evidence"]:
            lines.append(
                f"  {entry['path']} — {entry['new_bullets']} new bullet(s)"
            )
    lines.append(f"pending approvals: {result['pending_count']}")
    return "\n".join(lines)


def _render_submit(result: dict) -> str:
    lines = [f"plan {result['plan_id']}: {'ok' if result['ok'] else 'needs attention'}"]
    for key in ("applied", "pending", "superseded", "waiting", "declined", "duplicate", "invalid", "stale", "cancelled"):
        entries = result.get(key) or []
        if entries:
            lines.append(f"{key} ({len(entries)}):")
            for entry in entries:
                line = f"  {entry['id']} [{entry['change_type']}] {entry['summary']}"
                if entry.get("change_type") == "note_retire":
                    line += f" ({entry.get('target_count', 0)} target(s))"
                if entry.get("superseded_by"):
                    line += f" (superseded by {entry['superseded_by']})"
                if entry.get("self_retire_note"):
                    line += f" ({entry['self_retire_note']})"
                lines.append(line)
    if result["changed_paths"]:
        lines.append("changed:")
        lines.extend(f"  {rel}" for rel in result["changed_paths"])
    if result["log_path"]:
        lines.append(f"log: {result['log_path']}")
    return "\n".join(lines)


def _render_pending(result: dict) -> str:
    items = result["items"]
    lines = [f"pending approvals: {len(items)} item(s)"]
    for item in items:
        lines.append(
            f"- [{item['status']}] {item['id']} [{item['change_type']}] "
            f"{item['target'] or '(no target)'} — {item['summary']}"
        )
        targets = item.get("targets") or []
        if item.get("change_type") == "note_retire" and targets:
            lines.append(f"  targets ({len(targets)}):")
            lines.extend(f"  - {rel}" for rel in targets)
        if item.get("superseded_by"):
            lines.append(f"  superseded by: {item['superseded_by']}")
        if item.get("superseded_reason"):
            lines.append(f"  superseded reason: {item['superseded_reason']}")
        if item["prerequisites"]:
            lines.append(f"  prerequisites: {', '.join(item['prerequisites'])}")
        if item["sources"]:
            lines.append(f"  sources: {', '.join(item['sources'])}")
        diff = item.get("proposed_diff") or ""
        if diff:
            lines.append("  diff:")
            lines.extend(f"  {line}" for line in diff.splitlines())
    return "\n".join(lines)


def _render_decision(result: dict) -> str:
    noun = {
        "reject": "rejection",
        "supersede": "supersession",
        "withdraw": "withdrawal",
    }.get(result.get("action"), "approval")
    lines = [f"{noun} {result['id']}: {result['status']}"]
    if result.get("superseded_by"):
        lines.append(f"superseded by: {result['superseded_by']}")
    decision = result.get("decision") or {}
    if decision:
        line = f"decision: {decision.get('decision')} by {decision.get('by')} at {decision.get('at')}"
        if decision.get("note"):
            line += f" (note: {decision['note']})"
        lines.append(line)
    if result.get("reason"):
        lines.append(f"reason: {result['reason']}")
        for error in result.get("errors", []):
            lines.append(f"  {error['code']}: {error['message']}")
    if result.get("applied_paths"):
        lines.append("applied:")
        lines.extend(f"  {rel}" for rel in result["applied_paths"])
    if result.get("released"):
        lines.append(f"released: {', '.join(result['released'])}")
    if result.get("cancelled"):
        lines.append(f"cancelled: {', '.join(result['cancelled'])}")
    if result.get("log_path"):
        lines.append(f"log: {result['log_path']}")
    if result.get("commit"):
        lines.append(f"commit: {result['commit']}")
        lines.append("undo: git revert --no-edit " + result["commit"])
    return "\n".join(lines)


def _render_dedupe(result: dict) -> str:
    mode = "dry run" if result["dry_run"] else "applied"
    lines = [
        f"triage dedupe ({mode}): {result['superseded_count']} superseded, "
        f"{result['duplicate_groups_before']} duplicate group(s), "
        f"pending {result['pending_before']} -> {result['pending_after']}"
    ]
    for group in result["groups"]:
        aliases = [t for t in group.get("targets", []) if t != group["target"]]
        label = group["target"]
        if aliases:
            label += f" (also as {', '.join(aliases)})"
        lines.append(
            f"- {label}: keep {group['keep']}, "
            f"supersede {', '.join(group['supersede'])}"
        )
    if result["changed_paths"]:
        lines.append("changed:")
        lines.extend(f"  {rel}" for rel in result["changed_paths"])
    for log_path in result["log_paths"]:
        lines.append(f"log: {log_path}")
    return "\n".join(lines)


def _render_history(result: dict) -> str:
    lines = [f"triage history: {len(result['entries'])} decision(s)"]
    for entry in result["entries"]:
        line = (
            f"- {entry.get('at') or '?'} {entry['action']} {entry['id']} "
            f"by {entry.get('actor') or '?'}"
        )
        if entry.get("commit"):
            line += f" commit {entry['commit']}"
        details = []
        if entry.get("owner_quote"):
            details.append(f"quote: {entry['owner_quote']}")
        if entry.get("source"):
            details.append(f"source: {entry['source']}")
        if entry.get("note"):
            details.append(f"note: {entry['note']}")
        if details:
            line += " (" + "; ".join(details) + ")"
        lines.append(line)
    return "\n".join(lines)


def render(result: dict) -> str:
    if "queue" in result:
        return _render_queue(result)
    if "items" in result:
        return _render_pending(result)
    if "duplicate_groups_before" in result:
        return _render_dedupe(result)
    if "entries" in result:
        return _render_history(result)
    if "released" in result and "applied_paths" in result:
        return _render_decision(result)
    return _render_submit(result)
