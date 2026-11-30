"""``lexicon index``: build or report the QMD search index."""

from __future__ import annotations

from lexicon import index as index_mod
from lexicon.vault import resolve_root


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "index", help="Build the search index (or report its status).")
    parser.add_argument(
        "--status", action="store_true",
        help="Report index freshness without running QMD.")
    parser.set_defaults(func=run)


def run(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    if args.status:
        return index_mod.index_status(vault), 0
    return index_mod.build_index(vault), 0


def render(result: dict) -> str:
    if "collections" in result:
        lines = [
            f"index: {result['index_path']}",
            f"indexed_at: {result['indexed_at']}",
            f"duration_ms: {result['duration_ms']}",
            "collections:",
        ]
        lines.extend(f"  {name}: {path}"
                     for name, path in result["collections"].items())
        return "\n".join(lines)
    lines = [
        f"index: {result['index_path']}",
        f"exists: {result['exists']}",
        f"indexed_at: {result['indexed_at']}",
        f"stale: {result['stale']}",
    ]
    stale_files = result.get("stale_files", [])
    if stale_files:
        lines.append("stale_files:")
        lines.extend(f"  {rel}" for rel in stale_files)
    return "\n".join(lines)
