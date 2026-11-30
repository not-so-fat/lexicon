"""``lexicon triage queue`` / ``lexicon triage submit``: the triage loop."""

from __future__ import annotations

import sys

from lexicon.errors import LexiconError
from lexicon.triage.plan import parse_plan
from lexicon.triage.queue import build_queue
from lexicon.triage.submit import submit_plan
from lexicon.vault import resolve_root


def register(subparsers) -> None:
    parser = subparsers.add_parser("triage", help="List the triage queue or submit a plan.")
    nested = parser.add_subparsers(dest="triage_command", metavar="triage-command")
    nested.required = True
    queue_parser = nested.add_parser("queue", help="List source revisions awaiting triage.")
    queue_parser.add_argument("--area", default=None, help="Limit to one area slug.")
    queue_parser.set_defaults(func=run_queue)
    submit_parser = nested.add_parser("submit", help="Validate and apply a plan file (or - for stdin).")
    submit_parser.add_argument("plan", help="Plan JSON file, or - for stdin.")
    submit_parser.set_defaults(func=run_submit)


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
    return submit_plan(vault, parse_plan(raw))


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
    for key in ("applied", "pending", "waiting", "declined", "duplicate", "invalid", "stale", "cancelled"):
        entries = result[key]
        if entries:
            lines.append(f"{key} ({len(entries)}):")
            lines.extend(
                f"  {entry['id']} [{entry['change_type']}] {entry['summary']}" for entry in entries
            )
    if result["changed_paths"]:
        lines.append("changed:")
        lines.extend(f"  {rel}" for rel in result["changed_paths"])
    if result["log_path"]:
        lines.append(f"log: {result['log_path']}")
    return "\n".join(lines)


def render(result: dict) -> str:
    if "queue" in result:
        return _render_queue(result)
    return _render_submit(result)
