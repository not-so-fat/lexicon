"""``lexicon fireflies``: fetch Fireflies transcripts into the vault."""

from __future__ import annotations

from lexicon.capture import fireflies_migrate as migrate
from lexicon.plugins import fireflies as plugin
from lexicon.plugins import fireflies_checkpoint as checkpoint
from lexicon.vault import resolve_root


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "fireflies", help="Fetch Fireflies transcripts into the vault."
    )
    nested = parser.add_subparsers(dest="fireflies_command", metavar="fireflies-command")
    nested.required = True
    date_p = nested.add_parser("fetch-date", help="Fetch transcripts for a date.")
    date_p.add_argument("date", help="YYYY-MM-DD")
    date_p.add_argument("--account", default="personal", help="Credential suffix.")
    date_p.add_argument(
        "--emit-only", action="store_true", help="Print JSON Lines, do not capture."
    )
    date_p.set_defaults(func=run_fetch_date)
    fetch_p = nested.add_parser("fetch", help="Fetch one transcript by ID.")
    fetch_p.add_argument("id", help="Fireflies transcript ID")
    fetch_p.add_argument("--account", default="personal", help="Credential suffix.")
    fetch_p.add_argument(
        "--emit-only", action="store_true", help="Print JSON Lines, do not capture."
    )
    fetch_p.set_defaults(func=run_fetch)
    status_p = nested.add_parser(
        "status",
        help="Show an account's scheduled-scan checkpoint and last outcome.",
        description=(
            "Print the per-account checkpoint of the scheduled "
            "`lexicon fetch fireflies` scan, its pending zero-sentence IDs, "
            "and its last outcome (status, mode, window, counts, error). "
            "Read-only; --json returns the stored state for the Agent Box "
            "bridge and watch."
        ),
    )
    status_p.add_argument("--account", required=True, help="Credential suffix.")
    status_p.set_defaults(func=run_status)
    mig_p = nested.add_parser(
        "migrate",
        help="Preview or apply meeting archiving and Fireflies name repair.",
        description=(
            "Rename bare-ID Fireflies transcripts to YYYY-MM-DD_<Title>_<ID>.md, "
            "flatten slash-created nested paths, archive meetings and transcripts older than "
            "two Pacific calendar months, consolidate Fireflies copies, and repair links. Read-only unless "
            "--apply is given; --apply writes through the engine (one commit, "
            "sync, index)."
        ),
    )
    mig_p.add_argument(
        "--account", action="append", default=None,
        help="Limit to one account folder (repeatable; default: all).",
    )
    mig_p.add_argument(
        "--apply", action="store_true", help="Apply the plan through the engine."
    )
    mig_p.add_argument(
        "--skip-conflicts", action="store_true",
        help="With --apply, migrate the non-conflicting groups and leave conflicts.",
    )
    mig_p.add_argument(
        "--lookup-dates", action="store_true",
        help="Look up meeting starts in Fireflies when notes lack a timestamp.",
    )
    mig_p.set_defaults(func=run_migrate)


def _prepare(args) -> tuple[dict, object]:
    plugin.load_plugin_env()
    config = plugin.get_config(args.account)
    plugin.validate_config(config, args.account)
    vault = None
    if not args.emit_only:
        vault = resolve_root(explicit=args.root)
    return config, vault


def run_fetch_date(args) -> tuple[dict, int]:
    config, vault = _prepare(args)
    code = plugin.fetch_date_command(
        args.date, config, emit_only=args.emit_only, vault=vault
    )
    return {"ok": code == 0, "command": "fetch-date"}, code


def run_fetch(args) -> tuple[dict, int]:
    config, vault = _prepare(args)
    code = plugin.fetch_command(
        args.id, config, emit_only=args.emit_only, vault=vault
    )
    return {"ok": code == 0, "command": "fetch"}, code


def run_status(args) -> tuple[dict, int]:
    from lexicon.capture.formats import ACCOUNT_RE
    from lexicon.errors import LexiconError

    account = args.account.lower()
    if not ACCOUNT_RE.fullmatch(account):
        raise LexiconError("invalid_account", f"invalid account: {args.account!r}")
    vault = resolve_root(explicit=args.root)
    state = checkpoint.load(vault, account)
    pending = list(state.get(checkpoint.PENDING_KEY, []))
    return {
        "ok": True,
        "command": "status",
        "account": account,
        "state_path": str(checkpoint.state_path(vault, account)),
        "checkpoint": state.get("checkpoint"),
        "credential_failure": bool(state.get("credential_failure")),
        "consecutive_failures": int(state.get("consecutive_failures") or 0),
        "pending_empty": pending,
        "last_success_at": state.get("last_success_at"),
        "last_outcome": state.get("last_outcome"),
    }, 0


def run_migrate(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    lookup_dates = None
    if args.lookup_dates:
        plugin.load_plugin_env()
        lookup_dates = plugin.lookup_meeting_starts
    if args.apply:
        result = migrate.apply(
            vault, args.account, skip_conflicts=args.skip_conflicts, lookup_dates=lookup_dates
        )
    else:
        result = migrate.plan(vault, args.account, lookup_dates=lookup_dates)
        result["applied"] = False
    out = migrate.public(result)
    out["ok"] = True
    out["command"] = "migrate"
    out["text"] = migrate.render(result)
    sync = result.get("sync") or {}
    code = 1 if sync.get("status") in ("conflict", "error") else 0
    return out, code


def render(result: dict) -> str:
    if result.get("command") == "migrate":
        return result.get("text", "")
    if result.get("command") == "status":
        from lexicon.commands.fetch import format_outcome

        pending = result.get("pending_empty") or []
        lines = [
            f"account: {result['account']}",
            f"checkpoint: {result['checkpoint'] or '- (none; next scan backfills)'}",
            f"credential_failure: {str(result['credential_failure']).lower()}",
            f"consecutive_failures: {result['consecutive_failures']}",
            f"pending_empty: {len(pending)}"
            + (f" ({', '.join(pending)})" if pending else ""),
            f"state: {result['state_path']}",
        ]
        if result["last_outcome"]:
            lines.append("last " + format_outcome(result["last_outcome"]))
        return "\n".join(lines)
    # Records and per-note outcomes are printed incrementally while the
    # fetch runs; nothing remains to render.
    return ""
