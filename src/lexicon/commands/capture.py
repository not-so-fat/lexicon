"""``lexicon capture``: store agent chats and transcript records."""

from __future__ import annotations

import sys
from pathlib import Path

from lexicon.capture import FORMATS, capture
from lexicon.errors import LexiconError
from lexicon.vault import resolve_root


def register(subparsers) -> None:
    parser = subparsers.add_parser("capture", help="Capture a chat or transcript.")
    parser.add_argument("--kind", required=True, choices=("chat", "transcript"))
    parser.add_argument("--origin", required=True, help="Source namespace.")
    parser.add_argument("--input", required=True, help="Export file, or - for stdin.")
    parser.add_argument("--format", default="auto", choices=FORMATS)
    parser.add_argument("--id", default=None, help="Stable ID override.")
    parser.add_argument("--area", default=None, help="Area hint.")
    parser.add_argument("--title", default=None, help="Note title.")
    parser.add_argument(
        "--account", default=None, help="Transcript account subfolder."
    )
    parser.add_argument(
        "--redact", action="append", default=None, help="Extra redaction regex."
    )
    parser.set_defaults(func=run)


def _read_input(ref: str) -> str:
    if ref == "-":
        return sys.stdin.read()
    path = Path(ref)
    if not path.is_file():
        raise LexiconError("not_found", f"no such input file: {ref}")
    return path.read_text(encoding="utf-8")


def run(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    raw = _read_input(args.input)
    result = capture(
        vault,
        kind=args.kind,
        origin=args.origin,
        raw=raw,
        fmt=args.format,
        stable_id_override=args.id,
        area=args.area,
        title=args.title,
        redact=args.redact,
        account=getattr(args, "account", None),
    )
    return result, 0


def render(result: dict) -> str:
    state = "created" if result["created"] else "exists"
    lines = [
        f"{state} {result['path']}",
        f"origin: {result['origin']}",
        f"stable_id: {result['stable_id']}",
        f"content_sha256: {result['content_sha256']}",
        f"revision: {result['revision']}",
    ]
    if result.get("revision_of"):
        lines.append(f"revision_of: {result['revision_of']}")
    return "\n".join(lines)
