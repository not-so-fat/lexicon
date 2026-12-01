"""Note paths, frontmatter rendering, and content-hash dedupe."""

from __future__ import annotations

import hashlib
import re

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")

# Transcript origin -> vault folder. Explicit mapping only; any other origin
# keeps its origin string as the folder name. Chats are unchanged.
TRANSCRIPT_ORIGIN_DIRS = {
    "fireflies": "Fireflies",
    "hidock": "HiDock",
    "manual": "Manual",
}


def safe_id(stable_id: str) -> str:
    """Map a stable ID to a filename stem."""
    if SAFE_ID_RE.fullmatch(stable_id):
        return stable_id
    digest = hashlib.sha256(stable_id.encode("utf-8")).hexdigest()[:16]
    return f"id-{digest}"


def tier_dir(kind: str) -> str:
    return "Sources/Chats" if kind == "chat" else "Sources/Transcripts"


def transcript_dir(origin: str, account: str | None = None) -> str:
    """Destination dir for a transcript: ``Sources/Transcripts/<Folder>[/<account>]``."""
    folder = TRANSCRIPT_ORIGIN_DIRS.get(origin, origin)
    base = f"{tier_dir('transcript')}/{folder}"
    if account:
        return f"{base}/{account}"
    return base


def quote(value: str) -> str:
    """Double-quote and escape a frontmatter string on one line."""
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        inner = value[1:-1]
        out: list[str] = []
        index = 0
        while index < len(inner):
            char = inner[index]
            if char == "\\" and index + 1 < len(inner):
                nxt = inner[index + 1]
                mapping = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
                out.append(mapping.get(nxt, nxt))
                index += 2
            else:
                out.append(char)
                index += 1
        return "".join(out)
    return value


def parse_frontmatter(text: str) -> dict:
    """Parse the first frontmatter block; the body may contain ``---`` safely."""
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        return {}
    closing = None
    for index in range(1, len(lines)):
        if lines[index] == "---":
            closing = index
            break
    if closing is None:
        return {}
    data: dict = {}
    for line in lines[1:closing]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if value.startswith('"'):
            data[key] = _unquote(value)
        elif re.fullmatch(r"-?\d+", value):
            data[key] = int(value)
        elif value in ("", "~", "null"):
            data[key] = None
        else:
            data[key] = value
    return data


def render_note(
    *,
    kind: str,
    origin: str,
    stable_id: str,
    title: str,
    created: str,
    captured: str,
    content_sha256: str,
    revision: int,
    body: str,
    area: str | None = None,
    previous: str | None = None,
) -> str:
    """Render a capture note. All frontmatter strings are double-quoted."""
    lines = ["---"]
    lines.append(f"kind: {quote(kind)}")
    lines.append(f"origin: {quote(origin)}")
    lines.append(f"stable_id: {quote(stable_id)}")
    if area is not None:
        lines.append(f"area: {quote(area)}")
    lines.append(f"title: {quote(title)}")
    lines.append(f"created: {quote(created)}")
    lines.append(f"captured: {quote(captured)}")
    lines.append(f"content_sha256: {quote(content_sha256)}")
    lines.append(f"revision: {revision}")
    if previous is not None:
        lines.append(f"previous: {quote(previous)}")
    lines.append("---")
    lines.append("")
    text = "\n".join(lines) + "\n" + body
    if not text.endswith("\n"):
        text += "\n"
    return text


def render_chat_body(turns: list[tuple[str, str, str | None]]) -> str:
    blocks = []
    for speaker, text, at in turns:
        head = f"## {speaker}"
        if at:
            head += f" ({at})"
        blocks.append(f"{head}\n\n{text}")
    return "\n\n".join(blocks) + "\n"


def scan_existing(vault, dir_rel: str, safe: str) -> list[dict]:
    """Scan ``<safe>.md`` and ``<safe>.r<n>.md`` frontmatter, sorted by revision."""
    base = vault.resolve_path(dir_rel)
    found: list[dict] = []
    if base.is_dir():
        for path in base.iterdir():
            name = path.name
            revision: int | None = None
            if name == f"{safe}.md":
                revision = 1
            elif name.startswith(f"{safe}.r") and name.endswith(".md"):
                middle = name[len(safe) + 2 : -3]
                if middle.isdigit() and int(middle) >= 2:
                    revision = int(middle)
            if revision is None or not path.is_file():
                continue
            rel = f"{dir_rel}/{name}"
            try:
                front = parse_frontmatter(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            file_revision = front.get("revision")
            if not isinstance(file_revision, int):
                file_revision = revision
            found.append(
                {
                    "rel": rel,
                    "stem": name[:-3],
                    "revision": file_revision,
                    "sort_revision": revision,
                    "content_sha256": front.get("content_sha256"),
                }
            )
    found.sort(key=lambda item: item["sort_revision"])
    return found
