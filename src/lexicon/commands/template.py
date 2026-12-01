"""``lexicon template``: print a packaged note template, or list them.

Needs no vault: templates ship inside the engine package and are served
on demand, never copied into a vault.
"""

from __future__ import annotations

from lexicon.note_templates import get_template, list_templates


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "template", help="Print a packaged note template.")
    parser.add_argument(
        "kind", nargs="?", default=None,
        help="Template kind (see --list).")
    parser.add_argument(
        "--list", action="store_true",
        help="List kinds with suggested paths.")

    def _run(args) -> tuple[dict, int]:
        if args.kind is None and not args.list:
            parser.error("expected a template KIND or --list")
        return run(args)

    parser.set_defaults(func=_run)


def run(args) -> tuple[dict, int]:
    if args.list:
        return {"ok": True, "templates": list_templates()}, 0
    text = get_template(args.kind)
    return {"ok": True, "kind": args.kind, "text": text}, 0


def render(result: dict) -> str:
    if "templates" in result:
        return "\n".join(
            f"{entry['kind']}  {entry['suggested_path']}  "
            f"{entry['description']}"
            for entry in result["templates"]
        )
    return result["text"]
