"""Canonical Fireflies transcript names and identity scanning.

Every Fireflies transcript lives at exactly one path per account and
Fireflies ID::

    Sources/Transcripts/Fireflies/<account>/YYYY-MM-DD_<Title>_<FirefliesID>.md

The date is the meeting date, ``<Title>`` is :func:`sanitize_title` of the
meeting title (the original title stays in the ``title`` frontmatter), and
``<FirefliesID>`` is the vendor ID. Capture and the name migration share
these helpers so both agree on the name and on which existing files
already hold a given ID.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

from lexicon.capture.meeting_archive import PACIFIC as PACIFIC
from lexicon.capture.store import parse_frontmatter, safe_id
from lexicon.errors import LexiconError

MAX_FILENAME_BYTES = 255

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
#: Meeting dates in frontmatter: engine ``YYYY-MM-DD`` (optionally an ISO
#: timestamp) and the legacy Mac ``YYYY/MM/DD`` / ``YYYY.MM.DD`` forms.
_FRONT_DATE_RE = re.compile(r"^(\d{4})([-/.])(\d{2})\2(\d{2})(?:$|[T\s])")
#: ``YYYY-MM-DD_<anything>_<id>`` (optionally a ``.r<n>`` revision suffix).
LEGACY_NAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_(.*)_([^_/]+?)(?:\.r(\d+))?$", re.DOTALL)
_REVISION_RE = re.compile(r"^(.+?)\.r(\d+)$")

def sanitize_title(title: str) -> str:
    """Keep the meeting title verbatim apart from the path separator."""
    return title.replace("/", "-")


def canonical_stem(date: str, title: str, stable_id: str) -> str:
    """Build the literal title path or report an unrepresentable filename."""
    if not _DATE_RE.fullmatch(date or ""):
        raise LexiconError("invalid_record", f"Invalid meeting date: {date!r}")
    stem = f"{date}_{sanitize_title(title)}_{safe_id(stable_id)}"
    if "\x00" in stem or len(f"{stem}.md".encode("utf-8")) > MAX_FILENAME_BYTES:
        raise LexiconError(
            "invalid_filename", f"Fireflies title cannot be stored as a filename for {stable_id}."
        )
    return stem


def canonical_filename(date: str, title: str, stable_id: str) -> str:
    return canonical_stem(date, title, stable_id) + ".md"


def normalize_date(value) -> str | None:
    """``YYYY-MM-DD`` from ``YYYY-MM-DD``/``YYYY/MM/DD``/``YYYY.MM.DD``
    (optionally followed by a time), else ``None``."""
    if not isinstance(value, str):
        return None
    match = _FRONT_DATE_RE.match(value.strip())
    if not match:
        return None
    return f"{match.group(1)}-{match.group(3)}-{match.group(4)}"


def meeting_start(value: object) -> datetime | None:
    """Parse a meeting timestamp, leaving date-only metadata as a date."""
    if not isinstance(value, str) or len(value.strip()) <= 10:
        return None
    try:
        start = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return start if start.tzinfo is not None else start.replace(tzinfo=timezone.utc)


def meeting_date(front: dict) -> str | None:
    """Meeting date (``YYYY-MM-DD``) from note frontmatter, if any.

    Accepts the engine ``created``/``date`` form and the legacy Mac
    ``date: YYYY/MM/DD`` form.
    """
    for key in ("date", "created", "meeting_date"):
        date = normalize_date(front.get(key))
        if date:
            return date
    return None


def front_id(front: dict) -> str | None:
    """Fireflies ID recorded in frontmatter, if any."""
    for key in ("stable_id", "fireflies_id"):
        value = front.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return None


def name_id(stem: str, known: str | None = None) -> str | None:
    """Fireflies ID encoded in a filename stem.

    With ``known``, return it when the stem is ``<id>``, ``<id>.r<n>``,
    ``…_<id>`` or ``…_<id>.r<n>``; otherwise parse the trailing
    ``_<id>`` of a ``YYYY-MM-DD_<title>_<id>`` name. Bare stems that are
    not date/title/ID names return ``None`` without ``known``.
    """
    if known is not None:
        ident = safe_id(known)
        base = stem
        match = _REVISION_RE.match(stem)
        if match and int(match.group(2)) >= 2:
            base = match.group(1)
        if base in (known, ident) or base.endswith(f"_{known}") or base.endswith(
            f"_{ident}"
        ):
            return known
        return None
    match = LEGACY_NAME_RE.match(stem)
    if match:
        return match.group(3)
    return None


def strip_revision(stem: str) -> str:
    """``<base>`` of a ``<base>.r<n>`` stem (n >= 2), else the stem."""
    match = _REVISION_RE.match(stem)
    if match and int(match.group(2)) >= 2:
        return match.group(1)
    return stem


def revision_of(stem: str) -> int:
    match = _REVISION_RE.match(stem)
    if match and int(match.group(2)) >= 2:
        return int(match.group(2))
    return 1


def iter_notes(base: Path):
    """Every ``*.md`` file under ``base`` (recursively), sorted by path."""
    if not base.is_dir():
        return []
    root = base.resolve()
    return sorted(
        (
            p for p in base.rglob("*.md")
            if not p.is_symlink() and p.is_file() and p.name.lower() != "readme.md"
            and p.resolve().is_relative_to(root)
        ),
        key=lambda p: p.as_posix(),
    )


def scan_ids(vault, dir_rel: str, stable_id: str) -> list[dict]:
    """Every note under ``dir_rel`` (recursively) that holds ``stable_id``.

    A note matches when its frontmatter ``stable_id`` equals the ID or,
    lacking an ID in frontmatter, when its filename encodes it (bare ID,
    ``.r<n>`` revision, or legacy ``date_title_ID`` names). Results are
    sorted with the canonical-looking, highest-revision copy last.
    """
    base = vault.resolve_path(dir_rel)
    found: list[dict] = []
    for path in iter_notes(base):
        stem = path.name[:-3]
        try:
            front = parse_frontmatter(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        fid = front_id(front)
        if fid is not None:
            if fid != stable_id:
                continue
        elif name_id(stem, stable_id) is None:
            continue
        rel = f"{dir_rel}/{path.relative_to(base).as_posix()}"
        revision = front.get("revision")
        if not isinstance(revision, int):
            revision = revision_of(stem)
        found.append(
            {
                "rel": rel,
                "stem": stem,
                "revision": revision,
                "sort_revision": revision_of(stem),
                "content_sha256": front.get("content_sha256"),
                "incomplete": front.get("incomplete") in (True, "true"),
            }
        )
    found.sort(key=lambda item: (item["sort_revision"], item["rel"]))
    return found
