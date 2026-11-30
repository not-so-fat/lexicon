"""``lexicon lint``: report schema, provenance, and link issues."""

from __future__ import annotations

from lexicon.lint import lint_paths
from lexicon.vault import resolve_root


def register(subparsers) -> None:
    parser = subparsers.add_parser("lint", help="Lint a note, a path, or the whole vault.")
    parser.add_argument(
        "paths",
        nargs="*",
        help="Vault-relative paths to lint (default: whole vault).",
    )
    parser.add_argument("--area", default=None, help="Limit to one area slug.")
    parser.set_defaults(func=run)


def run(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    result = lint_paths(vault, rels=args.paths or None, area=args.area)
    return result, 1 if result["errors"] else 0


def render(result: dict) -> str:
    lines: list[str] = []
    for label, key in (("ERROR", "errors"), ("WARN", "warnings")):
        for issue in result[key]:
            where = issue["path"]
            if issue["line"] is not None:
                where += f":{issue['line']}"
            lines.append(f"{label}  {where} [{issue['code']}] — {issue['message']}")
    if not result["errors"] and not result["warnings"]:
        lines.append("Vault clean — no lint issues.")
    lines.append(
        f"checked {result['checked']} file(s): "
        f"{len(result['errors'])} error(s), {len(result['warnings'])} warning(s)."
    )
    return "\n".join(lines)
