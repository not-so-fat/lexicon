"""``lexicon ideas``: maintenance for captured idea notes."""

from __future__ import annotations

from lexicon.capture import idea_dates
from lexicon.vault import resolve_root


def register(subparsers) -> None:
    parser = subparsers.add_parser("ideas", help="Maintain captured idea notes.")
    nested = parser.add_subparsers(dest="ideas_command", metavar="ideas-command")
    nested.required = True
    mig_p = nested.add_parser(
        "migrate-dates",
        help="Preview or apply the idea filename date repair.",
        description=(
            "Rename ideas under Sources/Ideas (every area, recursively) whose "
            "filename carries a UTC capture date or a doubled date prefix to one "
            "prefix in the vault timezone, and rewrite vault-wide links to them. "
            "Read-only unless --apply is given; --apply writes the files under the "
            "vault lock and leaves commit and push to the normal vault sync."
        ),
    )
    mig_p.add_argument(
        "--apply", action="store_true", help="Write the plan to the vault files."
    )
    mig_p.add_argument(
        "--skip-review", action="store_true",
        help="With --apply, migrate the rest and leave collisions and ambiguous "
        "or uncertain dates untouched.",
    )
    mig_p.add_argument(
        "--confirm-date", action="append", default=[], metavar="PATH",
        help="Confirm that the uncertain single UTC date prefix of this idea "
        "(vault-relative path, repeatable) came from the old default; it is "
        "then renamed to the vault-timezone date.",
    )
    mig_p.add_argument(
        "--timezone", default=None, metavar="ZONE",
        help="IANA timezone for the correct date (default: the vault timezone).",
    )
    mig_p.set_defaults(func=run_migrate_dates)


def run_migrate_dates(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    zone = idea_dates.resolve_zone(vault, args.timezone)
    if args.apply:
        result = idea_dates.apply(
            vault, zone, skip_review=args.skip_review, confirm=args.confirm_date
        )
    else:
        result = idea_dates.plan(vault, zone, confirm=args.confirm_date)
        result["applied"] = False
    out = idea_dates.public(result)
    out["ok"] = True
    out["command"] = "migrate-dates"
    out["text"] = idea_dates.render(result)
    return out, 0


def render(result: dict) -> str:
    return result.get("text", "")
