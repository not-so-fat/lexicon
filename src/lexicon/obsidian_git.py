"""Obsidian Git auto-sync inspection (reused by setup and doctor).

Obsidian Git stores per-device settings in
``<vault>/.obsidian/plugins/obsidian-git/data.json`` (gitignored in real
vaults). Lexicon owns Git for the vault, so the automatic keys must be off:
interval keys at ``0``, boolean keys at ``false``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

AUTO_INTERVAL_KEYS = ("autoSaveInterval", "autoPushInterval", "autoPullInterval")
AUTO_BOOL_KEYS = ("autoPullOnBoot", "autoBackupAfterFileChange")
AUTO_KEYS = AUTO_INTERVAL_KEYS + AUTO_BOOL_KEYS

PLUGIN_REL = Path(".obsidian") / "plugins" / "obsidian-git" / "data.json"
BACKUP_SUFFIX = ".lexicon-bak"

_INDENT_RE = re.compile(r"^( +|\t+)\"")


def data_path(root: str | Path) -> Path:
    """Return the Obsidian Git settings path for a vault root."""
    return Path(root) / PLUGIN_REL


def backup_path(root: str | Path) -> Path:
    """Return the Lexicon backup path next to ``data.json``."""
    path = data_path(root)
    return Path(f"{path}{BACKUP_SUFFIX}")


def _is_off(key: str, value: object) -> bool:
    """Return True when an auto key value counts as disabled."""
    if value is None:
        return True
    if isinstance(value, bool):
        return not value
    if isinstance(value, (int, float)):
        return value == 0
    if isinstance(value, str):
        text = value.strip().lower()
        return text in ("", "0", "false", "off", "no")
    return False


def inspect(root: str | Path) -> dict:
    """Inspect Obsidian Git auto-sync settings for a vault root.

    Returns ``{"present", "path", "valid", "enabled", "all_off", "data"}``
    where ``enabled`` maps each auto key that is currently on to its value.
    Missing keys count as off. Never raises on missing or invalid files.
    """
    path = data_path(root)
    if not path.is_file():
        return {
            "present": False,
            "path": str(path),
            "valid": True,
            "enabled": {},
            "all_off": True,
            "data": None,
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {
            "present": True,
            "path": str(path),
            "valid": False,
            "enabled": {},
            "all_off": False,
            "data": None,
        }
    if not isinstance(data, dict):
        return {
            "present": True,
            "path": str(path),
            "valid": False,
            "enabled": {},
            "all_off": False,
            "data": None,
        }
    enabled: dict[str, object] = {}
    for key in AUTO_KEYS:
        if key in data and not _is_off(key, data[key]):
            enabled[key] = data[key]
    return {
        "present": True,
        "path": str(path),
        "valid": True,
        "enabled": enabled,
        "all_off": not enabled,
        "data": data,
    }


def detect_indent(text: str) -> int | str | None:
    """Detect the JSON indentation style: spaces, tabs, or None (compact)."""
    if "\n" not in text:
        return None
    spaces: list[int] = []
    for line in text.splitlines():
        match = _INDENT_RE.match(line)
        if not match:
            continue
        prefix = match.group(1)
        if prefix.startswith("\t"):
            return "\t"
        spaces.append(len(prefix))
    if not spaces:
        return None
    return min(spaces)


def fix(root: str | Path) -> dict:
    """Zero the auto keys, preserving other keys and indentation style.

    Writes a byte-identical backup to ``data.json.lexicon-bak`` first.
    Returns ``{"fixed", "backup", "path"}``. Raises ``OSError``/
    ``ValueError`` when the settings cannot be read or parsed.
    """
    path = data_path(root)
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"invalid Obsidian Git settings: {path}")
    indent = detect_indent(text)
    trailing_newline = text.endswith("\n")
    backup = backup_path(root)
    backup.write_bytes(raw)
    fixed: list[str] = []
    for key in AUTO_INTERVAL_KEYS:
        if key in data and not _is_off(key, data[key]):
            data[key] = 0
            fixed.append(key)
    for key in AUTO_BOOL_KEYS:
        if key in data and not _is_off(key, data[key]):
            data[key] = False
            fixed.append(key)
    new_text = json.dumps(data, indent=indent, ensure_ascii=False)
    if trailing_newline and not new_text.endswith("\n"):
        new_text += "\n"
    path.write_text(new_text, encoding="utf-8")
    return {"fixed": fixed, "backup": str(backup), "path": str(path)}
