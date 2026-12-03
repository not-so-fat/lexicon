"""``lexicon fetch <source>``: on-demand fetch through the scheduled path.

``lexicon fetch fireflies --account <kite|personal> [--since DATE | --day DATE]``
runs the same window fetch, Fireflies-ID dedupe, and canonical capture as
the scheduled ``lexicon fireflies fetch-date`` job, on a Mac or the VPS.
"""

from __future__ import annotations

import argparse
from datetime import timezone

from lexicon.capture.formats import ACCOUNT_RE
from lexicon.plugins import fireflies as plugin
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
  default       previous UTC day 00:00 through now
  --day DATE    that calendar day in the vault timezone (UTC by default)
  --since DATE  DATE 00:00 UTC through now
"""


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
        "--emit-only", action="store_true", help="Print JSON Lines, do not capture."
    )
    ff.set_defaults(func=run_fireflies)


def run_fireflies(args) -> tuple[dict, int]:
    plugin.load_plugin_env()
    config = plugin.get_config(args.account)
    plugin.validate_config(config, args.account)
    vault = None
    if args.day or not args.emit_only:
        try:
            vault = resolve_root(explicit=args.root)
        except LexiconError as exc:
            if not (args.emit_only and args.root is None and exc.code == "root_not_found"):
                raise
    if args.day:
        zone = vault.config.timezone if vault is not None else timezone.utc
        start, end = plugin.day_window(args.day, zone)
    elif args.since:
        start, end = plugin.since_window(args.since)
    else:
        start, end = plugin.default_window()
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


def render(result: dict) -> str:
    # Per-note outcomes print incrementally while the fetch runs.
    return ""
