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

USER_CONFIG_DIR_NAME = "lexicon"
USER_CONFIG_FILE_NAME = "config.toml"
DEFAULT_ROOT_KEY = "default_root"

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


def user_config_path() -> Path:
    """Return ``${XDG_CONFIG_HOME:-~/.config}/lexicon/config.toml``."""
    raw = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return Path(raw).expanduser() / USER_CONFIG_DIR_NAME / USER_CONFIG_FILE_NAME


def read_default_root() -> str | None:
    """Return the recorded ``default_root``, or ``None`` when unusable.

    Never raises: a missing file, invalid TOML, or a non-string value
    all yield ``None``.
    """
    path = user_config_path()
    if not path.is_file():
        return None
    try:
        import tomllib

        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    value = data.get(DEFAULT_ROOT_KEY)
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def _toml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _is_toml_table_header(line: str) -> bool:
    stripped = line.lstrip()
    if not stripped or stripped.startswith("#"):
        return False
    return stripped.startswith("[")


def _is_default_root_line(line: str) -> bool:
    stripped = line.lstrip()
    if not stripped.startswith(DEFAULT_ROOT_KEY):
        return False
    rest = stripped[len(DEFAULT_ROOT_KEY):].lstrip()
    return rest.startswith("=")


def write_default_root(root: str | Path) -> tuple[Path, bool]:
    """Record ``default_root`` in the user config.

    Returns ``(path, changed)``; ``changed`` is False when the file
    already recorded the same absolute path. Preserves unrelated lines.
    The key is always written at TOML top level (before any table
    header) so ``read_default_root`` can find it.
    """
    target = Path(os.path.abspath(root))
    path = user_config_path()
    desired = f"{DEFAULT_ROOT_KEY} = {_toml_quote(str(target))}\n"
    if path.is_file():
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            text = ""
        else:
            if read_default_root() == str(target):
                return path, False
            lines = text.splitlines(keepends=True)
            first_header: int | None = None
            for pos, line in enumerate(lines):
                if _is_toml_table_header(line):
                    first_header = pos
                    break
            top_end = first_header if first_header is not None else len(lines)
            top_matches = [
                pos for pos in range(top_end) if _is_default_root_line(lines[pos])
            ]
            if top_matches:
                lines[top_matches[0]] = desired
                for pos in reversed(top_matches[1:]):
                    del lines[pos]
                path.write_text("".join(lines), encoding="utf-8")
                return path, True
            if first_header is None:
                suffix = "" if not text or text.endswith("\n") else "\n"
                path.write_text(f"{text}{suffix}{desired}", encoding="utf-8")
                return path, True
            if first_header > 0 and not lines[first_header - 1].endswith("\n"):
                lines[first_header - 1] = lines[first_header - 1] + "\n"
            lines.insert(first_header, desired)
            path.write_text("".join(lines), encoding="utf-8")
            return path, True
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(desired, encoding="utf-8")
    return path, True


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

    def canonical_rel(self, rel: str | Path) -> str:
        """Vault-relative posix form of the resolved path.

        Symlinks whose target stays inside the vault collapse to the
        real location, so an in-vault alias and its target share one
        canonical form. Raises ``path_outside_vault`` exactly as
        :meth:`resolve_path` does.
        """
        resolved = self.resolve_path(rel)
        root_real = Path(os.path.realpath(self.root))
        if resolved == root_real:
            return ""
        return resolved.relative_to(root_real).as_posix()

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
        """Resolve the vault root: explicit, ``LEXICON_ROOT``, walk-up, default."""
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
    """Resolve the vault from ``--root``, ``LEXICON_ROOT``, walk-up, default.

    Falls back last to ``default_root`` in the user config recorded by
    ``lexicon setup``. A selected root without a marker, or no marker
    found at all, raises ``root_not_found``. An invalid marker raises
    ``invalid_marker``.
    """
    if explicit is not None:
        return Vault(explicit)
    from_env = os.environ.get(ROOT_ENV_VAR)
    if from_env:
        return Vault(from_env)
    base = Path(os.path.abspath(cwd if cwd is not None else os.getcwd()))
    found = _walk_up(base)
    if found is not None:
        return Vault(found)
    default = read_default_root()
    if default:
        return Vault(default)
    raise LexiconError("root_not_found", f"no {MARKER_NAME} found above {base}")
