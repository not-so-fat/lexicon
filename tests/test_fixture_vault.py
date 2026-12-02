"""The fresh-install fixture vault must stay lint-clean.

``tests/fixtures/fresh_vault/`` seeds the bare repo that
``.github/workflows/fresh-install.yml`` installs from. Fixture drift that
breaks ``lexicon lint`` (missing frontmatter, undated evidence, a WIG-less
objectives edit) must fail engine-check here, not on a CI runner.
"""

from __future__ import annotations

from pathlib import Path

from lexicon.cli import main
from lexicon.lint import lint_paths
from lexicon.vault import Vault

FIXTURE = Path(__file__).parent / "fixtures" / "fresh_vault"


def test_fixture_vault_layout():
    """The workflow copies exactly these files into the bare repo."""
    assert (FIXTURE / ".lexicon.toml").is_file()
    assert (FIXTURE / "Synthesis" / "Objectives.md").is_file()
    assert (FIXTURE / "Sources" / "Meetings" / "ci-fresh" / "Kickoff.md").is_file()
    assert (FIXTURE / "Evidence" / "ci-fresh" / "log.md").is_file()
    assert (
        FIXTURE / ".obsidian" / "plugins" / "obsidian-git" / "data.json"
    ).is_file()


def test_fixture_vault_lint_has_zero_errors():
    """``lint_paths`` on the fixture reports no errors."""
    report = lint_paths(Vault(FIXTURE))
    assert report["errors"] == []
    assert report["checked"] >= 3


def test_fixture_vault_lexicon_lint_exits_zero(capsys):
    """The ``lexicon lint`` command passes on the fixture vault."""
    code = main(["--root", str(FIXTURE), "lint"])
    assert code == 0
    assert "error(s)" in capsys.readouterr().out
