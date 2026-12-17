"""``lexicon capture``: store chats, transcripts, meetings, ideas, clippings."""

from __future__ import annotations

import sys
from pathlib import Path

from lexicon.capture import FORMATS, SIMPLE_KINDS, capture
from lexicon.errors import LexiconError
from lexicon.vault import resolve_root


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "capture", help="Capture a chat, transcript, meeting, idea, or clipping."
    )
    parser.add_argument(
        "--kind",
        required=True,
        choices=("chat", "transcript", *SIMPLE_KINDS),
    )
    parser.add_argument(
        "--origin",
        required=False,
        default=None,
        help="Source namespace (required for chat/transcript; "
        "optional for meeting/idea/clipping).",
    )
    parser.add_argument("--input", required=True, help="Export file, or - for stdin.")
    parser.add_argument("--format", default="auto", choices=FORMATS)
    parser.add_argument(
        "--id",
        default=None,
        help="Stable ID override (chat/transcript) or filename stem "
        "(meeting/idea/clipping).",
    )
    parser.add_argument(
        "--area",
        default=None,
        help="Area hint (chat/transcript) or registered area, required "
        "(meeting/idea/clipping).",
    )
    parser.add_argument(
        "--title",
        default=None,
        help="Note title (required for meeting/idea/clipping).",
    )
    parser.add_argument(
        "--account", default=None, help="Transcript account subfolder."
    )
    parser.add_argument(
        "--source", default=None, help="Clipping source name (clipping only)."
    )
    parser.add_argument(
        "--url", default=None, help="Clipping URL (clipping only)."
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Note date YYYY-MM-DD (meeting/idea/clipping; default: today in the vault timezone).",
    )
    parser.add_argument(
        "--redact", action="append", default=None, help="Extra redaction regex."
    )
    parser.add_argument(
        "--actor",
        default=None,
        help="Caller actor recorded as captured_by "
        "(default: LEXICON_ACTOR).",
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
        source=getattr(args, "source", None),
        url=getattr(args, "url", None),
        date=getattr(args, "date", None),
        actor=getattr(args, "actor", None),
    )
    return result, 0


def render(result: dict) -> str:
    state = "created" if result["created"] else (
        "updated" if result.get("updated") else "exists"
    )
    lines = [
        f"{state} {result['path']}",
        f"origin: {result.get('origin') or '-'}",
        f"captured_by: {result.get('captured_by') or '-'}",
        f"stable_id: {result['stable_id']}",
        f"content_sha256: {result['content_sha256']}",
        f"revision: {result['revision']}",
    ]
    if result.get("revision_of"):
        lines.append(f"revision_of: {result['revision_of']}")
    if result.get("moved_from"):
        lines.append(f"moved_from: {result['moved_from']}")
    for link_rel in result.get("link_files") or []:
        lines.append(f"links: {link_rel}")
    if result.get("incomplete"):
        lines.append("incomplete: true")
    return "\n".join(lines)
