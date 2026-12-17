"""Note paths, frontmatter rendering, and content-hash dedupe."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone, tzinfo

from lexicon.capture.meeting_archive import retention_dirs
from lexicon.errors import LexiconError
from lexicon.note_templates import get_template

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
    started_at: str | None = None,
    incomplete: bool = False,
    captured_by: str | None = None,
) -> str:
    """Render a capture note. All frontmatter strings are double-quoted.

    ``incomplete: true`` (an unquoted YAML boolean) marks a transcript the
    source reported as materially sparse; complete notes omit the key.
    """
    lines = ["---"]
    lines.append(f"kind: {quote(kind)}")
    lines.append(f"origin: {quote(origin)}")
    lines.append(f"stable_id: {quote(stable_id)}")
    if area is not None:
        lines.append(f"area: {quote(area)}")
    lines.append(f"title: {quote(title)}")
    lines.append(f"created: {quote(created)}")
    if started_at is not None:
        lines.append(f"started_at: {quote(started_at)}")
    lines.append(f"captured: {quote(captured)}")
    if captured_by is not None:
        lines.append(f"captured_by: {quote(captured_by)}")
    lines.append(f"content_sha256: {quote(content_sha256)}")
    lines.append(f"revision: {revision}")
    if previous is not None:
        lines.append(f"previous: {quote(previous)}")
    if incomplete:
        lines.append("incomplete: true")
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


SLUG_MAX = 60


def _slug(title: str) -> str:
    slug = re.sub(r"[^\w]+", "-", title.strip().lower(), flags=re.UNICODE)
    return slug.strip("-_")


def slugify_title(title: str) -> str:
    """Map a note title to a safe filename slug (unicode-aware)."""
    slug = _slug(title)
    if not slug:
        return "note"
    return slug[:SLUG_MAX].strip("-_") or "note"


_LEADING_DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:-|$)")


def is_valid_date(value: str) -> bool:
    try:
        datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def split_leading_dates(stem: str) -> tuple[list[str], str]:
    """Split ``YYYY-MM-DD-`` prefixes (valid calendar dates only) off a stem.

    ``"2026-12-09-2026-12-08-arms-lab"`` -> ``(["2026-12-09", "2026-12-08"],
    "arms-lab")``. Invalid dates such as ``2026-13-40`` stay in the rest.
    """
    dates: list[str] = []
    rest = stem
    while True:
        match = _LEADING_DATE_RE.match(rest)
        if match is None or not is_valid_date(match.group(1)):
            return dates, rest
        dates.append(match.group(1))
        rest = rest[match.end():]


def simple_stem(date: str, title: str) -> str:
    """Filename stem for a meeting, idea, or clipping: one date prefix.

    A title that already starts with a date (``2026-12-08 ARMS lab``) would
    otherwise produce ``<date>-2026-12-08-arms-lab``; leading title dates
    are dropped from the slug so the stem carries exactly ``date``. The
    full title is kept in the note's frontmatter and heading.
    """
    _, rest = split_leading_dates(_slug(title))
    rest = rest[:SLUG_MAX].strip("-_")
    return f"{date}-{rest}" if rest else date


def parse_instant(value: object) -> datetime | None:
    """Parse an ISO-8601 capture timestamp; naive values are UTC."""
    if not isinstance(value, str) or "T" not in value:
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        instant = datetime.fromisoformat(text)
    except ValueError:
        return None
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=timezone.utc)
    return instant


def local_date(captured: str, zone: tzinfo) -> str:
    """Calendar date of a capture timestamp in ``zone`` (the vault timezone)."""
    instant = parse_instant(captured)
    if instant is None:
        return captured[:10]
    return instant.astimezone(zone).date().isoformat()


def note_dir(kind: str, area: str) -> str:
    """Destination dir for a meeting, idea, or clipping note."""
    if kind == "meeting":
        return f"Sources/Meetings/{area}"
    if kind == "idea":
        return f"Sources/Ideas/{area}"
    if kind == "clipping":
        return "Sources/Clippings"
    raise LexiconError("invalid_kind", f"unknown kind: {kind}")


def hash_simple_note(
    kind: str,
    title: str,
    area: str,
    body: str,
    source: str | None = None,
    url: str | None = None,
) -> str:
    """Hash the semantic content of a meeting/idea/clipping note.

    Capture time and filename are excluded, so repeating unchanged
    content on another day still dedupes to the existing path.
    """
    canonical = json.dumps(
        {
            "kind": kind,
            "title": title,
            "area": area,
            "body": body,
            "source": source or "",
            "url": url or "",
        },
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _template_body(kind: str) -> str:
    """Return the packaged template's Markdown body (after frontmatter)."""
    lines = get_template(kind).splitlines(keepends=True)
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return "".join(lines[index + 1 :])
    return "".join(lines)


_MEETING_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_MEETING_TEMPLATE_HEADING_RE = re.compile(r"^#\s+(.+?)\s*$")
_MEETING_PAREN_RE = re.compile(r"\s*\(.*?\)")
_MEETING_NEUTRAL_DEFAULTS = frozenset({"- (None)", "(Triage distills this later)"})


def _normalize_meeting_heading(name: str) -> str:
    """Canonical key for matching input sections to template sections.

    Case-insensitive; parenthetical qualifiers (``(factual)``), extra
    whitespace, and a trailing colon are ignored so ``Summary``,
    ``summary (factual)``, and ``## Summary:`` all match the template's
    ``Summary (factual)`` section.
    """
    base = _MEETING_PAREN_RE.sub("", name).strip()
    base = base.rstrip(":").strip()
    return re.sub(r"\s+", " ", base).lower()


def _parse_template_meeting_sections(template_body: str) -> list[tuple[str, str]]:
    """Split the packaged meeting template into ``(heading, default)`` pairs."""
    sections: list[tuple[str, str]] = []
    current: str | None = None
    lines: list[str] = []
    for line in template_body.splitlines():
        match = _MEETING_TEMPLATE_HEADING_RE.match(line)
        if match:
            if current is not None:
                sections.append((current, "\n".join(lines).strip()))
            current = match.group(1).strip()
            lines = []
        elif current is not None:
            lines.append(line)
    if current is not None:
        sections.append((current, "\n".join(lines).strip()))
    return sections


def _parse_meeting_input(body: str) -> tuple[str, list[tuple[str, str, str]]]:
    """Split meeting input into a preamble plus sections.

    Returns ``(preamble, [(heading, content, heading_line), ...])`` where
    ``heading`` is the stripped heading text used for template matching and
    ``heading_line`` is the original heading line (level markers intact) so
    unrecognized sections can be appended verbatim. Headings at any level
    (``#`` through ``######``) start a section; text before the first
    heading is the preamble.
    """
    preamble_lines: list[str] = []
    sections: list[tuple[str, str, str]] = []
    current: str | None = None
    current_line: str = ""
    current_lines: list[str] = []
    in_section = False
    for line in body.splitlines():
        match = _MEETING_HEADING_RE.match(line)
        if match:
            if in_section and current is not None:
                sections.append(
                    (current, "\n".join(current_lines).strip(), current_line)
                )
                current_lines = []
            in_section = True
            current = match.group(2).strip()
            current_line = line.strip()
        elif in_section:
            current_lines.append(line)
        else:
            preamble_lines.append(line)
    if in_section and current is not None:
        sections.append(
            (current, "\n".join(current_lines).strip(), current_line)
        )
    return "\n".join(preamble_lines).strip(), sections


def _neutral_meeting_default(default: str) -> str:
    """Neutral content for a meeting section with no supplied input.

    The packaged template's instructional prompts (Atmosphere guidance, AI
    Evaluation bullets, ``Goal:``/``Background:`` scaffolding, empty bullets)
    must never ship as captured content, so anything that is not already the
    neutral ``- (None)`` marker or the triage ``Distilled`` marker collapses
    to ``- (None)``.
    """
    stripped = default.strip()
    if stripped in _MEETING_NEUTRAL_DEFAULTS:
        return stripped
    return "- (None)"


def _render_meeting_body(title: str, body: str, template: str) -> str:
    """Merge meeting input into the packaged template's sections.

    Recognized Markdown sections replace the matching template section;
    unstructured text (the preamble, plus any unrecognized heading bodies
    before the first recognized section) lands in ``Summary (factual)``;
    unrecognized sections after the first recognized one are appended
    verbatim so no input is lost. Every template heading appears exactly
    once.
    """
    tmpl_sections = _parse_template_meeting_sections(template)
    if not tmpl_sections:
        return f"# {title}\n\n{body.strip()}\n"
    tmpl_keys = {
        _normalize_meeting_heading(heading) for heading, _ in tmpl_sections
    }
    summary_key = _normalize_meeting_heading("Summary (factual)")
    preamble, input_sections = _parse_meeting_input(body)

    first_recognized: int | None = None
    for index, (heading, _content, _line) in enumerate(input_sections):
        if _normalize_meeting_heading(heading) in tmpl_keys:
            first_recognized = index
            break

    preamble_parts = [preamble] if preamble.strip() else []
    recognized: dict[str, list[str]] = {}
    extras: list[tuple[str, str]] = []
    for index, (heading, content, heading_line) in enumerate(input_sections):
        key = _normalize_meeting_heading(heading)
        if key in tmpl_keys:
            recognized.setdefault(key, []).append(content)
        elif first_recognized is None or index < first_recognized:
            # Before any recognized section: a stray H1 title or note —
            # drop the heading line and keep its body as unstructured input.
            if content.strip():
                preamble_parts.append(content.strip())
        else:
            # After the first recognized section: keep every unrecognized
            # section as its own verbatim entry. Sections are never merged
            # by normalized heading — distinct headings that normalize
            # alike (``Risks (technical)`` vs ``Risks (legal)``) each keep
            # their original heading line, level markers included.
            extras.append((heading_line, content.strip()))
    preamble_combined = "\n\n".join(
        part for part in preamble_parts if part.strip()
    ).strip()

    out: list[str] = [f"# {title}", ""]
    for heading, default in tmpl_sections:
        key = _normalize_meeting_heading(heading)
        if key == summary_key:
            parts: list[str] = []
            if preamble_combined:
                parts.append(preamble_combined)
            for part in recognized.get(key, []):
                if part.strip():
                    parts.append(part.strip())
            content = "\n\n".join(parts) if parts else _neutral_meeting_default(
                default
            )
        elif key in recognized:
            combined = "\n\n".join(
                part.strip() for part in recognized[key] if part.strip()
            ).strip()
            content = combined if combined else _neutral_meeting_default(default)
        else:
            content = _neutral_meeting_default(default)
        out.append(f"# {heading}")
        out.append(content)
        out.append("")
    for heading_line, combined in extras:
        out.append(heading_line)
        out.append(combined if combined else "- (None)")
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"


def render_simple_body(kind: str, title: str, body: str) -> str:
    """Fill the packaged template body with the title and input text.

    Ideas and clippings replace the ``# Title`` heading and the placeholder
    HTML comment; meetings merge supplied Markdown sections into the
    matching template sections and place unstructured text in
    ``Summary (factual)``.
    """
    template = _template_body(kind).lstrip("\n")
    if kind == "meeting":
        return _render_meeting_body(title, body.strip(), template)
    out = template.replace("# Title", f"# {title}", 1)
    replaced, count = re.subn(r"<!--.*?-->", lambda _m: body, out, flags=re.DOTALL)
    if count:
        return replaced
    return out.rstrip("\n") + "\n\n" + body + "\n"


def render_simple_note(
    *,
    kind: str,
    title: str,
    date: str,
    area: str,
    body: str,
    content_sha256: str,
    captured: str,
    origin: str | None = None,
    source: str | None = None,
    url: str | None = None,
    captured_by: str | None = None,
) -> str:
    """Render a meeting, idea, or clipping note from its template.

    Meetings carry ``date:`` like their template; ideas and clippings
    carry ``created:`` plus the template's tag. All frontmatter strings
    are double-quoted.
    """
    lines = ["---"]
    lines.append(f"kind: {quote(kind)}")
    if kind == "meeting":
        lines.append(f"title: {quote(title)}")
        lines.append(f"date: {quote(date)}")
        lines.append(f"area: {quote(area)}")
    else:
        lines.append(f"area: {quote(area)}")
        lines.append(f"created: {quote(date)}")
        lines.append(f"title: {quote(title)}")
        if kind == "clipping":
            if source:
                lines.append(f"source: {quote(source)}")
            if url:
                lines.append(f"url: {quote(url)}")
        lines.append("tags:")
        lines.append(f"  - {kind}")
    if origin is not None:
        lines.append(f"origin: {quote(origin)}")
    lines.append(f"content_sha256: {quote(content_sha256)}")
    lines.append(f"captured: {quote(captured)}")
    if captured_by is not None:
        lines.append(f"captured_by: {quote(captured_by)}")
    lines.append("---")
    lines.append("")
    text = "\n".join(lines) + "\n" + render_simple_body(kind, title, body)
    if not text.endswith("\n"):
        text += "\n"
    return text


#: Required frontmatter keys per simple kind (validated before any write).
REQUIRED_SIMPLE_FRONTMATTER: dict[str, tuple[str, ...]] = {
    "meeting": ("kind", "title", "date", "area", "content_sha256", "captured"),
    "idea": ("kind", "title", "area", "created", "content_sha256", "captured"),
    "clipping": ("kind", "title", "area", "created", "content_sha256", "captured"),
}


def validate_simple_frontmatter(note: str, kind: str) -> dict:
    """Check a rendered note's required frontmatter; return the parsed block."""
    front = parse_frontmatter(note)
    required = REQUIRED_SIMPLE_FRONTMATTER[kind]
    missing = [key for key in required if not front.get(key)]
    if missing:
        raise LexiconError(
            "invalid_record",
            f"{kind} note is missing frontmatter: {', '.join(missing)}",
        )
    if front.get("kind") != kind:
        raise LexiconError(
            "invalid_record", f"{kind} note has kind {front.get('kind')!r}"
        )
    return front


def scan_simple_existing(vault, dir_rel: str, *, include_archive: bool = False) -> list[dict]:
    """Scan ``*.md`` frontmatter in a simple-note dir, sorted by name."""
    base = vault.resolve_path(dir_rel)
    found: list[dict] = []
    directories = retention_dirs(base) if include_archive else [base]
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            if not path.is_file() or path.suffix != ".md":
                continue
            if path.name.lower() == "readme.md":
                continue
            rel = f"{dir_rel}/{path.relative_to(base).as_posix()}"
            try:
                front = parse_frontmatter(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            found.append({"rel": rel, "content_sha256": front.get("content_sha256")})
    return found


def unique_filename(vault, dir_rel: str, base: str) -> str:
    """Pick ``<base>.md`` (or ``<base>-<n>.md``) that does not exist yet.

    Callers must hold the vault write lock so the check-and-write pair
    cannot race another capture.
    """
    candidate = f"{base}.md"
    if not vault.resolve_path(f"{dir_rel}/{candidate}").exists():
        return candidate
    index = 2
    while True:
        candidate = f"{base}-{index}.md"
        if not vault.resolve_path(f"{dir_rel}/{candidate}").exists():
            return candidate
        index += 1


def scan_existing(vault, dir_rel: str, safe: str, *, include_archive: bool = False) -> list[dict]:
    """Scan ``<safe>.md`` and ``<safe>.r<n>.md`` frontmatter, sorted by revision."""
    base = vault.resolve_path(dir_rel)
    found: list[dict] = []
    directories = retention_dirs(base) if include_archive else [base]
    for directory in directories:
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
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
            rel = f"{dir_rel}/{path.relative_to(base).as_posix()}"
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
