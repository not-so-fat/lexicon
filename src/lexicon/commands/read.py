"""``lexicon read``: read a vault file, optionally by heading."""

from __future__ import annotations

import re

from lexicon.errors import LexiconError
from lexicon.vault import Vault, resolve_root

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_CLOSING_HASHES_RE = re.compile(r"\s+#+\s*$")


def _heading_text(line: str) -> tuple[int, str] | None:
    match = _HEADING_RE.match(line)
    if not match:
        return None
    text = _CLOSING_HASHES_RE.sub("", match.group(2)).strip()
    return len(match.group(1)), text


def extract_section(content: str, heading: str) -> str:
    """Return the section from ``heading`` to the next same-or-higher heading."""
    wanted = heading.strip()
    lines = content.splitlines()
    start = None
    level = 0
    for index, line in enumerate(lines):
        parsed = _heading_text(line)
        if parsed is None:
            continue
        if start is None:
            if parsed[1] == wanted:
                start = index
                level = parsed[0]
        elif parsed[0] <= level:
            return "\n".join(lines[start:index]) + "\n"
    if start is None:
        raise LexiconError("not_found", f"no such heading: {heading}")
    return "\n".join(lines[start:]) + "\n"


def register(subparsers) -> None:
    parser = subparsers.add_parser("read", help="Read a vault-relative path.")
    parser.add_argument("path", help="Vault-relative path to read.")
    parser.add_argument("--heading", default=None, help="Return only this heading's section.")
    parser.set_defaults(func=run)


def read_note(vault: Vault, relpath: str, heading: str | None = None) -> dict:
    """Read a vault file, optionally one heading section. Shared by CLI and MCP."""
    rel = Vault.normalize_rel(relpath)
    path = vault.resolve_path(rel)
    if not path.is_file():
        raise LexiconError("not_found", f"no such file: {rel}")
    content = path.read_text(encoding="utf-8")
    if heading is not None:
        content = extract_section(content, heading)
    return {
        "ok": True,
        "path": rel,
        "tier": vault.tier_of(rel),
        "area": vault.source_area(rel),
        "revision": vault.revision(rel),
        "heading": heading,
        "content": content,
    }


def run(args) -> tuple[dict, int]:
    vault = resolve_root(explicit=args.root)
    return read_note(vault, args.path, args.heading), 0


def render(result: dict) -> str:
    return result["content"]
