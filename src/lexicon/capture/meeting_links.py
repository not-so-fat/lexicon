"""Transcript-link matching and the VPS meeting-writer guard.

Meeting notes derived from a transcript may only be written by the
VPS meeting-notes runner: Linux, with ``LEXICON_MEETING_WRITER=vps``
set in that service's own environment (outside the synced vault).
Every other host or role (Darwin, an unset writer variable, or a
worker value) is refused before any generation or write. Unrelated
manual notes — a meeting capture with no transcript link, signature,
or transcript origin — stay usable everywhere.

This module is deliberately low-level (no imports from the capture
package's ``__init__``) so both the capture engine and the
meeting-notes runner can share it without a cycle.
"""

from __future__ import annotations

import os
import platform
import re
from pathlib import Path

from lexicon.capture.store import parse_frontmatter
from lexicon.errors import LexiconError

WRITER_ENV = "LEXICON_MEETING_WRITER"
WRITER_VALUE = "vps"

_WIKILINK_RE = re.compile(r"\[\[([^\]\n]+)\]\]")
_TRANSCRIPT_LINK_RE = re.compile(r"Sources/Transcripts/", re.IGNORECASE)
_TRANSCRIPT_ORIGINS = frozenset({"fireflies", "hidock"})

#: Vault folders that hold transcripts, by origin.
TRANSCRIPT_BASES = (
    ("fireflies", "Sources/Transcripts/Fireflies"),
    ("hidock", "Sources/Transcripts/HiDock"),
    ("manual", "Sources/Transcripts/Manual"),
)


def current_platform() -> str:
    """Host OS name as ``platform.system()`` reports it (``Linux``/``Darwin``…)."""
    return platform.system()


def is_vps_writer(
    env: dict | None = None, platform_name: str | None = None
) -> bool:
    """True only on Linux with the VPS writer role explicitly set."""
    values = os.environ if env is None else env
    if values.get(WRITER_ENV) != WRITER_VALUE:
        return False
    host = current_platform() if platform_name is None else platform_name
    return host == "Linux"


def require_vps_writer(
    env: dict | None = None, platform_name: str | None = None
) -> None:
    """Raise ``meeting_writer_required`` unless this process is the VPS writer."""
    if not is_vps_writer(env=env, platform_name=platform_name):
        host = current_platform() if platform_name is None else platform_name
        raise LexiconError(
            "meeting_writer_required",
            "transcript-derived meeting notes are written only by the VPS "
            f"meeting-notes runner (Linux with {WRITER_ENV}={WRITER_VALUE}); "
            f"this host is {host or 'unknown'} with "
            f"{WRITER_ENV}={(os.environ if env is None else env).get(WRITER_ENV)!r}",
        )


def wikilink_targets(text: str) -> list[str]:
    """Raw targets of every ``[[...]]`` wikilink in ``text``, in order."""
    return [match.group(1) for match in _WIKILINK_RE.finditer(text)]


def _normalize_target(target: str) -> str:
    """Link target without alias/heading, ``.md``, or surrounding space."""
    cleaned = target.split("|", 1)[0].split("#", 1)[0].strip()
    if cleaned.endswith(".md"):
        cleaned = cleaned[: -len(".md")]
    return cleaned


def transcript_stems(vault) -> set[str]:
    """Filename stems (lower-cased) of every transcript in the vault."""
    stems: set[str] = set()
    for _origin, base_rel in TRANSCRIPT_BASES:
        base = vault.resolve_path(base_rel)
        if not base.is_dir():
            continue
        for path in base.rglob("*.md"):
            if path.is_file():
                stems.add(path.stem.lower())
    return stems


def unique_transcript_stems(vault) -> set[str]:
    """Stems held by exactly one transcript (safe for basename matching)."""
    counts: dict[str, int] = {}
    for _origin, base_rel in TRANSCRIPT_BASES:
        base = vault.resolve_path(base_rel)
        if not base.is_dir():
            continue
        for path in base.rglob("*.md"):
            if path.is_file():
                key = path.stem.lower()
                counts[key] = counts.get(key, 0) + 1
    return {stem for stem, count in counts.items() if count == 1}


def is_transcript_derived_meeting(
    *,
    kind: str,
    origin: str | None,
    raw: str,
    stems: set[str] | None = None,
) -> bool:
    """True when a meeting capture is derived from a vault transcript.

    A capture counts as transcript-derived when it carries a Fireflies
    or HiDock origin, links a ``Sources/Transcripts/…`` path (with or
    without ``.md``), links a bare transcript basename, or names a
    ``hidock_signature``. Manual meeting notes with none of those stay
    usable on any host.
    """
    if kind != "meeting":
        return False
    if origin is not None and origin.strip().lower() in _TRANSCRIPT_ORIGINS:
        return True
    if "hidock_signature" in raw:
        return True
    for target in wikilink_targets(raw):
        cleaned = _normalize_target(target)
        if _TRANSCRIPT_LINK_RE.search(cleaned):
            return True
        if stems is not None and "/" not in cleaned and cleaned.lower() in stems:
            return True
    return False


def meeting_matches_transcript(
    front: dict,
    text: str,
    *,
    transcript_rel: str,
    stable_id: str | None,
    origin: str | None,
    unique_stems: set[str],
) -> bool:
    """True when a meeting note already accounts for this transcript.

    Matches, across every area and archive, by vault-relative wikilink
    (with or without ``.md``), by a unique legacy basename wikilink, or
    — for HiDock — by ``hidock_signature`` frontmatter equalling the
    transcript's ``stable_id``.
    """
    transcript_clean = _normalize_target(transcript_rel)
    transcript_lower = transcript_clean.lower()
    stem = Path(transcript_clean).stem.lower()
    for target in wikilink_targets(text):
        cleaned = _normalize_target(target)
        if cleaned.lower() == transcript_lower:
            return True
        if (
            "/" not in cleaned
            and cleaned.lower() == stem
            and stem in unique_stems
        ):
            return True
    if origin == "hidock" and stable_id:
        for key in ("hidock_signature", "signature"):
            value = front.get(key)
            if isinstance(value, str) and value.strip() == stable_id.strip():
                return True
    return False


def scan_meeting_notes(vault) -> list[dict]:
    """Every meeting note under ``Sources/Meetings`` with its text/frontmatter.

    Sorted by vault-relative path. Unreadable notes are included with
    empty text so callers can surface them if they matter.
    """
    base_rel = "Sources/Meetings"
    base = vault.resolve_path(base_rel)
    found: list[dict] = []
    if not base.is_dir():
        return found
    paths = sorted(
        (p for p in base.rglob("*.md") if p.is_file()),
        key=lambda p: p.relative_to(base).as_posix(),
    )
    for path in paths:
        rel = f"{base_rel}/{path.relative_to(base).as_posix()}"
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = ""
        found.append(
            {"rel": rel, "text": text, "front": parse_frontmatter(text) if text else {}}
        )
    return found


def find_matching_meeting(
    vault,
    *,
    transcript_rel: str,
    stable_id: str | None,
    origin: str | None,
    unique_stems: set[str] | None = None,
) -> str | None:
    """Vault-relative path of a meeting note for this transcript, if any."""
    stems = unique_stems if unique_stems is not None else unique_transcript_stems(vault)
    for note in scan_meeting_notes(vault):
        if meeting_matches_transcript(
            note["front"],
            note["text"],
            transcript_rel=transcript_rel,
            stable_id=stable_id,
            origin=origin,
            unique_stems=stems,
        ):
            return note["rel"]
    return None
