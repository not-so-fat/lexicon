"""``lexicon triage``: queue, submit, and owner-only approval."""

from __future__ import annotations

import getpass
import sys

from lexicon.errors import LexiconError
from lexicon.triage.approval import approve, list_pending, record_ask, reject, supersede, withdraw
from lexicon.triage.dedupe import dedupe_pending
from lexicon.triage.attestation import CHANNELS, verify_from_environment
from lexicon.triage.source_evidence import verify_source
from lexicon.triage.plan import parse_plan
from lexicon.triage.queue import build_queue
from lexicon.triage.records import read_record
from lexicon.triage.submit import submit_plan
from lexicon.vault import resolve_root

OWNER_ONLY = (
    "Owner-only: harness permissions should deny unattested agents "
    "`lexicon triage approve|reject|supersede`; chat evidence is verified by Lexicon."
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
    ask_parser = nested.add_parser(
        "ask",
        help="Record an owner ask on pending items before the owner replies.",
        description=(
            "Record, on each named pending record, the time (Lexicon's "
            "clock), the recommendation put to the owner, and the asking "
            "actor. A verified owner reply (--owner-quote with --source) "
            "can decide a proposal only when it is later than this ask; "
            "a new revision starts with no ask and needs a fresh one."
        ),
    )
    ask_parser.add_argument("id", nargs="+", help="Approval item ID(s).")
    ask_parser.add_argument(
        "--recommend", choices=("approve", "reject"), required=True,
        help="Recommendation put to the owner.",
    )
    ask_parser.add_argument(
        "--actor", default=None,
        help="Asking actor recorded on the ask (default: LEXICON_ACTOR).",
    )
    ask_parser.set_defaults(func=run_ask)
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
    approve_parser = nested.add_parser(
        "approve",
        help=f"Approve a pending change. {OWNER_ONLY}",
        description=f"Revalidate and apply exactly the submitted revision. {OWNER_ONLY}",
    )
    approve_parser.add_argument("id", help="Approval item ID.")
    approve_parser.add_argument("--note", default=None, help="Decision note for the log.")
    approve_parser.add_argument(
        "--owner-quote", default=None,
        help="Verbatim owner words (requires --source or signed --channel evidence).",
    )
    approve_parser.add_argument(
        "--channel", choices=CHANNELS, default=None,
        help="Authenticated owner chat channel for --owner-quote.",
    )
    approve_parser.add_argument(
        "--source", default=None,
        help="claude-transcript:<path>#<uuid> or huddo:<room>/<message-id>.",
    )
    approve_parser.add_argument(
        "--yes", action="store_true",
        help="Skip the interactive confirmation (still requires a TTY).",
    )
    approve_parser.set_defaults(func=run_approve)
    reject_parser = nested.add_parser(
        "reject",
        help=f"Reject a pending change. {OWNER_ONLY}",
        description=(
            "Record a rejection and cancel dependents. The proposed knowledge "
            f"change stays unapplied. {OWNER_ONLY}"
        ),
    )
    reject_parser.add_argument("id", help="Approval item ID.")
    reject_parser.add_argument("--note", default=None, help="Decision note for the log.")
    reject_parser.add_argument(
        "--owner-quote", default=None,
        help="Verbatim owner words (requires authenticated chat attestation).",
    )
    reject_parser.add_argument(
        "--channel", choices=CHANNELS, default=None,
        help="Authenticated owner chat channel for --owner-quote.",
    )
    reject_parser.add_argument(
        "--source", default=None,
        help="claude-transcript:<path>#<uuid> or huddo:<room>/<message-id>.",
    )
    reject_parser.add_argument(
        "--yes", action="store_true",
        help="Skip the interactive confirmation (still requires a TTY).",
    )
    reject_parser.set_defaults(func=run_reject)
    supersede_parser = nested.add_parser(
        "supersede",
        help=f"Supersede a pending duplicate by an applied replacement. {OWNER_ONLY}",
        description=(
            "Mark a pending triage proposal superseded by an existing "
            f"applied record, even when their targets differ. {OWNER_ONLY}"
        ),
    )
    supersede_parser.add_argument("id", help="Approval item ID to supersede.")
    supersede_parser.add_argument(
        "--by", dest="replacement_id", required=True,
        help="Applied record ID that replaces the duplicate.",
    )
    supersede_parser.add_argument("--note", default=None, help="Decision note for the log.")
    supersede_parser.add_argument(
        "--owner-quote", default=None,
        help="Verbatim owner words (requires signed --channel evidence).",
    )
    supersede_parser.add_argument(
        "--channel", choices=CHANNELS, default=None,
        help="Authenticated owner chat channel for --owner-quote.",
    )
    supersede_parser.add_argument(
        "--yes", action="store_true",
        help="Skip the interactive confirmation (still requires a TTY).",
    )
    supersede_parser.set_defaults(source=None)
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
        vault, args.id, actor=getattr(args, "actor", None), note=getattr(args, "note", None)
    )


def run_pending(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    return list_pending(vault, area=args.area, include_all=args.include_all), 0


def run_ask(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    return record_ask(
        vault,
        list(args.id),
        args.recommend,
        actor=getattr(args, "actor", None),
    )


def run_dedupe(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    return dedupe_pending(vault, apply=args.apply)


def _require_owner_tty() -> None:
    """Refuse approve/reject unless both stdin and stdout are interactive."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise LexiconError(
            "owner_confirmation_required",
            "owner confirmation requires an interactive terminal: "
            "stdin and stdout must both be TTYs",
        )


def _show_proposal(verb: str, record: dict) -> None:
    print(f"{verb} {record['id']} [{record.get('change_type')}]")
    if record.get("change_type") == "note_retire":
        payload = record.get("payload") or {}
        targets = list(record.get("targets") or payload.get("targets") or [])
        if not targets and record.get("target"):
            targets = [record["target"]]
        print(f"Targets ({len(targets)}):")
        for rel in targets:
            print(f"  {rel}")
    else:
        print(f"Target: {record.get('target') or '(no target)'}")
    print(f"Summary: {record.get('summary')}")
    sources = record.get("sources") or []
    if sources:
        print(f"Sources: {', '.join(sources)}")
    prerequisites = record.get("prerequisites") or []
    if prerequisites:
        print(f"Prerequisites: {', '.join(prerequisites)}")
    diff = record.get("proposed_diff") or ""
    print("Diff:")
    print(diff if diff else "(no changes)")


def _confirm_or_decide(args, verb: str, decide) -> tuple[dict, int]:
    if (
        args.owner_quote is not None
        and args.triage_owner_quote is not None
        and args.owner_quote != args.triage_owner_quote
    ):
        raise LexiconError("invalid_owner_attestation", "conflicting --owner-quote values")
    if (
        args.channel is not None
        and args.triage_channel is not None
        and args.channel != args.triage_channel
    ):
        raise LexiconError("invalid_owner_attestation", "conflicting --channel values")
    owner_quote = args.owner_quote if args.owner_quote is not None else args.triage_owner_quote
    channel = args.channel if args.channel is not None else args.triage_channel
    if (
        args.source is not None
        and args.triage_source is not None
        and args.source != args.triage_source
    ):
        raise LexiconError("invalid_owner_source", "conflicting --source values")
    source = args.source if args.source is not None else args.triage_source
    if source is not None and verb not in ("approve", "reject"):
        raise LexiconError("invalid_owner_source", "--source only supports approve and reject")
    if source is not None and channel is not None:
        raise LexiconError(
            "invalid_owner_evidence", "use --source or --channel, not both"
        )
    if owner_quote is not None or channel is not None or source is not None:
        if owner_quote is None or not owner_quote.strip():
            raise LexiconError("owner_quote_required", "--owner-quote must not be blank")
        vault = resolve_root(explicit=args.root)
        if source is not None:
            evidence = verify_source(vault, owner_quote=owner_quote, source_ref=source)
        else:
            if channel is None:
                raise LexiconError(
                    "owner_channel_required",
                    "--channel or --source is required with --owner-quote",
                )
            evidence = verify_from_environment(
                vault,
                item_id=args.id,
                action=verb,
                owner_quote=owner_quote,
                channel=channel,
                replacement_id=(
                    getattr(args, "replacement_id", None) if verb == "supersede" else None
                ),
            )
        return decide(
            vault,
            args.id,
            evidence.approver,
            note=args.note,
            attestation=evidence.as_dict(),
        )
    _require_owner_tty()
    vault = resolve_root(explicit=args.root)
    record = read_record(vault, args.id)
    if record is None:
        raise LexiconError("not_found", f"no such approval item: {args.id}")
    _show_proposal(verb.capitalize(), record)
    replacement_id = getattr(args, "replacement_id", None) if verb == "supersede" else None
    if replacement_id:
        print(f"Superseded by: {replacement_id}")
        replacement = read_record(vault, replacement_id)
        if replacement is None:
            print("Replacement: (not found)")
        else:
            _show_proposal("Replacement", replacement)
            print(f"Status: {replacement.get('status')}")
    if not args.yes:
        try:
            suffix = f" by {replacement_id}" if replacement_id else ""
            answer = input(f"Type 'yes' to {verb} {args.id}{suffix}: ")
        except EOFError:
            answer = ""
        if answer.strip() != "yes":
            return {
                "ok": False,
                "action": verb,
                "id": args.id,
                "status": record.get("status"),
                "decision": record.get("decision"),
                "reason": "confirmation_declined",
                "error": {
                    "code": "confirmation_declined",
                    "message": f"{verb} {args.id} was not confirmed",
                },
                "applied_paths": [],
                "cancelled": [],
                "released": [],
                "log_path": None,
                "sync": {"status": "skipped", "reason": "no_changes"},
                "index": {"status": "skipped", "reason": "no_changes"},
            }, 1
    return decide(vault, args.id, getpass.getuser(), note=args.note)


def run_approve(args) -> tuple[dict, int]:
    return _confirm_or_decide(args, "approve", approve)


def run_reject(args) -> tuple[dict, int]:
    return _confirm_or_decide(args, "reject", reject)


def run_supersede(args) -> tuple[dict, int]:
    return _confirm_or_decide(
        args,
        "supersede",
        lambda vault, oid, by, note=None, attestation=None: supersede(
            vault,
            oid,
            by,
            args.replacement_id,
            note=note,
            attestation=attestation,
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
    for item in result.get("pending_items") or []:
        ask = item.get("ask") or {}
        if ask:
            lines.append(
                f"ask: {item['id']} — recommend {ask.get('recommend')} "
                f"by {ask.get('by')} at {ask.get('at')}"
            )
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
                if entry.get("self_retire_ineligible"):
                    line += f" ({entry['self_retire_ineligible']})"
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
        ask = item.get("ask") or {}
        if ask:
            lines.append(
                f"  ask: recommend {ask.get('recommend')} "
                f"by {ask.get('by')} at {ask.get('at')}"
            )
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


def _render_ask(result: dict) -> str:
    lines = []
    for entry in result["asked"]:
        ask = entry["ask"]
        lines.append(
            f"asked {entry['id']}: recommend {ask['recommend']} "
            f"by {ask['by']} at {ask['at']}"
        )
    return "\n".join(lines)


def render(result: dict) -> str:
    if "queue" in result:
        return _render_queue(result)
    if "asked" in result:
        return _render_ask(result)
    if "items" in result:
        return _render_pending(result)
    if "duplicate_groups_before" in result:
        return _render_dedupe(result)
    if "released" in result and "applied_paths" in result:
        return _render_decision(result)
    return _render_submit(result)
