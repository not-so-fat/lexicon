"""``lexicon meeting-notes pending|run``: VPS backfill of linked notes.

Every test builds a temporary vault and drives a stub summarizer
(``LEXICON_MEETING_SUMMARIZER_CMD``) offline; no network, no codex.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest

from lexicon.capture import meeting_archive
from lexicon.capture.store import quote
from lexicon.cli import main as cli_main


# ------------------------------------------------------------------ helpers ---


def _registry(root: Path, areas: list[str]) -> None:
    lines = "\n".join(f"- {area}" for area in areas)
    (root / "Metadata" / "area_registry.md").write_text(
        f"# Area registry\n\n{lines}\n", encoding="utf-8"
    )


def _transcript(
    root: Path,
    rel: str,
    *,
    origin: str,
    stable_id: str,
    title: str,
    created: str,
    area: str | None = None,
    captured: str | None = None,
    body: str | None = None,
) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "---",
        f"kind: {quote('transcript')}",
        f"origin: {quote(origin)}",
        f"stable_id: {quote(stable_id)}",
    ]
    if area is not None:
        lines.append(f"area: {quote(area)}")
    lines.append(f"title: {quote(title)}")
    lines.append(f"created: {quote(created)}")
    lines.append(f"captured: {quote(captured or created + 'T16:00:00Z')}")
    lines.append(f"content_sha256: {quote('hash-' + stable_id)}")
    lines.append("revision: 1")
    lines.append("---")
    lines.append("")
    text = "\n".join(lines) + "\n" + (body or f"SUMMARY: Discussed {title}.\nDECISION: Proceed with {title}.\nACTION: Alice owns the {title} follow-up.\n")
    path.write_text(text, encoding="utf-8")
    return path


def _fireflies(root, account, date_str, title, fid, area):
    rel = f"Sources/Transcripts/Fireflies/{account}/{date_str}_{title.replace(' ', '_')}_{fid}.md"
    return rel, _transcript(
        root, rel, origin="fireflies", stable_id=fid, title=title,
        created=date_str, area=area,
        body=f"SUMMARY: {title} discussed for {area} ({fid}).\nDECISION: Decided on {title}.\nACTION: Owner sends {title} notes.\n",
    )


STUB = r'''
import json, os, sys
prompt = sys.stdin.read()
log = os.environ.get("STUB_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(prompt[:200] + "\n---\n")
if "FAIL-SUMMARIZER" in prompt:
    print("stub refusal", file=sys.stderr)
    raise SystemExit(3)
summary = ""
decision = ""
action = ""
for line in prompt.splitlines():
    if line.startswith("SUMMARY:"):
        summary = line[len("SUMMARY:"):].strip()
    elif line.startswith("DECISION:"):
        decision = line[len("DECISION:"):].strip()
    elif line.startswith("ACTION:"):
        action = line[len("ACTION:"):].strip()
if "EMPTY-SUMMARY" in prompt:
    summary = ""
summary_md = f"- {summary}" if summary else "- (None)"
print("# Context")
print("Stub context from the transcript.")
print()
print("# Summary (factual)")
print(summary_md)
print()
print("# Decisions")
print(f"- {decision}" if decision else "- (None)")
print()
print("# Action Items")
print(f"- {action}" if action else "- (None)")
print()
print("# Transcript Link")
print("- [[Sources/Transcripts/Nowhere/wrong.md]]")
'''


def _stub(tmp_path: Path, monkeypatch, *, name: str = "stub.py") -> str:
    script = tmp_path / name
    script.write_text(STUB, encoding="utf-8")
    monkeypatch.setenv("LEXICON_MEETING_SUMMARIZER_CMD", f"{sys.executable} {script}")
    return str(script)


def _vps(monkeypatch, *, platform_name: str = "Linux") -> None:
    monkeypatch.setenv("LEXICON_MEETING_WRITER", "vps")
    monkeypatch.setattr(
        "lexicon.capture.meeting_links.current_platform",
        lambda: platform_name,
    )


def _cli(capsys, *args):
    code = cli_main(["--json", *args])
    out = capsys.readouterr().out.strip()
    return code, (json.loads(out) if out else {})


def _snapshot(root: Path) -> dict[str, bytes]:
    snap = {}
    for path in sorted(root.rglob("*")):
        if ".git" in path.relative_to(root).parts:
            continue
        if path.is_file():
            snap[path.relative_to(root).as_posix()] = path.read_bytes()
    return snap


def _listed_gaps(root: Path) -> list[str]:
    """The 12 kite gaps (2026-12-15..21) + 2 personal Sync Ups + extras."""
    rels = []
    kite_cases = [
        ("2026-12-15", "DecaCorn", "ff-kite-deca-1"),
        ("2026-12-16", "DecaCorn", "ff-kite-deca-2"),
        ("2026-12-17", "DecaCorn", "ff-kite-deca-3"),
        ("2026-12-18", "Zettablock", "ff-kite-zetta-1"),
        ("2026-12-19", "Lyon", "ff-kite-lyon-1"),
        ("2026-12-17", "Product sync", "ff-kite-psync-1"),
        ("2026-12-19", "Product sync", "ff-kite-psync-2"),
        ("2026-12-20", "Product sync", "ff-kite-psync-3"),
        ("2026-12-20", "OpenToken", "ff-kite-token-1"),
        ("2026-12-21", "Alex", "ff-kite-alex-1"),
        ("2026-12-21", "TiDB", "ff-kite-tidb-1"),
        ("2026-12-21", "Product Cycle", "ff-kite-cycle-1"),
    ]
    for date_str, title, fid in kite_cases:
        rel, _path = _fireflies(root, "kite", date_str, title, fid, "kite")
        rels.append(rel)
    for fid in ("ff-personal-sync-1", "ff-personal-sync-2"):
        rel, _path = _fireflies(root, "personal", "2026-12-27", "Sync Up", fid, "personal")
        rels.append(rel)
    # Older archived transcript (retention window) + HiDock + Manual.
    archived_rel = (
        "Sources/Transcripts/Fireflies/kite/archive/2026/"
        "2026-01-10_Old_review_ff-kite-old-1.md"
    )
    _transcript(
        root, archived_rel, origin="fireflies", stable_id="ff-kite-old-1",
        title="Old review", created="2026-01-10", area="kite",
        body="SUMMARY: Archived kite review.\nDECISION: Filed it.\nACTION: None further.\n",
    )
    rels.append(archived_rel)
    hidock_rel = "Sources/Transcripts/HiDock/hidock-sig-001.md"
    _transcript(
        root, hidock_rel, origin="hidock", stable_id="hidock-sig-001",
        title="Standup", created="2026-12-22",
        body="SUMMARY: The kite team shipped the pilot for kite.\nDECISION: Ship for kite.\nACTION: Bob reviews the kite pilot.\n",
        captured="2026-12-22T17:00:00Z",
    )
    rels.append(hidock_rel)
    manual_rel = "Sources/Transcripts/Manual/2026-12-23-manual-note.md"
    _transcript(
        root, manual_rel, origin="manual", stable_id="manual-2026-12-23",
        title="Manual sync", created="2026-12-23", area="personal",
        body="SUMMARY: Manual personal sync.\nDECISION: Book the follow-up.\nACTION: Carol books it.\n",
    )
    rels.append(manual_rel)
    return rels


# ------------------------------------------------------------- AC1: backfill ---


def test_pending_discovers_full_backlog_without_filter(vault, capsys):
    _registry(vault, ["kite", "personal"])
    rels = _listed_gaps(vault)
    code, payload = _cli(
        capsys, "--root", str(vault), "meeting-notes", "pending"
    )
    assert code == 0
    assert payload["created"] == []
    assert payload["errors"] == []
    pending = {entry["path"]: entry for entry in payload["pending"]}
    assert set(pending) == set(rels)
    for entry in payload["pending"]:
        assert set(entry) == {"path", "origin", "account", "area", "landed_at"}
    kite = pending[
        "Sources/Transcripts/Fireflies/kite/2026-12-15_DecaCorn_ff-kite-deca-1.md"
    ]
    assert kite == {
        "path": kite["path"],
        "origin": "fireflies",
        "account": "kite",
        "area": "kite",
        "landed_at": "2026-12-15T16:00:00Z",
    }
    sync_ids = [p for p in pending if "Sync_Up" in p]
    assert len(sync_ids) == 2
    assert all(pending[p]["account"] == "personal" for p in sync_ids)
    hidock = pending["Sources/Transcripts/HiDock/hidock-sig-001.md"]
    assert hidock["origin"] == "hidock"
    assert hidock["account"] is None
    assert hidock["area"] is None
    assert hidock["landed_at"] == "2026-12-22T17:00:00Z"
    manual = pending["Sources/Transcripts/Manual/2026-12-23-manual-note.md"]
    assert manual["origin"] == "manual"
    assert manual["account"] is None
    assert manual["area"] == "personal"
    archived = [
        p for p in pending
        if p.startswith("Sources/Transcripts/Fireflies/kite/archive/")
    ]
    assert len(archived) == 1


def test_pending_is_read_only(vault, capsys):
    _registry(vault, ["kite", "personal"])
    _listed_gaps(vault)
    before = _snapshot(vault)
    code, _payload = _cli(capsys, "--root", str(vault), "meeting-notes", "pending")
    assert code == 0
    assert _snapshot(vault) == before


def test_first_run_fills_all_gaps_second_creates_zero(vault, capsys, tmp_path, monkeypatch):
    _registry(vault, ["kite", "personal"])
    rels = _listed_gaps(vault)
    _stub(tmp_path, monkeypatch)
    _vps(monkeypatch)
    monkeypatch.setattr(
        meeting_archive, "retention_cutoff",
        lambda now=None: date(2026, 12, 1),
    )

    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "run")
    assert code == 0, payload
    assert payload["errors"] == []
    assert payload["pending"] == []
    assert len(payload["created"]) == len(rels) == 17

    by_link = {}
    for created_rel in payload["created"]:
        assert created_rel.startswith(("Sources/Meetings/kite/", "Sources/Meetings/personal/"))
        text = (vault / created_rel).read_text(encoding="utf-8")
        links = [r for r in rels if f"[[{r}]]" in text]
        assert len(links) == 1, (created_rel, links)
        by_link[links[0]] = created_rel
        assert text.count(f"[[{links[0]}]]") == 1
        assert "wrong.md" not in text
        assert "# Summary (factual)" in text
        assert "- (None)" not in text.split("# Summary (factual)")[1].split("#")[0]
    assert set(by_link) == set(rels)

    # Meeting dates and areas are preserved from the transcripts.
    deca = by_link["Sources/Transcripts/Fireflies/kite/2026-12-15_DecaCorn_ff-kite-deca-1.md"]
    assert deca == "Sources/Meetings/kite/2026-12-15-decacorn.md"
    text = (vault / deca).read_text(encoding="utf-8")
    assert 'date: "2026-12-15"' in text
    assert 'area: "kite"' in text
    assert "Decided on DecaCorn." in text
    assert "Owner sends DecaCorn notes." in text

    # Retention: the January note archives under its year.
    old = by_link[
        "Sources/Transcripts/Fireflies/kite/archive/2026/2026-01-10_Old_review_ff-kite-old-1.md"
    ]
    assert old == "Sources/Meetings/kite/archive/2026/2026-01-10-old-review.md"

    # HiDock area inferred from registry + content.
    hidock_note = by_link["Sources/Transcripts/HiDock/hidock-sig-001.md"]
    assert hidock_note.startswith("Sources/Meetings/kite/2026-12-22-standup")
    assert 'date: "2026-12-22"' in (vault / hidock_note).read_text(encoding="utf-8")

    # Equal titles on distinct Sync Up transcripts stay distinct.
    sync_paths = sorted(
        by_link[p] for p in rels if "Sync_Up" in p
    )
    assert len(set(sync_paths)) == 2
    assert set(sync_paths) == {
        "Sources/Meetings/personal/2026-12-27-sync-up.md",
        "Sources/Meetings/personal/2026-12-27-sync-up-2.md",
    }
    bodies = [
        (vault / by_link[p]).read_text(encoding="utf-8")
        for p in rels if "Sync_Up" in p
    ]
    assert "ff-personal-sync-1" in bodies[0] and "ff-personal-sync-2" in bodies[1]

    before = _snapshot(vault)
    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "run")
    assert code == 0
    assert payload == {"pending": [], "created": [], "errors": []}
    assert _snapshot(vault) == before

    # A later arrival gets its note on the next run.
    rel, _path = _fireflies(
        vault, "kite", "2026-12-28", "Late arrival", "ff-kite-late-1", "kite"
    )
    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "run")
    assert code == 0
    assert payload["pending"] == []
    assert payload["created"] == ["Sources/Meetings/kite/2026-12-28-late-arrival.md"]
    text = (vault / payload["created"][0]).read_text(encoding="utf-8")
    assert f"[[{rel}]]" in text


# ------------------------------------------------- AC2: matching / dedupe ----


def _seeded_note(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_existing_mac_notes_match_and_stay_byte_identical(vault, capsys, tmp_path, monkeypatch):
    _registry(vault, ["kite", "personal"])
    # (a) vault-relative wikilink without .md, filed under another area.
    rel_a, _ = _fireflies(vault, "kite", "2026-12-15", "Alpha", "ff-a-1", "kite")
    _seeded_note(vault, "Sources/Meetings/personal/2026-12-15-alpha.md",
                 f"# Alpha\n\n# Transcript Link\n- [[{rel_a}]]\n")
    # (b) unique legacy basename wikilink, note in an archive year folder.
    rel_b, _ = _fireflies(vault, "kite", "2026-01-05", "Beta", "ff-b-1", "kite")
    _seeded_note(vault, "Sources/Meetings/kite/archive/2026/2026-01-05-beta.md",
                 "# Beta\n\n# Transcript Link\n- [[2026-01-05_Beta_ff-b-1]]\n")
    # (c) HiDock legacy hidock_signature matching stable_id, no link.
    rel_c = "Sources/Transcripts/HiDock/hidock-sig-777.md"
    _transcript(vault, rel_c, origin="hidock", stable_id="hidock-sig-777",
                title="Gamma", created="2026-12-10", body="SUMMARY: Gamma.\n")
    _seeded_note(vault, "Sources/Meetings/personal/2026-12-10-gamma.md",
                 '---\nhidock_signature: "hidock-sig-777"\n---\n# Gamma\n')
    # (d) ambiguous basename: same stem in two trees, basename-only link.
    rel_d1 = "Sources/Transcripts/Fireflies/kite/dupstem.md"
    _transcript(vault, rel_d1, origin="fireflies", stable_id="ff-dup-1",
                title="Dup one", created="2026-12-16", area="kite",
                body="SUMMARY: Dup one kite.\n")
    rel_d2 = "Sources/Transcripts/Manual/dupstem.md"
    _transcript(vault, rel_d2, origin="manual", stable_id="manual-dup-2",
                title="Dup two", created="2026-12-16", area="personal",
                body="SUMMARY: Dup two personal.\n")
    _seeded_note(vault, "Sources/Meetings/kite/2026-12-16-dup-link.md",
                 "# Dup link\n\n- [[dupstem]]\n")
    # (e) a genuinely missing transcript.
    rel_e, _ = _fireflies(vault, "kite", "2026-12-17", "Delta", "ff-e-1", "kite")

    seeded = {
        rel: (vault / rel).read_bytes()
        for rel in (
            "Sources/Meetings/personal/2026-12-15-alpha.md",
            "Sources/Meetings/kite/archive/2026/2026-01-05-beta.md",
            "Sources/Meetings/personal/2026-12-10-gamma.md",
            "Sources/Meetings/kite/2026-12-16-dup-link.md",
        )
    }
    _stub(tmp_path, monkeypatch)
    _vps(monkeypatch)

    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "pending")
    assert code == 0
    pending_paths = {e["path"] for e in payload["pending"]}
    assert pending_paths == {rel_d1, rel_d2, rel_e}

    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "run")
    assert code == 0, payload
    assert payload["pending"] == []
    assert len(payload["created"]) == 3
    for rel, data in seeded.items():
        assert (vault / rel).read_bytes() == data
    for created_rel in payload["created"]:
        text = (vault / created_rel).read_text(encoding="utf-8")
        hits = [r for r in (rel_d1, rel_d2, rel_e) if f"[[{r}]]" in text]
        assert len(hits) == 1 and text.count(f"[[{hits[0]}]]") == 1

    # Retry: pending agrees and nothing is rewritten.
    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "run")
    assert code == 0
    assert payload["created"] == [] and payload["pending"] == []
    for rel, data in seeded.items():
        assert (vault / rel).read_bytes() == data


def test_recheck_under_lock_blocks_concurrent_duplicate(vault, capsys, tmp_path, monkeypatch):
    """A note landing mid-run (the overlapping run) wins byte-for-byte."""
    _registry(vault, ["kite", "personal"])
    rel, _ = _fireflies(vault, "kite", "2026-12-22", "Overlap", "ff-ov-1", "kite")
    seeded_rel = "Sources/Meetings/kite/2026-12-22-overlap.md"
    script = tmp_path / "overlap_stub.py"
    script.write_text(
        STUB.replace(
            "if \"FAIL-SUMMARIZER\" in prompt:",
            "import pathlib\n"
            f"_p = pathlib.Path({str(vault)!r}) / {seeded_rel!r}\n"
            "_p.parent.mkdir(parents=True, exist_ok=True)\n"
            f"_p.write_text('# Overlap\\n\\n# Transcript Link\\n- [[{rel}]]\\n', encoding='utf-8')\n"
            "if \"FAIL-SUMMARIZER\" in prompt:",
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("LEXICON_MEETING_SUMMARIZER_CMD", f"{sys.executable} {script}")
    _vps(monkeypatch)
    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "run")
    assert code == 0, payload
    assert payload["created"] == []
    assert payload["pending"] == []
    seeded = (vault / seeded_rel).read_text(encoding="utf-8")
    assert seeded == f"# Overlap\n\n# Transcript Link\n- [[{rel}]]\n"
    link_files = [
        p for p in (vault / "Sources/Meetings").rglob("*.md")
        if f"[[{rel}]]" in p.read_text(encoding="utf-8")
    ]
    assert link_files == [vault / seeded_rel]


# ------------------------------------------------------- AC3: writer guard ---

_GUARD_CASES = [
    pytest.param("Darwin", "vps", id="darwin-with-vps-setting"),
    pytest.param("Linux", None, id="linux-unset"),
    pytest.param("Linux", "worker", id="linux-worker"),
    pytest.param("Darwin", None, id="darwin-unset"),
]


@pytest.mark.parametrize("host,role", _GUARD_CASES)
def test_non_vps_hosts_cannot_generate_or_save(vault, capsys, tmp_path, monkeypatch, host, role):
    _registry(vault, ["kite", "personal"])
    rel, _ = _fireflies(vault, "kite", "2026-12-15", "Guarded", "ff-g-1", "kite")
    log = tmp_path / "stub.log"
    monkeypatch.setenv("STUB_LOG", str(log))
    _stub(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "lexicon.capture.meeting_links.current_platform", lambda: host
    )
    if role is None:
        monkeypatch.delenv("LEXICON_MEETING_WRITER", raising=False)
    else:
        monkeypatch.setenv("LEXICON_MEETING_WRITER", role)

    # Pending stays read-only and available everywhere.
    before = _snapshot(vault)
    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "pending")
    assert code == 0
    assert [e["path"] for e in payload["pending"]] == [rel]
    assert _snapshot(vault) == before

    # Run refuses before generation: the stub is never invoked.
    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "run")
    assert code == 1
    assert payload["created"] == []
    assert [e["path"] for e in payload["pending"]] == [rel]
    assert payload["errors"][0]["code"] == "meeting_writer_required"
    assert not log.exists()
    assert _snapshot(vault) == before

    # Legacy guided CLI capture of a transcript-derived note refuses.
    notes = tmp_path / "notes.md"
    notes.write_text(
        "# Summary (factual)\nGuarded summary.\n\n"
        f"# Transcript Link\n- [[{rel}]]\n",
        encoding="utf-8",
    )
    code, payload = _cli(
        capsys, "--root", str(vault), "capture", "--kind", "meeting",
        "--input", str(notes), "--title", "Guarded", "--area", "kite",
        "--date", "2026-12-15",
    )
    assert code == 2
    assert payload["ok"] is False
    assert payload["error"]["code"] == "meeting_writer_required"
    assert _snapshot(vault) == before

    # MCP capture refuses the same way (in-process, simulated host).
    from lexicon.mcp_server import handle_message
    from lexicon.vault import Vault

    response = handle_message(Vault(vault), {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "lexicon_capture", "arguments": {
            "kind": "meeting", "input": notes.read_text(encoding="utf-8"),
            "title": "Guarded", "area": "kite", "date": "2026-12-15",
        }},
    })
    structured = response["result"]["structuredContent"]
    assert structured["ok"] is False
    assert structured["error"]["code"] == "meeting_writer_required"
    assert _snapshot(vault) == before

    # Unrelated manual notes (no transcript link) stay usable here.
    manual_notes = tmp_path / "manual.md"
    manual_notes.write_text("Wrote my own notes by hand.\n", encoding="utf-8")
    code, payload = _cli(
        capsys, "--root", str(vault), "capture", "--kind", "meeting",
        "--input", str(manual_notes), "--title", "Handwritten",
        "--area", "kite", "--date", "2026-12-15",
    )
    assert code == 0, payload
    assert payload["created"] is True


def test_mcp_manual_meeting_capture_allowed_off_vps(vault, monkeypatch):
    _registry(vault, ["acme"])
    monkeypatch.delenv("LEXICON_MEETING_WRITER", raising=False)
    monkeypatch.setattr(
        "lexicon.capture.meeting_links.current_platform", lambda: "Darwin"
    )
    from lexicon.mcp_server import handle_message
    from lexicon.vault import Vault

    response = handle_message(Vault(vault), {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "lexicon_capture", "arguments": {
            "kind": "meeting", "input": "Handwritten MCP notes.\n",
            "title": "Handwritten", "area": "acme",
        }},
    })
    assert response["result"]["isError"] is False


def test_default_summarizer_is_read_only_codex():
    from lexicon.meeting_notes import DEFAULT_SUMMARIZER_CMD

    assert DEFAULT_SUMMARIZER_CMD.startswith("codex exec --sandbox read-only")


# ------------------------------------------------------ AC4: failure paths ---


def test_missing_vault_reports_errors_exit_1(capsys, tmp_path):
    missing = tmp_path / "no-such-vault"
    for sub in ("pending", "run"):
        code = cli_main([
            "--root", str(missing), "meeting-notes", sub, "--json",
        ])
        payload = json.loads(capsys.readouterr().out.strip())
        assert code == 1
        assert payload["pending"] == []
        assert payload["created"] == []
        assert payload["errors"][0]["code"] == "root_not_found"


def test_failures_keep_gaps_then_recover_on_retry(vault, capsys, tmp_path, monkeypatch):
    _registry(vault, ["kite", "personal"])
    _stub(tmp_path, monkeypatch)
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "stub.log"))
    _vps(monkeypatch)

    good1, _ = _fireflies(vault, "kite", "2026-12-15", "Agood", "ff-good-1", "kite")
    # Mid-batch summarizer failure (sorts between the good records).
    rel_fail, _ = _fireflies(vault, "kite", "2026-12-16", "Bfail", "ff-fail-1", "kite")
    (vault / rel_fail).write_text(
        (vault / rel_fail).read_text(encoding="utf-8").replace(
            "SUMMARY:", "FAIL-SUMMARIZER\nSUMMARY:"
        ),
        encoding="utf-8",
    )
    # Empty summary from the summarizer.
    rel_empty, _ = _fireflies(vault, "kite", "2026-12-17", "Cempty", "ff-empty-1", "kite")
    (vault / rel_empty).write_text(
        (vault / rel_empty).read_text(encoding="utf-8").replace(
            "SUMMARY:", "EMPTY-SUMMARY\nSUMMARY:"
        ),
        encoding="utf-8",
    )
    # Unresolved area: unregistered frontmatter, no registered slug in content.
    rel_ghost, _ = _fireflies(vault, "kite", "2026-12-18", "Dghost", "ff-ghost-1", "ghost")
    # Unreadable input (invalid UTF-8).
    rel_bad = "Sources/Transcripts/Fireflies/kite/2026-12-19_Ebad_ff-bad-1.md"
    bad_path = vault / rel_bad
    bad_path.parent.mkdir(parents=True, exist_ok=True)
    bad_path.write_bytes(b"\xff\xfe not utf-8")
    good2, _ = _fireflies(vault, "kite", "2026-12-20", "Fgood", "ff-good-2", "kite")

    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "pending")
    assert code == 1
    assert {e["path"] for e in payload["pending"]} == {
        good1, rel_fail, rel_empty, rel_ghost, rel_bad, good2,
    }
    assert any(e["code"] == "unreadable_transcript" for e in payload["errors"])

    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "run")
    assert code == 1
    assert len(payload["created"]) == 2
    codes = {(e["path"], e["code"]) for e in payload["errors"]}
    assert (rel_fail, "summarizer_failed") in codes
    assert (rel_empty, "empty_summary") in codes
    assert (rel_ghost, "unresolved_area") in codes
    assert (rel_bad, "unreadable_transcript") in codes
    assert {e["path"] for e in payload["pending"]} == {
        rel_fail, rel_empty, rel_ghost, rel_bad,
    }

    # Fix every gap the way an operator would, then retry.
    for rel in (rel_fail, rel_empty):
        path = vault / rel
        path.write_text(
            path.read_text(encoding="utf-8")
            .replace("FAIL-SUMMARIZER\n", "").replace("EMPTY-SUMMARY\n", ""),
            encoding="utf-8",
        )
    ghost = vault / rel_ghost
    ghost.write_text(
        ghost.read_text(encoding="utf-8").replace(
            'area: "ghost"', 'area: "kite"'
        ).replace("for ghost", "for kite"),
        encoding="utf-8",
    )
    _transcript(
        vault, rel_bad, origin="fireflies", stable_id="ff-bad-1",
        title="Ebad", created="2026-12-19", area="kite",
        body="SUMMARY: Ebad recovered for kite.\n",
    )
    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "run")
    assert code == 0, payload
    assert payload["errors"] == []
    assert payload["pending"] == []
    assert len(payload["created"]) == 4

    code, payload = _cli(capsys, "--root", str(vault), "meeting-notes", "pending")
    assert code == 0
    assert payload["pending"] == []
