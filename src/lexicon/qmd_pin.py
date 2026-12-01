"""Pinned QMD version. Independent of the lexicon version."""

from __future__ import annotations

from pathlib import Path

QMD_VERSION = "2.9.0"


def qmd_local_bin() -> Path:
    """Return the user-level QMD binary (``$HOME/.local/bin/qmd``).

    ``lexicon setup`` installs the pinned QMD here, and the QMD
    resolver falls back to it when no ``qmd`` is on PATH.
    """
    return Path.home() / ".local" / "bin" / "qmd"
