"""Recap and review log entries for triage passes."""

from __future__ import annotations

from datetime import datetime


def log_rel(kind: str, area: str, now: datetime) -> str:
    """Vault-relative log path for a pass (recap per area/month, review per week)."""
    if kind == "review":
        iso_year, iso_week, _ = now.isocalendar()
        return f"Metadata/review/{iso_year}-W{iso_week:02d}.md"
    return f"Metadata/recap/{area}/{now.strftime('%Y-%m')}.md"


def render_entry(
    plan_id: str,
    kind: str,
    now: datetime,
    plan_sources: list[dict],
    evaluated: list,
    superseded_records: list[dict] | None = None,
) -> str:
    """Render one ``## <date> <kind> <plan_id>`` log entry."""
    heading = f"## {now.strftime('%Y-%m-%d %H:%M')} {kind} {plan_id}"
    lines = [heading, ""]
    lines.append("Sources:")
    if plan_sources:
        for source in plan_sources:
            revision = source.get("revision") or "(no revision)"
            lines.append(f"- [[{source['path']}]] — `{revision}`")
    else:
        lines.append("- (none listed)")
    lines.append("")

    def group(statuses: set[str]) -> list:
        return [op for op in evaluated if op.status in statuses]

    def target_label(op) -> str:
        targets = getattr(op, "targets", None) or []
        if len(targets) > 1:
            return f"`{targets[0]}` (+{len(targets) - 1} more, {len(targets)} total)"
        return f"`{op.target}`"

    applied = group({"applied"})
    if applied:
        lines.append("Applied:")
        for op in applied:
            line = f"- {op.op_id} — {op.summary} — {target_label(op)}"
            if getattr(op, "self_retire_applied", False):
                line += " (own capture, auto)"
            lines.append(line)
        lines.append("")
    pending = group({"pending"})
    if pending:
        lines.append("Pending approval:")
        for op in pending:
            lines.append(f"- {op.op_id} — {op.summary} — {target_label(op)}")
        lines.append("")
    superseded = group({"superseded"})
    if superseded or superseded_records:
        lines.append("Superseded:")
        for op in superseded:
            successor = (
                op.superseded_by
                or (op.existing_record or {}).get("superseded_by")
                or "(unknown)"
            )
            lines.append(
                f"- {op.op_id} — {op.summary} — superseded by {successor}"
                f" — `{op.target}`"
            )
        for record in superseded_records or []:
            lines.append(
                f"- {record['id']} — {record['summary']}"
                f" — superseded by {record['superseded_by']} — `{record['target']}`"
            )
        lines.append("")
    waiting = group({"waiting"})
    if waiting:
        lines.append("Waiting:")
        for op in waiting:
            open_deps = ", ".join(op.prerequisites) or "(none)"
            lines.append(f"- {op.op_id} — {op.summary} — waits on {open_deps}")
        lines.append("")
    declined = group({"declined"})
    if declined:
        lines.append("Declined:")
        for op in declined:
            lines.append(f"- {op.op_id} — {op.summary}")
        lines.append("")
    duplicates = group({"duplicate"})
    if duplicates:
        lines.append("Duplicate:")
        for op in duplicates:
            lines.append(f"- {op.op_id} — {op.summary}")
        lines.append("")
    bad = group({"invalid", "stale", "cancelled"})
    if bad:
        lines.append("Invalid, stale, or cancelled:")
        for op in bad:
            reasons = "; ".join(f"{e['code']}: {e['message']}" for e in op.errors) or op.status
            lines.append(f"- {op.op_id} — {op.summary} — {reasons}")
        lines.append("")
    return "\n".join(lines)


def append_unresolved(entry: str, unresolved: list[str]) -> str:
    """Append the unresolved-items section to a rendered entry."""
    lines = [entry.rstrip("\n"), "", "Unresolved:"]
    if unresolved:
        lines.extend(f"- {item}" for item in unresolved)
    else:
        lines.append("- (none)")
    return "\n".join(lines) + "\n"
