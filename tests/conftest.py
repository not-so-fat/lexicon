"""Engine fixtures: every test builds a temporary vault, never a real one."""

from __future__ import annotations

from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.vault import Vault


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fresh ``lexicon init`` vault with an isolated cache dir."""
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    root = tmp_path / "vault"
    assert main(["init", str(root)]) == 0
    return root


@pytest.fixture
def open_vault(vault: Path) -> Vault:
    """The ``vault`` fixture root resolved as a ``Vault``."""
    return Vault(vault)
