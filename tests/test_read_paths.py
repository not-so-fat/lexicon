"""``lexicon read``: content, tier, area, revision, heading sections, escapes."""

from __future__ import annotations

import hashlib
import json

import pytest

from lexicon.cli import main
from lexicon.vault import Vault

NOTE = """# Acme note

Intro line.

## Purpose

Why this area exists.

## Principles

A standing constraint.
"""


@pytest.fixture
def note(vault):
    rel = "Evidence/acme/2026-11-30.md"
    (vault / "Evidence" / "acme").mkdir(parents=True)
    (vault / rel).write_text(NOTE, encoding="utf-8")
    return rel


def _read_json(vault, *args, capsys) -> tuple[int, dict]:
    code = main(["--root", str(vault), "--json", "read", *args])
    return code, json.loads(capsys.readouterr().out)


def test_read_returns_content_tier_area_revision(vault, note, capsys):
    code, payload = _read_json(vault, note, capsys=capsys)

    assert code == 0
    assert payload["ok"] is True
    assert payload["path"] == note
    assert payload["tier"] == "evidence"
    assert payload["area"] == "acme"
    assert payload["heading"] is None
    assert payload["content"] == NOTE
    expected = "sha256:" + hashlib.sha256(NOTE.encode("utf-8")).hexdigest()
    assert payload["revision"] == expected


def test_read_tier_and_area_matrix(open_vault: Vault):
    assert open_vault.tier_of("Sources/Chats/codex/x.md") == "sources"
    assert open_vault.tier_of("Evidence/acme/x.md") == "evidence"
    assert open_vault.tier_of("Synthesis/acme.md") == "synthesis"
    assert open_vault.tier_of("Metadata/pending/1.json") == "metadata"
    assert open_vault.tier_of("Scratch/x.md") is None
    assert open_vault.area_of("Evidence/acme/x.md") == "acme"
    assert open_vault.area_of("Sources/Ideas/acme/x.md") == "acme"
    assert open_vault.area_of("Synthesis/acme.md") == "acme"
    assert open_vault.area_of("Synthesis/acme/extra.md") == "acme"
    assert open_vault.area_of("Synthesis/Direction/acme.md") == "acme"
    assert open_vault.area_of("Synthesis/Objectives.md") is None
    assert open_vault.area_of("Metadata/pending/1.json") is None


def test_scaffold_readmes_have_no_area(open_vault: Vault):
    assert open_vault.area_of("Evidence/README.md") is None
    assert open_vault.area_of("Synthesis/README.md") is None
    assert open_vault.area_of("Sources/README.md") is None
    assert open_vault.area_of("Metadata/README.md") is None
    assert open_vault.area_of("Sources/Chats/README.md") is None
    assert open_vault.area_of("Synthesis/Direction/README.md") is None


@pytest.mark.parametrize(
    ("rel", "tier"),
    [
        ("Evidence/README.md", "evidence"),
        ("Synthesis/README.md", "synthesis"),
        ("Sources/README.md", "sources"),
        ("Metadata/README.md", "metadata"),
    ],
)
def test_read_scaffold_readmes_return_no_area(vault, rel, tier, capsys):
    code, payload = _read_json(vault, rel, capsys=capsys)

    assert code == 0
    assert payload["ok"] is True
    assert payload["tier"] == tier
    assert payload["area"] is None


def test_read_missing_file_exits_2_with_not_found(vault, capsys):
    code, payload = _read_json(vault, "Evidence/acme/missing.md", capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] == "not_found"


@pytest.mark.parametrize("bad", ["../x.md", "Evidence/../../x.md", "/etc/hostname"])
def test_read_outside_paths_exit_2(vault, bad, capsys):
    code, payload = _read_json(vault, bad, capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] == "path_outside_vault"


def test_read_symlink_outside_vault_exits_2(vault, tmp_path, capsys):
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    (vault / "Evidence" / "link.md").symlink_to(outside)

    code, payload = _read_json(vault, "Evidence/link.md", capsys=capsys)

    assert code == 2
    assert payload["error"]["code"] == "path_outside_vault"


def test_read_symlink_inside_vault_is_allowed(vault, note, capsys):
    (vault / "Evidence" / "alias.md").symlink_to(vault / note)

    code, payload = _read_json(vault, "Evidence/alias.md", capsys=capsys)

    assert code == 0
    assert payload["content"] == NOTE


def test_read_heading_returns_only_that_section(vault, note, capsys):
    code, payload = _read_json(vault, note, "--heading", "Purpose", capsys=capsys)

    assert code == 0
    assert payload["heading"] == "Purpose"
    assert payload["content"] == "## Purpose\n\nWhy this area exists.\n\n"


def test_read_heading_stops_at_lower_level_child(vault, note, capsys):
    code, payload = _read_json(vault, note, "--heading", "Acme note", capsys=capsys)

    assert code == 0
    assert payload["content"] == NOTE


def test_read_missing_heading_exits_2_with_not_found(vault, note, capsys):
    code, payload = _read_json(vault, note, "--heading", "Nope", capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] == "not_found"


def test_read_without_json_prints_content(vault, note, capsys):
    code = main(["--root", str(vault), "read", note])
    assert code == 0
    assert capsys.readouterr().out == NOTE
