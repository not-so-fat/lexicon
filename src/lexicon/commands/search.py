"""``lexicon search``: curated-first BM25 search over the vault."""

from __future__ import annotations

from lexicon.search import search_vault
from lexicon.vault import resolve_root

SCOPES = ("default", "synthesis", "evidence", "sources", "all")


def register(subparsers) -> None:
    parser = subparsers.add_parser("search", help="Search the vault.")
    parser.add_argument("query", help="Search query.")
    parser.add_argument("--area", default=None, help="Only hits in this area.")
    parser.add_argument("--scope", default="default", choices=SCOPES,
                        help="Tier scope (default: curated first).")
    parser.add_argument("--limit", type=int, default=10,
                        help="Maximum results, 1-50 (default: 10).")
    parser.set_defaults(func=run)


def run(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    result = search_vault(
        vault, args.query, scope=args.scope, limit=args.limit, area=args.area)
    return result, 0


def render(result: dict) -> str:
    lines = []
    for item in result.get("results", []):
        head = (f"{item['path']}:{item['line']} [{item['tier']}] "
                f"({item['score']:.2f})")
        if item.get("heading"):
            head += f" {item['heading']}"
        lines.append(head)
        if item.get("snippet"):
            lines.append(f"  {item['snippet']}")
    index = result.get("index", {})
    lines.append(f"indexed_at: {index.get('indexed_at')} "
                 f"stale: {index.get('stale')}")
    return "\n".join(lines)
