"""``lexicon mcp``: serve one vault over MCP stdio."""

from __future__ import annotations

import sys

from lexicon.errors import LexiconError
from lexicon.mcp_server import serve
from lexicon.vault import resolve_root


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "mcp", help="Serve this vault to MCP clients over stdio.")
    parser.set_defaults(func=run)


def run(args) -> tuple[dict, int]:
    try:
        vault = resolve_root(explicit=args.root)
    except LexiconError as exc:
        print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
        return {"ok": False, "error": exc.to_dict()}, 2
    serve(vault)
    return {"ok": True}, 0


def render(result: dict) -> str:
    # The server speaks JSON-RPC on stdout while serving; nothing to print.
    return ""
