"""``lexicon fetch <source>``: on-demand and scheduled fetch.

``lexicon fetch fireflies --account <kite|personal> [--since DATE | --day DATE]``
runs the same window fetch, Fireflies-ID dedupe, and canonical capture as
``lexicon fireflies fetch-date``, on a Mac or the VPS. Without a window it
is the scheduled scan: it resumes from the account's stored checkpoint
(see ``lexicon.plugins.fireflies_checkpoint``).
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

from lexicon.capture.formats import ACCOUNT_RE
from lexicon.plugins import fireflies as plugin
from lexicon.plugins import fireflies_checkpoint as checkpoint
from lexicon.errors import LexiconError
from lexicon.vault import resolve_root

FIREFLIES_EPILOG = """\
credentials:
  FIREFLIES_API_KEY_<account>  raw Fireflies API key for the account (for
                               example FIREFLIES_API_KEY_kite or
                               FIREFLIES_API_KEY_personal), sent as a bearer
                               token. Read from the environment, else from
                               ${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/fireflies.env.
                               No organizer email is required.
  AREA_<account>               optional default area hint.

window:
  default       scheduled scan: from the account's last fully successful
                scan (minus 48 h overlap) through now; zero-sentence
                listings are saved as pending and retried by ID, and the
                checkpoint advances unless a credential, detail-fetch,
                write, or pending-state error occurred
  --day DATE    that calendar day in the vault timezone (UTC by default)
  --since DATE  DATE 00:00 UTC through now

backfill:
  The scheduled scan backfills on first enablement (no checkpoint) and on
  the first run after a credential failure: from now minus
  --backfill-days (default 60, or FIREFLIES_BACKFILL_DAYS), or from the
  older checkpoint if that reaches further back. --day and --since never
  read or move the checkpoint. Inspect it with
  `lexicon fireflies status --account ACCOUNT`.
"""


def _now() -> datetime:
    """Scan clock (tests pin it)."""
    return datetime.now(timezone.utc)


def _account(value: str) -> str:
    if not ACCOUNT_RE.fullmatch(value):
        raise argparse.ArgumentTypeError(f"invalid account: {value!r}")
    return value


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "fetch", help="Fetch new material from a source on demand."
    )
    nested = parser.add_subparsers(dest="fetch_source", metavar="source")
    nested.required = True
    ff = nested.add_parser(
        "fireflies",
        help="Fetch Fireflies transcripts for one account.",
        description=(
            "Fetch Fireflies transcripts for one account through the same "
            "capture and identity logic as the scheduled fetch. Notes land "
            "at Sources/Transcripts/Fireflies/<account>/"
            "YYYY-MM-DD_<Title>_<FirefliesID>.md; reruns are no-ops."
        ),
        epilog=FIREFLIES_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ff.add_argument(
        "--account",
        required=True,
        type=_account,
        metavar="{kite,personal}",
        help="Account slug (kite or personal); selects FIREFLIES_API_KEY_<account>.",
    )
    window = ff.add_mutually_exclusive_group()
    window.add_argument(
        "--since", metavar="DATE", help="Fetch from DATE (YYYY-MM-DD, UTC) through now."
    )
    window.add_argument(
        "--day", metavar="DATE", help="Fetch one day in the vault timezone (YYYY-MM-DD)."
    )
    ff.add_argument(
        "--backfill-days", type=int, metavar="N", default=None,
        help="Scheduled scan backfill bound in days (default 60).",
    )
    ff.add_argument(
        "--emit-only", action="store_true", help="Print JSON Lines, do not capture."
    )
    ff.set_defaults(func=run_fireflies)


def run_fireflies(args) -> tuple[dict, int]:
    plugin.load_plugin_env()
    config = plugin.get_config(args.account)
    scheduled = not args.day and not args.since
    if not scheduled and args.backfill_days is not None:
        raise LexiconError(
            "invalid_params", "--backfill-days only applies to the scheduled scan "
            "(no --day/--since)"
        )
    days = checkpoint.backfill_days(args.backfill_days) if scheduled else None
    vault = None
    try:
        vault = resolve_root(explicit=args.root)
    except LexiconError as exc:
        if not (args.emit_only and args.root is None and exc.code == "root_not_found"):
            raise
    if scheduled and not args.emit_only:
        return _scheduled(args, config, vault, days)
    plugin.validate_config(config, args.account)
    if args.day:
        zone = vault.config.timezone if vault is not None else timezone.utc
        start, end = plugin.day_window(args.day, zone)
    elif args.since:
        start, end = plugin.since_window(args.since)
    else:
        # --emit-only preview of the scheduled window; never moves the checkpoint.
        state = checkpoint.load(vault, config["name"]) if vault is not None else {}
        plan = checkpoint.plan_scan(state, _now(), days=days)
        start, end = plan["start"], plan["end"]
    code = plugin.fetch_window_command(
        start, end, config, emit_only=args.emit_only, vault=vault
    )
    return {
        "ok": code == 0,
        "command": "fetch fireflies",
        "account": config["name"],
        "from": plugin.iso_ms(start),
        "to": plugin.iso_ms(end),
    }, code


def _scheduled(args, config: dict, vault, days: int) -> tuple[dict, int]:
    """Checkpointed scan: record every outcome, advance on success."""
    account = config["name"]
    with checkpoint.scan_lock(vault, account):
        return _locked_scheduled(args, config, vault, days, account)


def _locked_scheduled(args, config: dict, vault, days: int, account: str) -> tuple[dict, int]:
    state = checkpoint.load(vault, account)
    now = _now()
    plan = checkpoint.plan_scan(state, now, days=days)
    pending_ids = list(state.get(checkpoint.PENDING_KEY, []))
    stats: dict = {}
    try:
        plugin.validate_config(config, args.account)
        code = plugin.fetch_window_command(
            plan["start"], plan["end"], config, emit_only=False, vault=vault,
            stats=stats, pending_ids=pending_ids,
        )
    except LexiconError as exc:
        code = 2
        outcome = checkpoint.record(vault, account, state, plan, now=now, stats=stats, error=exc)
        if not args.json:
            print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
    else:
        outcome = checkpoint.record(
            vault, account, state, plan, now=now, stats=stats, exit_code=code
        )
        if outcome["status"] != "ok":
            code = code or 1
    result = {
        "ok": code == 0,
        "command": "fetch fireflies",
        "account": account,
        "from": outcome["from"],
        "to": outcome["to"],
        "outcome": outcome,
    }
    if outcome["error"]:
        result["error"] = outcome["error"]
    return result, code


def render(result: dict) -> str:
    # Per-note outcomes print incrementally while the fetch runs; the
    # scheduled scan adds one account-level summary line.
    outcome = result.get("outcome")
    if not outcome:
        return ""
    return format_outcome(outcome)


def format_outcome(outcome: dict) -> str:
    parts = [
        f"scan: account={outcome['account']}",
        f"status={outcome['status']}",
        f"mode={outcome['mode']}",
    ]
    if outcome.get("reason"):
        parts.append(f"reason={outcome['reason']}")
    parts += [f"from={outcome['from']}", f"to={outcome['to']}"]
    for key in ("listed", "created", "updated", "exists", "capture_failures",
                "missing_details", "empty_transcripts", "pending_retried",
                "pending_captured", "pending_empty"):
        if key in outcome:
            parts.append(f"{key}={outcome[key]}")
    parts.append(
        f"checkpoint={outcome['checkpoint_after']}"
        + (" (advanced)" if outcome["advanced"] else " (unchanged)")
    )
    if outcome.get("error"):
        parts.append(f"error={outcome['error']['code']}")
    return " ".join(parts)
