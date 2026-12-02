"""``lexicon guide``: print a packaged workflow guide, or list them.

Needs no vault: guides ship inside the engine package and are served
on demand, never copied into a vault.
"""

from __future__ import annotations

from lexicon.guides import get_guide, list_guides


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "guide", help="Print a packaged workflow guide.")
    parser.add_argument(
        "name", nargs="?", default=None,
        help="Guide name (see --list).")
    parser.add_argument(
        "--list", action="store_true",
        help="List guide names with descriptions.")

    def _run(args) -> tuple[dict, int]:
        if args.name is None and not args.list:
            parser.error("expected a guide NAME or --list")
        return run(args)

    parser.set_defaults(func=_run)


def run(args) -> tuple[dict, int]:
    if args.list:
        return {"ok": True, "guides": list_guides()}, 0
    text = get_guide(args.name)
    return {"ok": True, "name": args.name, "text": text}, 0


def render(result: dict) -> str:
    if "guides" in result:
        return "\n".join(
            f"{entry['name']}  {entry['description']}"
            for entry in result["guides"]
        )
    return result["text"]
