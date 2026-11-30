"""Vault roots, path resolution, and tier rules."""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
from pathlib import Path

from lexicon.config import MARKER_NAME, Config, load_config
from lexicon.errors import LexiconError

ROOT_ENV_VAR = "LEXICON_ROOT"

_TIERS = {
    "Sources": "sources",
    "Evidence": "evidence",
    "Synthesis": "synthesis",
    "Metadata": "metadata",
}

# ``Sources/Chats/`` and ``Sources/Transcripts/`` are namespaced by origin
# (``Sources/Chats/<origin>/…``), never by area.
_ORIGIN_NAMESPACED_SOURCES = ("Chats", "Transcripts")

_FRONTMATTER_CLOSE_RE = re.compile(r"^(---|\.\.\.)\s*$")
# Safety bound when scanning for the closing ``---`` of an unclosed block.
_FRONTMATTER_SCAN_CAP = 1000


def _default_cache_base() -> Path:
    raw = os.environ.get("XDG_CACHE_HOME") or "~/.cache"
    return Path(raw).expanduser()


def _read_frontmatter_area(path: Path) -> str | None:
    """Read the ``area:`` value from a leading frontmatter block.

    Only lines up to the closing delimiter are read. Returns ``None``
    when the file has no usable frontmatter ``area`` value, and never
    raises: unreadable or missing files also yield ``None``.
    """
    try:
        handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return None
    try:
        first = handle.readline()
        if not first or first.strip() != "---":
            return None
        for _ in range(_FRONTMATTER_SCAN_CAP):
            line = handle.readline()
            if not line:
                return None
            if _FRONTMATTER_CLOSE_RE.match(line):
                return None
            if ":" not in line:
                continue
            key, _, value = line.partition(":")
            if key.strip() != "area":
                continue
            value = value.strip().strip("'\"").strip()
            if value and value.lower() not in ("null", "~"):
                return value
            return None
    except OSError:
        return None
    finally:
        try:
            handle.close()
        except OSError:
            pass
    return None


class Vault:
    """A resolved vault root with its validated marker."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(os.path.abspath(root))
        self.config: Config = load_config(self.root)
        self.vault_id: str = self.config.vault_id
        self.cache_dir: Path = _default_cache_base() / "lexicon" / self.vault_id

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"Vault({str(self.root)!r})"

    def resolve_path(self, rel: str | Path) -> Path:
        """Resolve a vault-relative path, rejecting escapes from the root.

        Raises ``path_outside_vault`` for absolute paths, ``..`` escapes,
        and symlinks whose target lies outside the vault root.
        """
        text = os.fspath(rel)
        if os.path.isabs(text):
            raise LexiconError("path_outside_vault", f"absolute path is not vault-relative: {text}")
        candidate = self.root / text
        resolved = Path(os.path.realpath(candidate))
        root_real = Path(os.path.realpath(self.root))
        if resolved != root_real and root_real not in resolved.parents:
            raise LexiconError("path_outside_vault", f"path escapes the vault: {text}")
        return resolved

    @staticmethod
    def normalize_rel(rel: str | Path) -> str:
        """Normalize a vault-relative path to posix form (``a/b``)."""
        text = os.fspath(rel).replace(os.sep, "/")
        normalized = posixpath.normpath(text)
        if normalized == ".":
            return ""
        return normalized

    def tier_of(self, rel: str | Path) -> str | None:
        """Return the tier for a vault-relative path, or ``None``."""
        normalized = self.normalize_rel(rel)
        top = normalized.split("/", 1)[0] if normalized else ""
        return _TIERS.get(top)

    def area_of(self, rel: str | Path) -> str | None:
        """Return the area for a vault-relative path, or ``None``.

        Covers ``Evidence/<area>/…``, ``Sources/<kind>/<area>/…``,
        ``Synthesis/<area>.md``, ``Synthesis/<area>/…`` and
        ``Synthesis/Direction/<area>.md``.

        ``Sources/Chats/`` and ``Sources/Transcripts/`` are namespaced
        by origin, so they never yield a path-derived area. Reserved
        ``README.md`` scaffold files are never areas.
        """
        normalized = self.normalize_rel(rel)
        parts = normalized.split("/") if normalized else []
        if not parts:
            return None
        top, rest = parts[0], parts[1:]
        if top == "Evidence":
            if not rest or rest[0] in ("", ".", "..", "README.md"):
                return None
            return rest[0]
        if top == "Sources":
            if rest and rest[0] in _ORIGIN_NAMESPACED_SOURCES:
                return None
            if len(rest) >= 2 and rest[1] not in ("", ".", "..", "README.md"):
                return rest[1]
            return None
        if top == "Synthesis":
            if not rest or rest[0] in ("", ".", ".."):
                return None
            if rest[0] in ("Objectives.md", "README.md"):
                return None
            if rest[0] == "Direction":
                if len(rest) == 2 and rest[1].endswith(".md"):
                    stem = rest[1][:-3]
                    if stem in ("", "README"):
                        return None
                    return stem
                return None
            if len(rest) == 1 and rest[0].endswith(".md"):
                return rest[0][:-3] or None
            return rest[0]
        return None

    def source_area(self, rel: str | Path) -> str | None:
        """Return the note's area hint, else its path-derived area.

        The frontmatter ``area:`` value wins when present and non-empty;
        otherwise this falls back to :meth:`area_of`. Only the
        frontmatter block is read, and unreadable files fall back to
        :meth:`area_of` instead of raising.
        """
        try:
            path = self.resolve_path(rel)
        except LexiconError:
            return self.area_of(rel)
        return _read_frontmatter_area(path) or self.area_of(rel)

    def revision(self, rel: str | Path) -> str | None:
        """Return ``sha256:<hex>`` over file bytes, or ``None`` when missing."""
        path = self.resolve_path(rel)
        if not path.is_file():
            return None
        digest = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        return f"sha256:{digest.hexdigest()}"

    @staticmethod
    def resolve_root(explicit: str | Path | None = None, cwd: str | Path | None = None) -> Vault:
        """Resolve the vault root: explicit, ``LEXICON_ROOT``, then walk-up."""
        return resolve_root(explicit=explicit, cwd=cwd)


def _walk_up(start: Path) -> Path | None:
    current = start
    while True:
        if (current / MARKER_NAME).is_file():
            return current
        parent = current.parent
        if parent == current:
            return None
        current = parent


def resolve_root(explicit: str | Path | None = None, cwd: str | Path | None = None) -> Vault:
    """Resolve the vault from ``--root``, ``LEXICON_ROOT``, or walk-up.

    A selected root without a marker, or no marker found at all, raises
    ``root_not_found``. An invalid marker raises ``invalid_marker``.
    """
    if explicit is not None:
        return Vault(explicit)
    from_env = os.environ.get(ROOT_ENV_VAR)
    if from_env:
        return Vault(from_env)
    base = Path(os.path.abspath(cwd if cwd is not None else os.getcwd()))
    found = _walk_up(base)
    if found is None:
        raise LexiconError("root_not_found", f"no {MARKER_NAME} found above {base}")
    return Vault(found)
