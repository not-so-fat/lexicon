"""Marker validation: ``.lexicon.toml`` schema, types, and defaults."""

from __future__ import annotations

import pytest

from lexicon.config import CHANGE_TYPES, load_config
from lexicon.errors import LexiconError


def _write_marker(path, body: str):
    path.write_text(body, encoding="utf-8")


def test_valid_marker_loads(vault):
    config = load_config(vault)
    assert config.vault_id
    assert config.schema_version == 1
    assert config.sync_interval_minutes == 3
    assert config.search_mode == "bm25"
    assert config.search_qmd_bin is None
    assert config.approval["new_evidence"] == "auto_approve"
    assert config.approval["synthesis_edit"] == "require_approval"


def test_missing_marker_raises_root_not_found(tmp_path):
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "root_not_found"


def test_missing_vault_id_raises_invalid_marker(tmp_path):
    _write_marker(tmp_path / ".lexicon.toml", 'schema_version = 1\n')
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"


@pytest.mark.parametrize("vault_id", ["-bad", ".bad", "bad!", "has space", "x" * 65, ""])
def test_bad_vault_id_raises_invalid_marker(tmp_path, vault_id):
    _write_marker(
        tmp_path / ".lexicon.toml",
        f'vault_id = "{vault_id}"\nschema_version = 1\n',
    )
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"


def test_schema_version_2_raises_unsupported_schema(tmp_path):
    _write_marker(
        tmp_path / ".lexicon.toml", 'vault_id = "v1"\nschema_version = 2\n'
    )
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "unsupported_schema"


def test_unknown_approval_type_raises_invalid_marker(tmp_path):
    _write_marker(
        tmp_path / ".lexicon.toml",
        'vault_id = "v1"\nschema_version = 1\n'
        '[triage.approval]\nnew_magic = "auto_approve"\n',
    )
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"


def test_unknown_approval_value_raises_invalid_marker(tmp_path):
    _write_marker(
        tmp_path / ".lexicon.toml",
        'vault_id = "v1"\nschema_version = 1\n'
        '[triage.approval]\nnew_evidence = "sometimes"\n',
    )
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"


def test_omitted_approval_types_resolve_to_require_approval(tmp_path):
    _write_marker(
        tmp_path / ".lexicon.toml",
        'vault_id = "v1"\nschema_version = 1\n'
        '[triage.approval]\nnew_evidence = "auto_approve"\n',
    )
    config = load_config(tmp_path)
    assert config.approval["new_evidence"] == "auto_approve"
    for change_type in CHANGE_TYPES:
        assert change_type in config.approval
        if change_type != "new_evidence":
            assert config.approval[change_type] == "require_approval"


def test_missing_triage_block_defaults_all_to_require_approval(tmp_path):
    _write_marker(tmp_path / ".lexicon.toml", 'vault_id = "v1"\nschema_version = 1\n')
    config = load_config(tmp_path)
    assert set(config.approval) == set(CHANGE_TYPES)
    assert set(config.approval.values()) == {"require_approval"}


def test_triage_owner_id_loads_for_authenticated_message_checks(tmp_path):
    _write_marker(
        tmp_path / ".lexicon.toml",
        'vault_id = "v1"\nschema_version = 1\n[triage]\nowner_id = "owner-42"\n',
    )
    assert load_config(tmp_path).owner_id == "owner-42"


@pytest.mark.parametrize("owner_id", ["", "   ", 42, True])
def test_bad_triage_owner_id_raises_invalid_marker(tmp_path, owner_id):
    encoded = f'"{owner_id}"' if isinstance(owner_id, str) else str(owner_id).lower()
    _write_marker(
        tmp_path / ".lexicon.toml",
        f'vault_id = "v1"\nschema_version = 1\n[triage]\nowner_id = {encoded}\n',
    )
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"


def test_unknown_top_level_key_raises_invalid_marker(tmp_path):
    _write_marker(
        tmp_path / ".lexicon.toml",
        'vault_id = "v1"\nschema_version = 1\nfrobnicate = true\n',
    )
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"


@pytest.mark.parametrize("interval", [0, 1441, "3", True, 2.5])
def test_bad_sync_interval_raises_invalid_marker(tmp_path, interval):
    _write_marker(
        tmp_path / ".lexicon.toml",
        f'vault_id = "v1"\nschema_version = 1\n[sync]\ninterval_minutes = {interval!r}\n'
        if isinstance(interval, str)
        else f'vault_id = "v1"\nschema_version = 1\n[sync]\ninterval_minutes = {interval}\n',
    )
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"


def test_bad_search_mode_raises_invalid_marker(tmp_path):
    _write_marker(
        tmp_path / ".lexicon.toml",
        'vault_id = "v1"\nschema_version = 1\n[search]\nmode = "vector"\n',
    )
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"


def test_lint_defaults_match_spec(tmp_path):
    _write_marker(tmp_path / ".lexicon.toml", 'vault_id = "v1"\nschema_version = 1\n')
    config = load_config(tmp_path)
    assert config.lint == {
        "synthesis_cap": 120,
        "direction_cap": 60,
        "lens_cap": 220,
        "objectives_cap": 5,
    }


def test_self_retire_defaults_when_table_absent(tmp_path):
    _write_marker(tmp_path / ".lexicon.toml", 'vault_id = "v1"\nschema_version = 1\n')
    config = load_config(tmp_path)
    assert config.self_retire_enabled is True
    assert config.self_retire_window_hours == 24


def test_self_retire_valid_overrides_load(tmp_path):
    _write_marker(
        tmp_path / ".lexicon.toml",
        'vault_id = "v1"\nschema_version = 1\n'
        "[triage.self_retire]\nenabled = false\nwindow_hours = 48\n",
    )
    config = load_config(tmp_path)
    assert config.self_retire_enabled is False
    assert config.self_retire_window_hours == 48


@pytest.mark.parametrize(
    "body",
    [
        "[triage.self_retire]\nenabled = false\n",
        "[triage.self_retire]\nwindow_hours = 1\n",
        "[triage.self_retire]\nwindow_hours = 720\n",
    ],
)
def test_self_retire_partial_table_keeps_other_default(tmp_path, body):
    _write_marker(
        tmp_path / ".lexicon.toml",
        f'vault_id = "v1"\nschema_version = 1\n{body}',
    )
    config = load_config(tmp_path)
    if "enabled" in body:
        assert config.self_retire_enabled is False
        assert config.self_retire_window_hours == 24
    else:
        assert config.self_retire_enabled is True
        assert config.self_retire_window_hours in (1, 720)


def test_self_retire_unknown_key_raises_invalid_marker(tmp_path):
    _write_marker(
        tmp_path / ".lexicon.toml",
        'vault_id = "v1"\nschema_version = 1\n'
        "[triage.self_retire]\nwindow = 24\n",
    )
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"


@pytest.mark.parametrize("enabled", ['"yes"', "1", "0"])
def test_self_retire_non_bool_enabled_raises_invalid_marker(tmp_path, enabled):
    _write_marker(
        tmp_path / ".lexicon.toml",
        f'vault_id = "v1"\nschema_version = 1\n'
        f"[triage.self_retire]\nenabled = {enabled}\n",
    )
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"


@pytest.mark.parametrize("window", ["0", "721", "-1", '"24"', "24.5", "true"])
def test_self_retire_bad_window_hours_raises_invalid_marker(tmp_path, window):
    _write_marker(
        tmp_path / ".lexicon.toml",
        f'vault_id = "v1"\nschema_version = 1\n'
        f"[triage.self_retire]\nwindow_hours = {window}\n",
    )
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"


def test_unparseable_marker_raises_invalid_marker(tmp_path):
    _write_marker(tmp_path / ".lexicon.toml", "vault_id = [unclosed\n")
    with pytest.raises(LexiconError) as excinfo:
        load_config(tmp_path)
    assert excinfo.value.code == "invalid_marker"
