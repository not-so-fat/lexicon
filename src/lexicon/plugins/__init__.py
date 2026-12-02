"""Optional ingestion plugins (Fireflies, HiDock, audio transcription).

The plugins ship inside the ``lexicon-kb`` package as subcommands
(``lexicon fireflies ...``, ``lexicon hidock ...``,
``lexicon audio ...``) with zero runtime dependencies. Plugin
credentials and config live under
``${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/``, never in the vault.
"""

from __future__ import annotations

import os
from pathlib import Path


def plugins_dir() -> Path:
    """Return ``${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins``.

    Always outside any vault; the directory itself is created on demand
    by ``lexicon setup --with``.
    """
    raw = os.environ.get("XDG_CONFIG_HOME") or "~/.config"
    return Path(raw).expanduser() / "lexicon" / "plugins"
