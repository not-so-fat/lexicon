"""``lexicon fireflies``: fetch Fireflies transcripts into the vault."""

from __future__ import annotations

from lexicon.plugins import fireflies as plugin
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


def render(result: dict) -> str:
    # Records and per-note outcomes are printed incrementally while the
    # fetch runs; nothing remains to render.
    return ""
