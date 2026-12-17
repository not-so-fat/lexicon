"""Area resolution: captured chats/transcripts use the capture hint (NOT-702).

``Sources/Chats/`` and ``Sources/Transcripts/`` are namespaced by origin
(``Sources/Chats/<origin>/…``), so the path yields no area. The area comes
from the frontmatter ``area:`` hint written by ``lexicon capture --area``.

Every test builds a temporary vault, never a real one. Vault content is
generic fixture data; no person is ever named.
"""

from __future__ import annotations

import json
from pathlib import Path

from lexicon.cli import main
from lexicon.commands.read import read_note
from lexicon.lint import lint_paths
from lexicon.triage.queue import build_queue
from lexicon.vault import Vault

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "capture"


def _capture(vault: Path, *args: str, capsys) -> dict:
    code = main(["--root", str(vault), "--json", "capture", *args])
    assert code == 0
    return json.loads(capsys.readouterr().out)


def test_area_of_ignores_chat_and_transcript_origins(open_vault: Vault):
    assert open_vault.area_of("Sources/Chats/claude-code/x.md") is None
    assert open_vault.area_of("Sources/Transcripts/Fireflies/kite/x.md") is None
    assert open_vault.area_of("Sources/Transcripts/Manual/y.md") is None


def test_area_of_keeps_other_source_kinds(open_vault: Vault):
    assert open_vault.area_of("Sources/Ideas/acme/i.md") == "acme"
    assert open_vault.area_of("Sources/Meetings/acme/m.md") == "acme"
    assert open_vault.area_of("Sources/Clippings/acme/c.md") == "acme"
    assert open_vault.area_of("Evidence/acme/log.md") == "acme"
    assert open_vault.area_of("Synthesis/acme.md") == "acme"


def test_source_area_returns_frontmatter_area_for_chat(vault: Path, open_vault: Vault):
    rel = "Sources/Chats/claude-code/chat1.md"
    path = vault / rel
    path.parent.mkdir(parents=True)
    path.write_text(
        '---\nkind: "chat"\narea: "acme"\ntitle: "Kickoff"\n---\n\n# Kickoff\n',
        encoding="utf-8",
    )
    assert open_vault.source_area(rel) == "acme"


def test_source_area_falls_back_to_path_area(vault: Path, open_vault: Vault):
    rel = "Sources/Ideas/acme/hunch.md"
    path = vault / rel
    path.parent.mkdir(parents=True)
    path.write_text("---\ntitle: Hunch\n---\n\n# Hunch\n", encoding="utf-8")
    assert open_vault.source_area(rel) == "acme"


def test_source_area_is_none_for_hintless_chat(vault: Path, open_vault: Vault):
    rel = "Sources/Chats/claude-code/chat1.md"
    path = vault / rel
    path.parent.mkdir(parents=True)
    path.write_text("---\ntitle: Untitled\n---\n\n# Untitled\n", encoding="utf-8")
    assert open_vault.source_area(rel) is None


def test_source_area_never_raises_on_unreadable(open_vault: Vault):
    assert open_vault.source_area("Sources/Chats/claude-code/missing.md") is None
    assert open_vault.source_area("Sources/Ideas/acme/missing.md") == "acme"


def test_triage_queue_uses_capture_hint(vault: Path, open_vault: Vault, capsys):
    result = _capture(
        vault, "--kind", "chat", "--origin", "claude-code", "--area", "acme",
        "--input", str(FIXTURES / "claude.jsonl"), capsys=capsys,
    )
    assert result["path"].startswith("Sources/Chats/claude-code/")

    queue = build_queue(Vault(vault), area="acme")
    chats = [item for item in queue["queue"] if item["path"] == result["path"]]
    assert len(chats) == 1
    assert chats[0]["area"] == "acme"

    origin_queue = build_queue(Vault(vault), area="claude-code")
    assert [item for item in origin_queue["queue"] if item["path"] == result["path"]] == []


def test_triage_queue_cli_lists_hinted_capture(vault: Path, capsys):
    result = _capture(
        vault, "--kind", "chat", "--origin", "claude-code", "--area", "acme",
        "--input", str(FIXTURES / "claude.jsonl"), capsys=capsys,
    )
    code = main(["--root", str(vault), "--json", "triage", "queue", "--area", "acme"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    chats = [item for item in payload["queue"] if item["path"] == result["path"]]
    assert len(chats) == 1
    assert chats[0]["area"] == "acme"


def test_hintless_capture_has_null_area_but_stays_queued(vault: Path, capsys):
    result = _capture(
        vault, "--kind", "chat", "--origin", "claude-code",
        "--input", str(FIXTURES / "claude.jsonl"), capsys=capsys,
    )
    queue = build_queue(Vault(vault))
    chats = [item for item in queue["queue"] if item["path"] == result["path"]]
    assert len(chats) == 1
    assert chats[0]["area"] is None

    scoped = build_queue(Vault(vault), area="acme")
    assert [item for item in scoped["queue"] if item["path"] == result["path"]] == []


def test_read_reports_capture_hint(vault: Path, capsys):
    result = _capture(
        vault, "--kind", "chat", "--origin", "claude-code", "--area", "acme",
        "--input", str(FIXTURES / "claude.jsonl"), capsys=capsys,
    )
    note = read_note(Vault(vault), result["path"])
    assert note["area"] == "acme"


def test_lint_area_filter_includes_hinted_chat(vault: Path, capsys):
    result = _capture(
        vault, "--kind", "chat", "--origin", "claude-code", "--area", "acme",
        "--input", str(FIXTURES / "claude.jsonl"), capsys=capsys,
    )
    # Unresolved links never warn under Sources/Chats/, so drop the chat's
    # date line instead: the missing_date error proves the area sweep
    # linted the hinted chat file.
    text = (vault / result["path"]).read_text(encoding="utf-8")
    text = "".join(
        line
        for line in text.splitlines(keepends=True)
        if not line.startswith(("created:", "date:", "published:"))
    )
    (vault / result["path"]).write_text(text, encoding="utf-8")
    report = lint_paths(Vault(vault), area="acme")
    assert result["path"] in {issue["path"] for issue in report["errors"]}

    other = lint_paths(Vault(vault), area="other")
    assert result["path"] not in {issue["path"] for issue in other["errors"]}
