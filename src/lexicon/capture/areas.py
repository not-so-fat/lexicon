"""Area registry: validate ``--area`` against ``Metadata/area_registry.md``.

Meeting, idea, and clipping captures require a registered area. The
registry is a Markdown file listing one area slug per bullet (canonical),
with plain single-slug lines, ``areas:``/``area:`` frontmatter entries,
and first-column table cells accepted leniently so hand-edited files keep
working. HTML comments (``<!-- ... -->``) are stripped before parsing, so
commented examples register nothing. Membership is exact and case-sensitive.
"""

from __future__ import annotations

import re

from lexicon.errors import LexiconError

REGISTRY_REL = "Metadata/area_registry.md"

#: Same slug shape as triage plan areas.
AREA_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

_BULLET_RE = re.compile(r"^[-*+]\s+(.+)$")
_ORDERED_RE = re.compile(r"^\d+[.)]\s+(.+)$")
_AREAS_KEY_RE = re.compile(r"^areas?\s*:\s*(.+)$", re.IGNORECASE)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _clean_token(raw: str) -> str:
    return raw.strip().strip("`'\".,;:!?()[]")


def _strip_html_comments(text: str) -> str:
    """Remove ``<!-- ... -->`` spans so commented examples stay inactive.

    Closed spans (single-line, multi-line, chained, or inline) are
    replaced by the newlines they contain, preserving the surrounding
    line structure; a trailing unclosed ``<!--`` comments out the rest
    of the file.
    """
    stripped = _COMMENT_RE.sub(
        lambda match: "\n" * match.group(0).count("\n"), text
    )
    opener = stripped.find("<!--")
    if opener != -1:
        stripped = stripped[:opener]
    return stripped


def load_registered_areas(vault) -> set[str]:
    """Return the area slugs listed in the registry (empty when missing).

    Never raises: a missing or unreadable registry simply registers no
    areas, so every area is unknown until the owner lists it.
    """
    try:
        path = vault.resolve_path(REGISTRY_REL)
        text = _strip_html_comments(path.read_text(encoding="utf-8"))
    except (OSError, LexiconError):
        return set()
    areas: set[str] = set()
    in_fence = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("```") or line.startswith("~~~"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if line.startswith("#"):
            continue
        if line in ("---", "..."):
            continue
        if line.startswith("|"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if cells and AREA_RE.fullmatch(cells[0]):
                areas.add(cells[0])
            continue
        bullet = _BULLET_RE.match(line) or _ORDERED_RE.match(line)
        if bullet:
            rest = bullet.group(1).strip()
            token = _clean_token(rest.split()[0]) if rest.split() else ""
            if AREA_RE.fullmatch(token):
                areas.add(token)
            continue
        keyed = _AREAS_KEY_RE.match(line)
        if keyed:
            rest = keyed.group(1).strip().strip("[]")
            for part in re.split(r"[,\s]+", rest):
                token = _clean_token(part)
                if AREA_RE.fullmatch(token):
                    areas.add(token)
            continue
        if AREA_RE.fullmatch(line):
            areas.add(line)
    return areas


def registry_exists(vault) -> bool:
    """Return True when the registry file exists in the vault."""
    try:
        return vault.resolve_path(REGISTRY_REL).is_file()
    except (OSError, LexiconError):
        return False


def validate_area(vault, area: str) -> str:
    """Validate an area slug and its registry membership.

    Raises ``invalid_params`` for empty or unsafe slugs (path separators,
    ``..``, reserved names, or characters outside the slug alphabet) and
    ``unknown_area`` when the slug is well-formed but not registered.
    Returns the stripped slug.
    """
    candidate = area.strip() if isinstance(area, str) else ""
    if not candidate:
        raise LexiconError("invalid_params", "--area must be a non-empty slug")
    if (
        "/" in candidate
        or "\\" in candidate
        or candidate in (".", "..")
        or candidate.lower() == "readme.md"
    ):
        raise LexiconError("invalid_params", f"invalid area: {candidate!r}")
    if not AREA_RE.fullmatch(candidate):
        raise LexiconError(
            "invalid_params",
            f"invalid area: {candidate!r} "
            "(want [A-Za-z0-9][A-Za-z0-9._-]*)",
        )
    if not registry_exists(vault):
        raise LexiconError(
            "unknown_area",
            f"area registry missing: {REGISTRY_REL} "
            "(register areas there first)",
        )
    if candidate not in load_registered_areas(vault):
        raise LexiconError(
            "unknown_area",
            f"unknown area: {candidate!r} (not listed in {REGISTRY_REL})",
        )
    return candidate
