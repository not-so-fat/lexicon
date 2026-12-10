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


@pytest.fixture(autouse=True)
def isolated_state(tmp_path_factory, monkeypatch):
    """Keep scheduled-fetch checkpoints out of the real ``~/.local/state``."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))


@pytest.fixture(autouse=True)
def archive_clock(monkeypatch):
    """Keep historical fixtures in the active window unless testing retention."""
    from datetime import date

    from lexicon.capture import meeting_archive

    real_cutoff = meeting_archive.retention_cutoff
    monkeypatch.setattr(
        meeting_archive, "retention_cutoff",
        lambda now=None: real_cutoff(now) if now is not None else date(2000, 1, 1),
    )
