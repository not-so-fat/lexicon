"""``lexicon template``: serve packaged note templates without a vault."""

from __future__ import annotations

import json
from importlib import resources

import pytest

from lexicon.cli import main
from lexicon.note_templates import KINDS

EXPECTED = {
    "clipping": "Sources/Clippings/",
    "decision": "Synthesis/<area>/decisions/<slug>.md",
    "idea": "Sources/Ideas/<area>/",
    "lens": "Synthesis/Direction/Lenses/<name>.md",
    "meeting": "Sources/Meetings/<area>/",
    "resources": "Synthesis/<area>/resources.md",
    "synthesis": "Synthesis/<area>.md",
}


def _packaged_text(kind: str) -> str:
    return (
        resources.files("lexicon") / "templates" / "notes" / f"{kind}.md"
    ).read_text(encoding="utf-8")


def test_kinds_are_exactly_the_seven():
    assert KINDS == tuple(sorted(EXPECTED))


def test_list_prints_one_line_per_kind_sorted(capsys):
    assert main(["template", "--list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split("  ")[0] for line in lines] == sorted(EXPECTED)
    for line, kind in zip(lines, sorted(EXPECTED)):
        assert line.startswith(f"{kind}  {EXPECTED[kind]}  ")
        assert len(line.split("  ")) == 3  # kind, path, one-line description


def test_list_json_returns_templates(capsys):
    assert main(["--json", "template", "--list"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert [entry["kind"] for entry in payload["templates"]] == sorted(EXPECTED)
    for entry in payload["templates"]:
        assert set(entry) == {"kind", "description", "suggested_path"}
        assert entry["suggested_path"] == EXPECTED[entry["kind"]]
        assert entry["description"].strip()


@pytest.mark.parametrize("kind", sorted(EXPECTED))
def test_get_prints_packaged_file_byte_for_byte(
    kind, tmp_path, monkeypatch, capsys
):
    """Works outside any vault and ignores ``--root``/``LEXICON_ROOT``."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(tmp_path)  # not a vault
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    assert main(["template", kind]) == 0
    assert capsys.readouterr().out == _packaged_text(kind)
    # An explicit root (even a bogus one) must not matter either.
    assert main(["--root", str(elsewhere), "template", kind]) == 0
    assert capsys.readouterr().out == _packaged_text(kind)
    monkeypatch.setenv("LEXICON_ROOT", str(elsewhere))
    assert main(["template", kind]) == 0
    assert capsys.readouterr().out == _packaged_text(kind)


@pytest.mark.parametrize("kind", sorted(EXPECTED))
def test_get_json_returns_kind_and_text(kind, capsys):
    assert main(["--json", "template", kind]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"ok": True, "kind": kind, "text": _packaged_text(kind)}


def test_unknown_kind_exits_2_and_names_valid_kinds(capsys):
    assert main(["template", "nope"]) == 2
    err = capsys.readouterr().err
    assert "unknown_template" in err
    for kind in sorted(EXPECTED):
        assert kind in err


def test_unknown_kind_json_reports_error_code(capsys):
    assert main(["--json", "template", "nope"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "unknown_template"
    for kind in sorted(EXPECTED):
        assert kind in payload["error"]["message"]


def test_neither_kind_nor_list_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["template"])
    assert excinfo.value.code == 2
    assert "expected a template KIND or --list" in capsys.readouterr().err
