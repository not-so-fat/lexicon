"""``lexicon guide``: serve packaged workflow guides without a vault."""

from __future__ import annotations

import json
import tomllib
from importlib import resources
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.guides import NAMES

EXPECTED = {
    "process_meeting": "Turn Fireflies/HiDock/manual transcripts into meeting notes and evidence",
    "triage_area": "Recap one area, rewrite its synthesis, and clean the Ideas queue",
    "weekly_review": "Review objectives and Direction across all areas",
}

ROOT = Path(__file__).resolve().parent.parent


def _packaged_text(name: str) -> str:
    return (
        resources.files("lexicon") / "templates" / "guides" / f"{name}.md"
    ).read_text(encoding="utf-8")


def test_names_are_exactly_the_three():
    assert NAMES == tuple(sorted(EXPECTED))
    assert [name for name in NAMES] == [
        "process_meeting", "triage_area", "weekly_review"]


def test_list_prints_one_line_per_name_sorted(capsys):
    assert main(["guide", "--list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line.split("  ")[0] for line in lines] == sorted(EXPECTED)
    for line, name in zip(lines, sorted(EXPECTED)):
        assert line == f"{name}  {EXPECTED[name]}"


def test_list_json_returns_guides(capsys):
    assert main(["--json", "guide", "--list"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert [entry["name"] for entry in payload["guides"]] == sorted(EXPECTED)
    for entry in payload["guides"]:
        assert set(entry) == {"name", "description"}
        assert entry["description"] == EXPECTED[entry["name"]]
        assert entry["description"].strip()


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_get_prints_packaged_file_byte_for_byte(
    name, tmp_path, monkeypatch, capsys
):
    """Works outside any vault and ignores ``--root``/``LEXICON_ROOT``."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(tmp_path)  # not a vault
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    assert main(["guide", name]) == 0
    assert capsys.readouterr().out == _packaged_text(name)
    # An explicit root (even a bogus one) must not matter either.
    assert main(["--root", str(elsewhere), "guide", name]) == 0
    assert capsys.readouterr().out == _packaged_text(name)
    monkeypatch.setenv("LEXICON_ROOT", str(elsewhere))
    assert main(["guide", name]) == 0
    assert capsys.readouterr().out == _packaged_text(name)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_get_json_returns_name_and_text(name, capsys):
    assert main(["--json", "guide", name]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"ok": True, "name": name, "text": _packaged_text(name)}


def test_unknown_name_exits_2_and_names_valid_names(capsys):
    assert main(["guide", "nope"]) == 2
    err = capsys.readouterr().err
    assert "unknown_guide" in err
    for name in sorted(EXPECTED):
        assert name in err


def test_unknown_name_json_reports_error_code(capsys):
    assert main(["--json", "guide", "nope"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "unknown_guide"
    for name in sorted(EXPECTED):
        assert name in payload["error"]["message"]


def test_neither_name_nor_list_is_a_usage_error(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["guide"])
    assert excinfo.value.code == 2
    assert "expected a guide NAME or --list" in capsys.readouterr().err


# Content: each guide keeps its source paths and the engine contracts.


def test_process_meeting_keeps_ingestion_paths_and_engine_flow():
    text = _packaged_text("process_meeting")
    for needle in (
        "Sources/Transcripts/Fireflies/<account>/",
        "Sources/Transcripts/HiDock/",
        "Sources/Transcripts/Manual/",
        "Sources/Meetings/<area>/",
        "Evidence/<area>/",
        "lexicon fireflies fetch-date",
        "lexicon hidock run",
        "lexicon capture --kind meeting",
        "lexicon capture --kind transcript --origin manual",
        "lexicon triage queue",
        "lexicon triage submit",
        "lexicon triage pending",
        "new_evidence",
        "Synthesis/Direction/",
        "Synthesis/Objectives.md",
        "lexicon lint",
        "lexicon triage approve",
        "lexicon triage reject",
    ):
        assert needle in text, needle
    # Owner boundary: agents never approve.
    assert "never run `lexicon triage approve`" in text


def test_triage_area_keeps_submit_pending_and_review_boundary():
    text = _packaged_text("triage_area")
    for needle in (
        "Synthesis/<area>.md",
        "synthesized:",
        "lexicon triage queue",
        "lexicon triage submit",
        "lexicon triage pending",
        "synthesis_edit",
        "idea_create",
        "idea_status",
        "Direction candidates",
        "Synthesis/Direction/",
        "Synthesis/Objectives.md",
        "Metadata/recap/<area>/YYYY-MM.md",
        "lexicon lint",
        "lexicon triage approve",
        "lexicon triage reject",
    ):
        assert needle in text, needle
    assert "never run `lexicon triage approve`" in text


def test_weekly_review_keeps_review_schema_and_kind_review():
    text = _packaged_text("weekly_review")
    for needle in (
        "Synthesis/Objectives.md",
        "Synthesis/Objectives.evidence.md",
        "Synthesis/Direction/<area>.md",
        '"kind": "review"',
        "lexicon triage submit",
        "lexicon triage pending",
        "moving",
        "stalled",
        "drifting",
        "[WIG]",
        "Done when",
        "Obstacle",
        "direction_edit",
        "objectives_edit",
        "Metadata/review/YYYY-Www.md",
        "lexicon lint",
        "lexicon index",
        "lexicon triage approve",
        "lexicon triage reject",
    ):
        assert needle in text, needle
    assert "never run `lexicon triage approve`" in text
    assert "numeric score" in text


def test_guides_never_reference_legacy_top_level_paths():
    """Engine layout only: no bare ``Direction/`` or ``Objectives.md``."""
    import re

    for name in EXPECTED:
        text = _packaged_text(name)
        for match in re.finditer(r"`(Direction/[^`]*|Objectives\.md[^`]*)`", text):
            snippet = match.group(1)
            assert False, f"{name}: legacy path `{snippet}`"


def test_pyproject_packages_guides_in_the_wheel():
    """The ``templates/guides/*.md`` glob must cover all three guides."""
    import fnmatch

    with (ROOT / "pyproject.toml").open("rb") as fh:
        data = tomllib.load(fh)
    patterns = data["tool"]["setuptools"]["package-data"]["lexicon"]
    assert "templates/guides/*.md" in patterns
    base = ROOT / "src" / "lexicon"
    for name in EXPECTED:
        rel = f"templates/guides/{name}.md"
        assert (base / rel).is_file(), rel
        assert any(
            fnmatch.fnmatch(rel, pattern) for pattern in patterns
        ), rel


# Runnable examples: the packaged workflow must execute as written.


def test_process_meeting_manual_record_example_captures(open_vault, tmp_path):
    """The guide's JSON transcript record captures against a fixture vault."""
    from lexicon.vault import Vault

    text = _packaged_text("process_meeting")
    # The guide documents the record shape transcript capture requires.
    for needle in (
        '"kind": "transcript"',
        '"origin": "manual"',
        '"stable_id"',
        '"body"',
        "lexicon capture --kind transcript --origin manual",
        "--kind meeting",
    ):
        assert needle in text, needle

    vault = open_vault
    assert isinstance(vault, Vault)
    record = {
        "kind": "transcript",
        "origin": "manual",
        "stable_id": "2026-11-30-catch-up",
        "title": "Catch up",
        "area": "acme",
        "body": (
            "Speaker 1: agreed to pilot the widget.\n"
            "Speaker 2: will confirm scope by Friday.\n"
        ),
    }
    record_file = tmp_path / "manual-transcript.json"
    record_file.write_text(json.dumps(record), encoding="utf-8")
    from lexicon.cli import main as cli_main

    code = cli_main([
        "--root", str(vault.root), "--json", "capture",
        "--kind", "transcript", "--origin", "manual",
        "--input", str(record_file),
    ])
    assert code == 0
    stored = vault.root / "Sources" / "Transcripts" / "Manual"
    assert sorted(stored.glob("*.md")), "no transcript captured"


def test_process_meeting_triage_plan_example_submits(open_vault, tmp_path):
    """The guide's new_evidence plan shape submits against a fixture vault."""
    from lexicon.triage.submit import submit_plan
    from lexicon.vault import Vault

    text = _packaged_text("process_meeting")
    # The guide distinguishes the envelope from the operation and names
    # every required new_evidence field.
    for needle in (
        '"sources": [{"path"',
        '"sources": ["Sources/Meetings/',
        '"expected_revision"',
        '"summary"',
        '"append"',
        '"kind": "triage"',
        "lexicon triage submit plan.json",
    ):
        assert needle in text, needle

    vault = open_vault
    assert isinstance(vault, Vault)
    meeting_rel = "Sources/Meetings/acme/2026-11-30-q3-sync.md"
    evidence_rel = "Evidence/acme/log.md"
    meeting_path = vault.root / meeting_rel
    meeting_path.parent.mkdir(parents=True, exist_ok=True)
    meeting_path.write_text(
        "---\narea: acme\ndate: 2026-11-30\ntitle: Q3 sync\n---\n"
        "\n# Q3 sync\n\nDecided to pilot the widget.\n",
        encoding="utf-8",
    )
    evidence_path = vault.root / evidence_rel
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.write_text(
        "# Evidence (append-only)\n"
        "- 2026-11-10 — kickoff held — Source: [[chat1]]\n",
        encoding="utf-8",
    )
    plan = {
        "plan_id": "process-2026-11-30",
        "area": "acme",
        "kind": "triage",
        "sources": [
            {"path": meeting_rel, "revision": vault.revision(meeting_rel)}
        ],
        "operations": [
            {
                "id": "op-ev-1",
                "type": "new_evidence",
                "summary": "note the pilot decision",
                "sources": [meeting_rel],
                "target": evidence_rel,
                "expected_revision": vault.revision(evidence_rel),
                "append": [
                    "- 2026-11-30 — decided to pilot"
                    " — Source: [[2026-11-30-q3-sync]]"
                ],
            }
        ],
        "unresolved": [],
    }
    result, code = submit_plan(vault, plan)
    assert code == 0, result
    assert result["ok"] is True
    assert [op["id"] for op in result["applied"]] == ["op-ev-1"]
    assert "- 2026-11-30 — decided to pilot" in evidence_path.read_text(
        encoding="utf-8")
