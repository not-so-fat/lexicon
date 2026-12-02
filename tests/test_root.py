"""Root resolution: ``--root`` beats ``LEXICON_ROOT`` beats walk-up beats default."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.errors import LexiconError
from lexicon.vault import Vault, resolve_root


def _init_raw(target: Path, vault_id: str = "test-vault") -> Path:
    """Write a minimal marker without going through ``lexicon init``."""
    target.mkdir(parents=True, exist_ok=True)
    (target / ".lexicon.toml").write_text(
        f'vault_id = "{vault_id}"\nschema_version = 1\n', encoding="utf-8"
    )
    return target


def test_explicit_root_beats_env_and_walkup(tmp_path, monkeypatch):
    first = _init_raw(tmp_path / "first", "first-vault")
    second = _init_raw(tmp_path / "second", "second-vault")
    nested = second / "Synthesis"
    nested.mkdir()
    monkeypatch.setenv("LEXICON_ROOT", str(second))

    vault = resolve_root(explicit=str(first), cwd=str(nested))

    assert vault.root == first
    assert vault.vault_id == "first-vault"


def test_env_root_beats_walkup(tmp_path, monkeypatch):
    inner = _init_raw(tmp_path / "outer" / "inner", "inner-vault")
    elsewhere = _init_raw(tmp_path / "elsewhere", "elsewhere-vault")
    monkeypatch.setenv("LEXICON_ROOT", str(elsewhere))

    vault = resolve_root(cwd=str(inner))

    assert vault.root == elsewhere
    assert vault.vault_id == "elsewhere-vault"


def test_walkup_finds_nearest_marker(tmp_path, monkeypatch):
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    outer = _init_raw(tmp_path / "outer", "outer-vault")
    inner = _init_raw(outer / "inner", "inner-vault")
    deep = inner / "a" / "b"
    deep.mkdir(parents=True)

    assert resolve_root(cwd=str(deep)).vault_id == "inner-vault"
    assert resolve_root(cwd=str(outer)).vault_id == "outer-vault"


def test_no_marker_anywhere_raises_root_not_found(tmp_path, monkeypatch):
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(LexiconError) as excinfo:
        resolve_root(cwd=str(empty))
    assert excinfo.value.code == "root_not_found"


def test_explicit_root_without_marker_raises_root_not_found(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(LexiconError) as excinfo:
        resolve_root(explicit=str(empty))
    assert excinfo.value.code == "root_not_found"


def test_cli_explicit_root_without_marker_exits_2(tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()

    code = main(["--root", str(empty), "--json", "info"])

    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "ok": False,
        "error": {"code": "root_not_found", "message": payload["error"]["message"]},
    }


def test_cli_root_flag_wins_over_env(tmp_path, monkeypatch, capsys):
    first = _init_raw(tmp_path / "first", "first-vault")
    second = _init_raw(tmp_path / "second", "second-vault")
    monkeypatch.setenv("LEXICON_ROOT", str(second))

    code = main(["--root", str(first), "--json", "info"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["root"] == str(first)
    assert payload["vault_id"] == "first-vault"


def test_cli_env_root_resolves_without_flag(tmp_path, monkeypatch, capsys):
    target = _init_raw(tmp_path / "target", "target-vault")
    monkeypatch.setenv("LEXICON_ROOT", str(target))
    monkeypatch.chdir(tmp_path)

    code = main(["--json", "info"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["root"] == str(target)


def test_cli_walkup_resolves_from_nested_cwd(vault, monkeypatch, capsys):
    nested = vault / "Synthesis" / "Direction"
    monkeypatch.chdir(nested)

    code = main(["--json", "info"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["root"] == str(vault)


def test_cache_dir_honors_xdg_cache_home(vault):
    vault = Vault(vault)
    assert str(vault.cache_dir).startswith(os.environ["XDG_CACHE_HOME"])
    assert vault.cache_dir == (
        Path(os.environ["XDG_CACHE_HOME"]) / "lexicon" / vault.vault_id
    )


def test_cache_dir_defaults_to_home_cache(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    target = _init_raw(tmp_path / "target", "target-vault")
    vault = Vault(target)
    assert vault.cache_dir == Path("~/.cache").expanduser() / "lexicon" / "target-vault"


def _isolate_config(tmp_path, monkeypatch) -> Path:
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    return config


def test_default_root_used_when_no_other(tmp_path, monkeypatch):
    _isolate_config(tmp_path, monkeypatch)
    target = _init_raw(tmp_path / "default-target", "default-vault")
    from lexicon.vault import write_default_root

    write_default_root(target)
    empty = tmp_path / "empty"
    empty.mkdir()
    vault = resolve_root(cwd=str(empty))
    assert vault.root == target
    assert vault.vault_id == "default-vault"


def test_explicit_beats_default(tmp_path, monkeypatch):
    _isolate_config(tmp_path, monkeypatch)
    first = _init_raw(tmp_path / "first", "first-vault")
    second = _init_raw(tmp_path / "second", "second-vault")
    from lexicon.vault import write_default_root

    write_default_root(second)
    assert resolve_root(explicit=str(first)).vault_id == "first-vault"


def test_env_beats_default(tmp_path, monkeypatch):
    _isolate_config(tmp_path, monkeypatch)
    first = _init_raw(tmp_path / "first", "first-vault")
    second = _init_raw(tmp_path / "second", "second-vault")
    from lexicon.vault import write_default_root

    write_default_root(second)
    monkeypatch.setenv("LEXICON_ROOT", str(first))
    assert resolve_root(cwd=str(second)).vault_id == "first-vault"


def test_walkup_beats_default(tmp_path, monkeypatch):
    _isolate_config(tmp_path, monkeypatch)
    inner = _init_raw(tmp_path / "outer" / "inner", "inner-vault")
    elsewhere = _init_raw(tmp_path / "elsewhere", "elsewhere-vault")
    from lexicon.vault import write_default_root

    write_default_root(elsewhere)
    assert resolve_root(cwd=str(inner)).vault_id == "inner-vault"


def test_invalid_default_config_ignored(tmp_path, monkeypatch):
    config = _isolate_config(tmp_path, monkeypatch)
    bad = config / "lexicon" / "config.toml"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("default_root = [oops\n", encoding="utf-8")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(LexiconError) as excinfo:
        resolve_root(cwd=str(empty))
    assert excinfo.value.code == "root_not_found"


def test_write_default_root_inserts_before_table(tmp_path, monkeypatch):
    import tomllib

    config = _isolate_config(tmp_path, monkeypatch)
    target = _init_raw(tmp_path / "target", "target-vault")
    from lexicon.vault import read_default_root, write_default_root

    seeded = config / "lexicon" / "config.toml"
    seeded.parent.mkdir(parents=True, exist_ok=True)
    seeded.write_text('[other]\nkey = "keep"\n', encoding="utf-8")

    path, changed = write_default_root(target)

    assert changed is True
    assert read_default_root() == str(target)
    with path.open("rb") as fh:
        data = tomllib.load(fh)
    assert data["default_root"] == str(target)
    assert data["other"]["key"] == "keep"

    _, again = write_default_root(target)
    assert again is False


def test_write_default_root_replaces_top_level_before_table(
    tmp_path, monkeypatch
):
    import tomllib

    config = _isolate_config(tmp_path, monkeypatch)
    first = _init_raw(tmp_path / "first", "first-vault")
    second = _init_raw(tmp_path / "second", "second-vault")
    from lexicon.vault import read_default_root, write_default_root

    seeded = config / "lexicon" / "config.toml"
    seeded.parent.mkdir(parents=True, exist_ok=True)
    seeded.write_text(
        f'default_root = "{first}"\n[other]\nkey = "keep"\n',
        encoding="utf-8",
    )

    _, changed = write_default_root(second)

    assert changed is True
    assert read_default_root() == str(second)
    with seeded.open("rb") as fh:
        data = tomllib.load(fh)
    assert data["default_root"] == str(second)
    assert data["other"]["key"] == "keep"
