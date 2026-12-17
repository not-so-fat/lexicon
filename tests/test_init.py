"""``lexicon init``: Key structure layout, marker, and idempotent re-runs."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from lexicon.cli import main
from lexicon.config import load_config

REPO_ROOT = Path(__file__).resolve().parent.parent

KEY_PATHS = [
    "Sources/Chats",
    "Sources/Ideas",
    "Sources/Meetings",
    "Sources/Transcripts",
    "Sources/Clippings",
    "Sources/README.md",
    "Evidence",
    "Evidence/README.md",
    "Synthesis/Direction/Lenses",
    "Synthesis/Objectives.md",
    "Synthesis/README.md",
    "Metadata/pending",
    "Metadata/recap",
    "Metadata/review",
    "Metadata/README.md",
    ".lexicon.toml",
]


def test_init_then_info_reports_identity(tmp_path, monkeypatch, capsys):
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    target = tmp_path / "my-vault"

    assert main(["init", str(target)]) == 0
    capsys.readouterr()
    assert main(["--root", str(target), "--json", "info"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["vault_id"].startswith("my-vault-")
    assert payload["schema_version"] == 1
    assert payload["cache_dir"].startswith(str(cache))
    assert payload["cache_dir"] == str(cache / "lexicon" / payload["vault_id"])


def test_init_creates_every_key_structure_path(vault):
    for rel in KEY_PATHS:
        assert (vault / rel).exists(), rel


def test_init_marker_matches_design_example(vault):
    text = (vault / ".lexicon.toml").read_text(encoding="utf-8")
    for line in (
        'new_evidence = "auto_approve"',
        'synthesis_edit = "require_approval"',
        'idea_create = "auto_approve"',
        'idea_status = "require_approval"',
        'direction_edit = "require_approval"',
        'objectives_edit = "require_approval"',
        "[triage.self_retire]",
        "enabled = true",
        "window_hours = 24",
        "interval_minutes = 3",
    ):
        assert line in text
    config = load_config(vault)
    assert config.self_retire_enabled is True
    assert config.self_retire_window_hours == 24


def test_default_vault_id_is_slug_plus_hex(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    target = tmp_path / "My Vault"
    assert main(["init", str(target)]) == 0
    vault_id = load_config(target).vault_id
    assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", vault_id)
    assert vault_id.startswith("my-vault-")
    assert re.fullmatch(r"[0-9a-f]{6}", vault_id.rsplit("-", 1)[1])


def test_explicit_vault_id_is_honored(tmp_path, capsys):
    target = tmp_path / "v"
    assert main(["init", str(target), "--vault-id", "custom-id_1"]) == 0
    assert load_config(target).vault_id == "custom-id_1"


def test_second_init_creates_nothing_and_preserves_edits(vault, capsys):
    readme = vault / "Sources" / "README.md"
    readme.write_text("owner-edited\n", encoding="utf-8")
    before = readme.read_bytes()

    assert main(["--json", "init", str(vault)]) == 0
    payload = json.loads(capsys.readouterr().out)

    assert payload["created"] == []
    assert readme.read_bytes() == before


def test_init_repairs_missing_paths_only(vault, capsys):
    (vault / "Evidence" / "README.md").unlink()
    marker_before = (vault / ".lexicon.toml").read_bytes()

    assert main(["--json", "init", str(vault)]) == 0
    payload = json.loads(capsys.readouterr().out)

    assert payload["created"] == ["Evidence/README.md"]
    assert (vault / "Evidence" / "README.md").is_file()
    assert (vault / ".lexicon.toml").read_bytes() == marker_before


def test_init_writes_no_note_templates(tmp_path, monkeypatch, capsys):
    """Note templates are served by ``lexicon template``, never copied."""
    from importlib import resources

    from lexicon.note_templates import KINDS

    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    target = tmp_path / "v"
    assert main(["init", str(target)]) == 0
    capsys.readouterr()

    assert not (target / ".cursor").exists()
    assert not (target / "Templates").exists()

    packaged = {
        (resources.files("lexicon") / "templates" / "notes"
         / f"{kind}.md").read_text(encoding="utf-8")
        for kind in KINDS
    }
    for path in sorted(target.rglob("*")):
        rel = str(path.relative_to(target))
        assert "_template.md" not in rel, rel
        if path.is_file():
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            assert text not in packaged, rel


def test_python_m_module_matches_lexicon_script(tmp_path, monkeypatch):
    """``python3 -m lexicon`` stays equivalent to the installed script."""
    cache = tmp_path / "cache"
    cache.mkdir()
    env = dict(os.environ, XDG_CACHE_HOME=str(cache), PYTHONPATH=str(REPO_ROOT / "src"))
    env.pop("LEXICON_ROOT", None)
    target = tmp_path / "sub"
    proc = subprocess.run(
        [sys.executable, "-m", "lexicon", "init", str(target)],
        capture_output=True, text=True, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    proc = subprocess.run(
        [sys.executable, "-m", "lexicon", "--root", str(target), "--json", "info"],
        capture_output=True, text=True, env=env,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["schema_version"] == 1
