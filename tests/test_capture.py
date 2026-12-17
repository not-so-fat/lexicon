"""``lexicon capture``: vendor chats, records, dedupe, revisions, redaction."""

from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.capture import capture as capture_api
from lexicon.capture.areas import load_registered_areas
from lexicon.capture.store import parse_frontmatter

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "capture"


def _capture(vault, *args, capsys) -> tuple[int, dict]:
    code = main(["--root", str(vault), "--json", "capture", *args])
    return code, json.loads(capsys.readouterr().out)


def _read(vault, rel, capsys) -> tuple[int, dict]:
    code = main(["--root", str(vault), "--json", "read", rel])
    return code, json.loads(capsys.readouterr().out)


def _lint(vault, rel, capsys) -> tuple[int, dict]:
    code = main(["--root", str(vault), "--json", "lint", rel])
    return code, json.loads(capsys.readouterr().out)


CASES = [
    {
        "id": "claude-jsonl",
        "kind": "chat",
        "origin": "claude-code",
        "fixture": "claude.jsonl",
        "changed": "claude_changed.jsonl",
        "stable_id": "11111111-2222-4333-8444-555555555555",
        "extra": [],
    },
    {
        "id": "codex-rollout",
        "kind": "chat",
        "origin": "codex",
        "fixture": "codex.jsonl",
        "changed": "codex_changed.jsonl",
        "stable_id": "thread_synthetic_codex_001",
        "extra": [],
    },
    {
        "id": "cursor-stream-json",
        "kind": "chat",
        "origin": "cursor-cli",
        "fixture": "cursor_stream.jsonl",
        "changed": "cursor_stream_changed.jsonl",
        "stable_id": "cursor-cli-synthetic-001",
        "extra": [],
    },
    {
        "id": "cursor-markdown",
        "kind": "chat",
        "origin": "cursor-ide",
        "fixture": "cursor_export.md",
        "changed": "cursor_export_changed.md",
        "stable_id": "cursor-ide-synthetic-001",
        "extra": ["--id", "cursor-ide-synthetic-001"],
    },
    {
        "id": "record-chat",
        "kind": "chat",
        "origin": "codex-run",
        "fixture": "record_chat.json",
        "changed": "record_chat_changed.json",
        "stable_id": "run-synthetic-001",
        "extra": [],
    },
    {
        "id": "record-transcript",
        "kind": "transcript",
        "origin": "manual",
        "fixture": "record_transcript.json",
        "changed": "record_transcript_changed.json",
        "stable_id": "transcript-synthetic-001",
        "extra": [],
    },
]


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_capture_lifecycle_creates_dedupes_revises(vault, capsys, case):
    if case["kind"] == "chat":
        expected = f"Sources/Chats/{case['origin']}/{case['stable_id']}.md"
    else:
        folder = {"fireflies": "Fireflies", "hidock": "HiDock",
                  "manual": "Manual"}.get(case["origin"], case["origin"])
        expected = f"Sources/Transcripts/{folder}/{case['stable_id']}.md"
    base_args = [
        "--kind", case["kind"],
        "--origin", case["origin"],
        "--input", str(FIXTURES / case["fixture"]),
        *case["extra"],
    ]

    # First capture creates the note.
    code, first = _capture(vault, *base_args, capsys=capsys)
    assert code == 0
    assert first["ok"] is True
    assert first["path"] == expected
    assert first["created"] is True
    assert first["revision"] == 1
    assert first["revision_of"] is None
    assert first["origin"] == case["origin"]
    assert first["stable_id"] == case["stable_id"]
    assert first["sync"]["status"] == "not_a_repo"
    assert first["sync"]["ok"] is True
    assert first["index"] == {"status": "skipped", "reason": "no_index"}
    before = (vault / expected).read_bytes()

    # Second identical capture dedupes without touching the file.
    code, second = _capture(vault, *base_args, capsys=capsys)
    assert code == 0
    assert second["path"] == expected
    assert second["created"] is False
    assert second["revision"] == 1
    assert second["content_sha256"] == first["content_sha256"]
    assert (vault / expected).read_bytes() == before

    # A changed turn creates a linked .r2 revision.
    changed_args = [
        "--kind", case["kind"],
        "--origin", case["origin"],
        "--input", str(FIXTURES / case["changed"]),
        *case["extra"],
    ]
    code, rev2 = _capture(vault, *changed_args, capsys=capsys)
    assert code == 0
    expected_r2 = expected[:-3] + ".r2.md"
    assert rev2["path"] == expected_r2
    assert rev2["created"] is True
    assert rev2["revision"] == 2
    assert rev2["revision_of"] == expected
    assert rev2["content_sha256"] != first["content_sha256"]
    r2_text = (vault / expected_r2).read_text(encoding="utf-8")
    r2_front = parse_frontmatter(r2_text)
    assert r2_front["revision"] == 2
    assert r2_front["previous"] == f"[[{case['stable_id']}]]"

    # Changing only --title does not create a revision.
    code, retitled = _capture(
        vault, *base_args, "--title", "A brand new title", capsys=capsys
    )
    assert code == 0
    assert retitled["path"] == expected
    assert retitled["created"] is False
    assert (vault / expected).read_bytes() == before


def test_claude_skips_tools_results_thinking_and_meta(vault, capsys):
    code, result = _capture(
        vault,
        "--kind", "chat",
        "--origin", "claude-code",
        "--input", str(FIXTURES / "claude.jsonl"),
        capsys=capsys,
    )
    assert code == 0
    text = (vault / result["path"]).read_text(encoding="utf-8")
    for marker in (
        "toolu_1",
        "du -sh *",
        "TOOL_RESULT_MARKER",
        "THINKING_MARKER",
        "IS_META_MARKER",
        "session summary that must be skipped",
    ):
        assert marker not in text
    for kept in (
        "How do I list files by size",
        "Use du with sort like this",
        "skip hidden ones",
        "Filter dotfiles out",
    ):
        assert kept in text


def test_codex_skips_developer_and_system(vault, capsys):
    code, result = _capture(
        vault,
        "--kind", "chat",
        "--origin", "codex",
        "--input", str(FIXTURES / "codex.jsonl"),
        capsys=capsys,
    )
    assert code == 0
    text = (vault / result["path"]).read_text(encoding="utf-8")
    assert "DEVELOPER_MARKER" not in text
    assert "SYSTEM_MARKER" not in text
    assert "Explain event loops" in text
    assert "An event loop picks ready tasks" in text


def test_secrets_redacted_and_hash_matches_preredacted(vault, capsys, tmp_path):
    code, first = _capture(
        vault,
        "--kind", "chat",
        "--origin", "manual",
        "--input", str(FIXTURES / "record_secrets.json"),
        capsys=capsys,
    )
    assert code == 0
    text = (vault / first["path"]).read_text(encoding="utf-8")
    assert "[REDACTED]" in text
    assert "ghp_ABCDEFGHIJKLMNOP" not in text
    assert "sk-ABCDEFGHIJKLMNOP" not in text

    data = json.loads((FIXTURES / "record_secrets.json").read_text(encoding="utf-8"))
    data["stable_id"] = "secrets-synthetic-002"
    for turn in data["turns"]:
        turn["text"] = (
            turn["text"]
            .replace(
                "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", "[REDACTED]"
            )
            .replace(
                "sk-ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij0123456789",
                "[REDACTED]",
            )
        )
    equiv = tmp_path / "preredacted.json"
    equiv.write_text(json.dumps(data), encoding="utf-8")
    code, second = _capture(
        vault,
        "--kind", "chat",
        "--origin", "manual",
        "--input", str(equiv),
        capsys=capsys,
    )
    assert code == 0
    assert second["content_sha256"] == first["content_sha256"]


def test_slash_stable_id_maps_to_hashed_filename(vault, capsys):
    raw_id = "team/project/chat"
    expected_hex = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()[:16]
    code, result = _capture(
        vault,
        "--kind", "chat",
        "--origin", "codex-run",
        "--input", str(FIXTURES / "record_chat.json"),
        "--id", raw_id,
        capsys=capsys,
    )
    assert code == 0
    assert result["path"] == f"Sources/Chats/codex-run/id-{expected_hex}.md"
    front = parse_frontmatter(
        (vault / result["path"]).read_text(encoding="utf-8")
    )
    assert front["stable_id"] == raw_id


def test_evil_turn_does_not_alter_frontmatter(vault, capsys):
    code, result = _capture(
        vault,
        "--kind", "chat",
        "--origin", "manual",
        "--input", str(FIXTURES / "record_evil.json"),
        capsys=capsys,
    )
    assert code == 0
    text = (vault / result["path"]).read_text(encoding="utf-8")
    front = parse_frontmatter(text)
    assert front["kind"] == "chat"
    assert front["origin"] == "manual"
    assert front["stable_id"] == "evil-frontmatter-001"
    assert "kind: evil" in text.split("---", 2)[2]


def test_cursor_markdown_assigns_cap_id_and_rededupes(vault, capsys):
    code, first = _capture(
        vault,
        "--kind", "chat",
        "--origin", "cursor-ide",
        "--input", str(FIXTURES / "cursor_export.md"),
        capsys=capsys,
    )
    assert code == 0
    assert first["created"] is True
    assert first["stable_id"].startswith("cap-")
    assert first["path"] == f"Sources/Chats/cursor-ide/{first['stable_id']}.md"

    code, second = _capture(
        vault,
        "--kind", "chat",
        "--origin", "cursor-ide",
        "--input", str(FIXTURES / "cursor_export.md"),
        "--id", first["stable_id"],
        capsys=capsys,
    )
    assert code == 0
    assert second["path"] == first["path"]
    assert second["created"] is False


def test_fixtures_readme_states_synthetic():
    readme = (FIXTURES / "README.md").read_text(encoding="utf-8")
    assert "synthetic" in readme.lower()


def test_read_back_shows_origin_stable_id_and_ordered_turns(vault, capsys):
    code, result = _capture(
        vault,
        "--kind", "chat",
        "--origin", "claude-code",
        "--input", str(FIXTURES / "claude.jsonl"),
        capsys=capsys,
    )
    assert code == 0
    code, payload = _read(vault, result["path"], capsys=capsys)
    assert code == 0
    content = payload["content"]
    front = parse_frontmatter(content)
    assert front["origin"] == "claude-code"
    assert front["stable_id"] == "11111111-2222-4333-8444-555555555555"
    positions = [
        content.index("How do I list files by size"),
        content.index("Use du with sort like this"),
        content.index("skip hidden ones"),
        content.index("Filter dotfiles out"),
    ]
    assert positions == sorted(positions)
    assert content.index("## user") < content.index("## assistant")


def test_missing_field_and_empty_turns_raise_invalid_record(vault, capsys, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"kind": "chat", "origin": "manual"}', encoding="utf-8")
    code, payload = _capture(
        vault, "--kind", "chat", "--origin", "manual",
        "--input", str(bad), capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_record"

    empty = tmp_path / "empty.json"
    empty.write_text(
        '{"kind": "chat", "origin": "manual", "stable_id": "x", "turns": []}',
        encoding="utf-8",
    )
    code, payload = _capture(
        vault, "--kind", "chat", "--origin", "manual",
        "--input", str(empty), capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_record"


def test_record_kind_mismatch_raises_invalid_record(vault, capsys):
    code, payload = _capture(
        vault,
        "--kind", "transcript",
        "--origin", "codex-run",
        "--input", str(FIXTURES / "record_chat.json"),
        capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_record"


def test_custom_redact_regex(vault, capsys):
    code, result = _capture(
        vault,
        "--kind", "chat",
        "--origin", "cursor-ide",
        "--input", str(FIXTURES / "cursor_export.md"),
        "--id", "redact-demo-001",
        "--redact", "rename",
        capsys=capsys,
    )
    assert code == 0
    text = (vault / result["path"]).read_text(encoding="utf-8")
    assert "rename" not in text.split("---", 2)[2]
    assert "[REDACTED]" in text


def test_title_with_quotes_stays_escaped(vault, capsys):
    code, result = _capture(
        vault,
        "--kind", "chat",
        "--origin", "manual",
        "--input", str(FIXTURES / "record_evil.json"),
        "--title", 'Say "hi" \\ bye',
        capsys=capsys,
    )
    assert code == 0
    text = (vault / result["path"]).read_text(encoding="utf-8")
    assert parse_frontmatter(text)["title"] == 'Say "hi" \\ bye'


def test_capture_reads_stdin(vault, capsys, monkeypatch):
    raw = (FIXTURES / "record_transcript.json").read_text(encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", io.StringIO(raw))
    code, result = _capture(
        vault, "--kind", "transcript", "--origin", "manual",
        "--input", "-", capsys=capsys,
    )
    assert code == 0
    assert result["path"] == (
        "Sources/Transcripts/Manual/transcript-synthetic-001.md"
    )


def test_explicit_format_overrides_auto(vault, capsys):
    code, result = _capture(
        vault,
        "--kind", "chat",
        "--origin", "claude-code",
        "--input", str(FIXTURES / "claude.jsonl"),
        "--format", "claude-jsonl",
        capsys=capsys,
    )
    assert code == 0
    assert result["stable_id"] == "11111111-2222-4333-8444-555555555555"


def test_capture_time_change_does_not_create_revision(vault, open_vault):
    raw = (FIXTURES / "claude.jsonl").read_text(encoding="utf-8")
    first = capture_api(
        open_vault,
        kind="chat",
        origin="claude-code",
        raw=raw,
        now="2026-11-22T08:00:00Z",
    )
    assert first["created"] is True
    before = (vault / first["path"]).read_bytes()

    second = capture_api(
        open_vault,
        kind="chat",
        origin="claude-code",
        raw=raw,
        now="2026-11-23T09:30:00Z",
    )
    assert second["created"] is False
    assert second["path"] == first["path"]
    assert second["revision"] == 1
    assert second["content_sha256"] == first["content_sha256"]
    assert (vault / first["path"]).read_bytes() == before


def test_ordinary_hyphenated_words_not_redacted(vault, capsys, tmp_path):
    record = {
        "kind": "chat",
        "origin": "manual",
        "stable_id": "hyphen-words-001",
        "turns": [
            {
                "speaker": "user",
                "text": "We need task-management, risk-assessment"
                " and disk-encryption docs.",
            },
            {"speaker": "assistant", "text": "On it: task-management first."},
        ],
    }
    path = tmp_path / "hyphen.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    code, result = _capture(
        vault,
        "--kind", "chat",
        "--origin", "manual",
        "--input", str(path),
        capsys=capsys,
    )
    assert code == 0
    body = (vault / result["path"]).read_text(encoding="utf-8").split("---", 2)[2]
    for word in ("task-management", "risk-assessment", "disk-encryption"):
        assert word in body
    assert "[REDACTED]" not in body


def test_cursor_markdown_ignores_inner_headings(vault, capsys, tmp_path):
    export = tmp_path / "inner.md"
    export.write_text(
        "# Synthetic export\n"
        "\n"
        "## User\n"
        "\n"
        "Draft the runbook.\n"
        "\n"
        "## Assistant\n"
        "\n"
        "Here is a draft:\n"
        "\n"
        "## Agent notes\n"
        "\n"
        "Keep this section with the reply.\n"
        "\n"
        "# You should never split here\n"
        "\n"
        "## User\n"
        "\n"
        "Thanks.\n",
        encoding="utf-8",
    )
    code, result = _capture(
        vault,
        "--kind", "chat",
        "--origin", "cursor-ide",
        "--input", str(export),
        "--id", "cursor-ide-inner-001",
        capsys=capsys,
    )
    assert code == 0
    body = (vault / result["path"]).read_text(encoding="utf-8").split("---", 2)[2]
    # Inner headings stay inside the assistant turn instead of splitting it.
    assert "## Agent notes" in body
    assert "# You should never split here" in body
    assert body.count("## user") == 2
    assert body.count("## assistant") == 1
    assert (
        body.index("Draft the runbook.")
        < body.index("## Agent notes")
        < body.index("Thanks.")
    )


def test_record_origin_mismatch_rejected(vault, capsys):
    code, payload = _capture(
        vault,
        "--kind", "chat",
        "--origin", "other-origin",
        "--input", str(FIXTURES / "record_chat.json"),
        capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_record"


def test_cursor_stream_requires_init_session_id(vault, capsys, tmp_path):
    stream = tmp_path / "no_init.jsonl"
    stream.write_text(
        '{"type": "system", "subtype": "status", "session_id": "status-event-id",'
        ' "timestamp": "2026-11-22T07:59:59Z"}\n'
        '{"type": "user", "session_id": "user-event-id",'
        ' "timestamp": "2026-11-22T08:00:01Z",'
        ' "message": {"content": [{"text": "Hi", "type": "text"}]}}\n'
        '{"type": "assistant", "session_id": "user-event-id",'
        ' "timestamp": "2026-11-22T08:00:05Z",'
        ' "message": {"content": [{"text": "Hello", "type": "text"}]}}\n',
        encoding="utf-8",
    )
    code, payload = _capture(
        vault,
        "--kind", "chat",
        "--origin", "cursor-cli",
        "--input", str(stream),
        capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_record"

    # --id supplies the identity when the stream has no init event.
    code, result = _capture(
        vault,
        "--kind", "chat",
        "--origin", "cursor-cli",
        "--input", str(stream),
        "--id", "cursor-cli-explicit-001",
        capsys=capsys,
    )
    assert code == 0
    assert result["stable_id"] == "cursor-cli-explicit-001"
    assert result["path"] == (
        "Sources/Chats/cursor-cli/cursor-cli-explicit-001.md"
    )


@pytest.mark.parametrize(
    "origin,folder",
    [
        ("fireflies", "Fireflies"),
        ("hidock", "HiDock"),
        ("manual", "Manual"),
        ("otter", "otter"),
    ],
)
def test_transcript_origin_folder_mapping(vault, capsys, tmp_path, origin, folder):
    record = {
        "kind": "transcript",
        "origin": origin,
        "stable_id": f"map-{origin}-001",
        "timestamp": "2026-03-10",
        "title": f"Mapping {origin}",
        "body": f"# Mapping {origin}\n\nSynthetic body.\n",
    }
    path = tmp_path / f"{origin}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    code, result = _capture(
        vault,
        "--kind", "transcript",
        "--origin", origin,
        "--input", str(path),
        capsys=capsys,
    )
    assert code == 0
    if origin == "fireflies":
        # Account-less Fireflies records use the personal account.
        head, name = result["path"].rsplit("/", 1)
        assert head == f"Sources/Transcripts/{folder}/personal"
        assert name == "2026-03-10_Mapping fireflies_map-fireflies-001.md"
    else:
        assert result["path"] == (
            f"Sources/Transcripts/{folder}/map-{origin}-001.md"
        )
    assert (vault / result["path"]).is_file()
    for lower in ("fireflies", "hidock", "manual"):
        assert not (vault / "Sources/Transcripts" / lower).exists()


def test_transcript_account_from_record_cli_and_precedence(
    vault, capsys, tmp_path
):
    def _write(name, origin, stable_id, account=None):
        record = {
            "kind": "transcript",
            "origin": origin,
            "stable_id": stable_id,
            "timestamp": "2026-03-10",
            "title": stable_id,
            "body": f"# {stable_id}\n\nSynthetic.\n",
        }
        if account is not None:
            record["account"] = account
        path = tmp_path / name
        path.write_text(json.dumps(record), encoding="utf-8")
        return path

    # Record account alone.
    rec = _write("rec.json", "fireflies", "acct-rec-001", account="recacct")
    code, result = _capture(
        vault, "--kind", "transcript", "--origin", "fireflies",
        "--input", str(rec), capsys=capsys,
    )
    assert code == 0
    assert result["path"].startswith("Sources/Transcripts/Fireflies/recacct/")
    assert result["path"].endswith("_acct-rec-001_acct-rec-001.md")

    # CLI --account alone.
    cli = _write("cli.json", "fireflies", "acct-cli-001")
    code, result = _capture(
        vault, "--kind", "transcript", "--origin", "fireflies",
        "--account", "kite", "--input", str(cli), capsys=capsys,
    )
    assert code == 0
    assert result["path"].startswith("Sources/Transcripts/Fireflies/kite/")
    assert result["path"].endswith("_acct-cli-001_acct-cli-001.md")

    # CLI wins over the record field.
    both = _write("both.json", "fireflies", "acct-both-001", account="recacct")
    code, result = _capture(
        vault, "--kind", "transcript", "--origin", "fireflies",
        "--account", "cliacct", "--input", str(both), capsys=capsys,
    )
    assert code == 0
    assert result["path"].startswith("Sources/Transcripts/Fireflies/cliacct/")
    assert result["path"].endswith("_acct-both-001_acct-both-001.md")


def test_fireflies_requires_meeting_date(vault, capsys, tmp_path):
    record = {
        "kind": "transcript",
        "origin": "fireflies",
        "stable_id": "ff-no-date",
        "title": "Unknown date",
        "body": "Transcript.",
    }
    path = tmp_path / "undated.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    code, result = _capture(
        vault, "--kind", "transcript", "--origin", "fireflies",
        "--input", str(path), capsys=capsys,
    )
    assert code == 2
    assert result["error"]["code"] == "invalid_record"
    assert not (vault / "Sources/Transcripts/Fireflies").exists()


def test_fireflies_rejects_redirected_account(vault, capsys, tmp_path):
    transcripts = vault / "Sources/Transcripts"
    manual = transcripts / "Manual"
    manual.mkdir(parents=True)
    fireflies = transcripts / "Fireflies"
    fireflies.mkdir()
    (fireflies / "personal").symlink_to(manual, target_is_directory=True)
    record = {
        "kind": "transcript",
        "origin": "fireflies",
        "stable_id": "ff-redirect",
        "timestamp": "2026-03-10",
        "title": "Redirected",
        "body": "Transcript.",
    }
    path = tmp_path / "redirect.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    code, result = _capture(
        vault, "--kind", "transcript", "--origin", "fireflies",
        "--input", str(path), capsys=capsys,
    )
    assert code == 2
    assert result["error"]["code"] == "invalid_account"
    assert not list(manual.iterdir())


def test_fireflies_without_account_defaults_to_personal(vault, capsys, tmp_path):
    record = {
        "kind": "transcript",
        "origin": "fireflies",
        "stable_id": "ff-noacct-001",
        "timestamp": "2026-03-10T09:00:00Z",
        "title": "No account",
        "body": "# No account\n\nSynthetic.\n",
    }
    path = tmp_path / "noacct.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    args = ["--kind", "transcript", "--origin", "fireflies", "--input", str(path)]
    code, first = _capture(vault, *args, capsys=capsys)
    assert code == 0
    expected = "Sources/Transcripts/Fireflies/personal/2026-03-10_No account_ff-noacct-001.md"
    assert first["path"] == expected
    assert first["created"] is True
    # Nothing written directly under the Fireflies root.
    assert not list((vault / "Sources/Transcripts/Fireflies").glob("*.md"))

    # Account-less recapture and explicit --account personal dedupe to it.
    code, again = _capture(vault, *args, capsys=capsys)
    assert (code, again["path"], again["created"]) == (0, expected, False)
    code, explicit = _capture(
        vault, *args, "--account", "personal", capsys=capsys
    )
    assert (code, explicit["path"], explicit["created"]) == (0, expected, False)


def test_transcript_account_invalid_slug_rejected(vault, capsys, tmp_path):
    record = {
        "kind": "transcript",
        "origin": "fireflies",
        "stable_id": "acct-bad-001",
        "title": "Bad account",
        "body": "# Bad\n\nSynthetic.\n",
    }
    path = tmp_path / "ok.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    code, payload = _capture(
        vault, "--kind", "transcript", "--origin", "fireflies",
        "--account", "../x", "--input", str(path), capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"

    bad_rec = dict(record, stable_id="acct-bad-002", account="../x")
    bad_path = tmp_path / "bad.json"
    bad_path.write_text(json.dumps(bad_rec), encoding="utf-8")
    code, payload = _capture(
        vault, "--kind", "transcript", "--origin", "fireflies",
        "--input", str(bad_path), capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_record"


def test_account_with_chat_rejected(vault, capsys):
    code, payload = _capture(
        vault, "--kind", "chat", "--origin", "manual",
        "--account", "kite",
        "--input", str(FIXTURES / "record_chat.json"),
        capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"


def test_fireflies_account_dedupe_by_id(vault, capsys, tmp_path):
    record = {
        "kind": "transcript",
        "origin": "fireflies",
        "stable_id": "ff-acct-001",
        "timestamp": "2026-03-10T09:00:00Z",
        "title": "Accounted meeting",
        "body": "# Accounted meeting\n\nFirst version.\n",
    }
    path = tmp_path / "ff.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    args = [
        "--kind", "transcript", "--origin", "fireflies",
        "--account", "kite", "--input", str(path),
    ]
    code, first = _capture(vault, *args, capsys=capsys)
    assert code == 0
    expected = (
        "Sources/Transcripts/Fireflies/kite/"
        "2026-03-10_Accounted meeting_ff-acct-001.md"
    )
    assert first["path"] == expected
    assert first["created"] is True
    before = (vault / expected).read_bytes()

    code, second = _capture(vault, *args, capsys=capsys)
    assert code == 0
    assert second["path"] == expected
    assert second["created"] is False
    assert (vault / expected).read_bytes() == before

    # Changed bytes for the same Fireflies ID never add a second file.
    changed = dict(record, body="# Accounted meeting\n\nSecond version.\n")
    changed_path = tmp_path / "ff_changed.json"
    changed_path.write_text(json.dumps(changed), encoding="utf-8")
    code, again = _capture(
        vault, "--kind", "transcript", "--origin", "fireflies",
        "--account", "kite", "--input", str(changed_path), capsys=capsys,
    )
    assert code == 0
    assert again["path"] == expected
    assert again["created"] is False
    files = sorted(
        p.name for p in (vault / "Sources/Transcripts/Fireflies/kite").glob("*.md")
    )
    assert files == ["2026-03-10_Accounted meeting_ff-acct-001.md"]


# ---------------------------------------------------------------------------
# meeting / idea / clipping capture (NOT-730)
# ---------------------------------------------------------------------------


def _write_registry(vault: Path, areas: list[str]) -> Path:
    reg = vault / "Metadata" / "area_registry.md"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text(
        "# Area registry\n\n" + "".join(f"- {area}\n" for area in areas),
        encoding="utf-8",
    )
    return reg


def _write_text_input(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _vault_files(vault: Path) -> set[str]:
    return {
        path.relative_to(vault).as_posix()
        for path in vault.rglob("*")
        if path.is_file()
    }


SIMPLE_CASES = [
    {"kind": "meeting", "area_dir": "Sources/Meetings/acme", "extra": []},
    {"kind": "idea", "area_dir": "Sources/Ideas/acme", "extra": []},
    {
        "kind": "clipping",
        "area_dir": "Sources/Clippings",
        "extra": ["--source", "Example", "--url", "https://example.com/x"],
    },
]


def _simple_args(
    tmp_path: Path, case: dict, title: str, body: str, name: str = "note.md"
) -> list[str]:
    input_path = _write_text_input(tmp_path, name, body)
    return [
        "--kind", case["kind"],
        "--input", str(input_path),
        "--title", title,
        "--area", "acme",
        *case["extra"],
    ]


@pytest.mark.parametrize("case", SIMPLE_CASES, ids=[c["kind"] for c in SIMPLE_CASES])
def test_simple_capture_fills_template_and_places_note(
    vault, capsys, tmp_path, case
):
    _write_registry(vault, ["acme"])
    args = _simple_args(
        tmp_path, case, "Quarterly Review", "Discussed the pilot rollout.\n"
    )
    code, result = _capture(vault, *args, capsys=capsys)
    assert code == 0
    assert result["ok"] is True
    assert result["created"] is True
    assert result["revision"] == 1
    assert result["revision_of"] is None
    assert result["origin"] is None  # origin is optional for the new kinds
    assert result["stable_id"]
    assert result["path"].startswith(case["area_dir"] + "/")
    assert result["path"].endswith(".md")
    assert result["sync"]["status"] == "not_a_repo"
    assert result["index"] == {"status": "skipped", "reason": "no_index"}

    text = (vault / result["path"]).read_text(encoding="utf-8")
    front = parse_frontmatter(text)
    assert front["kind"] == case["kind"]
    assert front["title"] == "Quarterly Review"
    assert front["area"] == "acme"
    assert front["content_sha256"] == result["content_sha256"]
    assert front["captured"]
    body = text.split("---", 2)[2]
    assert "Discussed the pilot rollout." in body
    assert "# Quarterly Review" in body
    if case["kind"] == "meeting":
        assert front["date"]
        for section in (
            "# Context",
            "# Summary (factual)",
            "# Decisions",
            "# Action Items",
            "# Unresolved Points",
            "# Distilled",
        ):
            assert section in body
    else:
        assert front["created"]
        assert f"  - {case['kind']}" in text  # the template's tag
        assert "<!--" not in body  # the placeholder comment is filled
    if case["kind"] == "clipping":
        assert front["source"] == "Example"
        assert front["url"] == "https://example.com/x"


@pytest.mark.parametrize("case", SIMPLE_CASES, ids=[c["kind"] for c in SIMPLE_CASES])
def test_simple_capture_dedupes_and_never_clobbers(
    vault, capsys, tmp_path, case
):
    _write_registry(vault, ["acme"])
    args = _simple_args(tmp_path, case, "Same Title", "First version.\n")
    code, first = _capture(vault, *args, capsys=capsys)
    assert code == 0 and first["created"] is True
    before = (vault / first["path"]).read_bytes()

    # Repeating unchanged content returns the existing path untouched.
    code, second = _capture(vault, *args, capsys=capsys)
    assert code == 0
    assert second["path"] == first["path"]
    assert second["created"] is False
    assert second["content_sha256"] == first["content_sha256"]
    assert (vault / first["path"]).read_bytes() == before

    # Changed content under the same title lands in a new file.
    changed = _simple_args(
        tmp_path, case, "Same Title", "Second version.\n", name="note2.md"
    )
    code, third = _capture(vault, *changed, capsys=capsys)
    assert code == 0
    assert third["created"] is True
    assert third["path"] != first["path"]
    assert third["path"].startswith(case["area_dir"] + "/")
    assert (vault / first["path"]).read_bytes() == before
    assert "Second version." in (vault / third["path"]).read_text(encoding="utf-8")


@pytest.mark.parametrize("case", SIMPLE_CASES, ids=[c["kind"] for c in SIMPLE_CASES])
def test_simple_capture_unknown_area_leaves_vault_unchanged(
    vault, capsys, tmp_path, case
):
    _write_registry(vault, ["acme"])
    before = _vault_files(vault)
    args = _simple_args(tmp_path, case, "Some Note", "Body text.\n")
    args[args.index("--area") + 1] = "unregistered"
    code, payload = _capture(vault, *args, capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] == "unknown_area"
    assert _vault_files(vault) == before


@pytest.mark.parametrize("case", SIMPLE_CASES, ids=[c["kind"] for c in SIMPLE_CASES])
def test_simple_capture_missing_registry_leaves_vault_unchanged(
    vault, capsys, tmp_path, case
):
    (vault / "Metadata" / "area_registry.md").unlink()
    before = _vault_files(vault)
    args = _simple_args(tmp_path, case, "Some Note", "Body text.\n")
    code, payload = _capture(vault, *args, capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] == "unknown_area"
    assert _vault_files(vault) == before


@pytest.mark.parametrize("case", SIMPLE_CASES, ids=[c["kind"] for c in SIMPLE_CASES])
def test_simple_capture_pristine_init_ignores_commented_example(
    vault, capsys, tmp_path, case
):
    """The packaged registry's commented ``- acme`` example registers nothing.

    A freshly initialized vault rejects the example slug with
    ``unknown_area`` (no note, and the failure precedes any commit), and
    the same capture succeeds only after an active entry is added.
    """
    reg = vault / "Metadata" / "area_registry.md"
    assert "- acme" in reg.read_text(encoding="utf-8")  # still the packaged file
    before = _vault_files(vault)
    args = _simple_args(tmp_path, case, "Pristine Note", "Body text.\n")
    code, payload = _capture(vault, *args, capsys=capsys)
    assert code == 2
    assert payload["ok"] is False
    assert payload["error"]["code"] == "unknown_area"
    assert _vault_files(vault) == before

    _write_registry(vault, ["acme"])
    code, result = _capture(vault, *args, capsys=capsys)
    assert code == 0
    assert result["created"] is True
    assert result["path"].startswith(case["area_dir"] + "/")


@pytest.mark.parametrize(
    "unsafe", ["../x", "..", ".", "a/b", "a\\b", "", "has space", "README.md"]
)
@pytest.mark.parametrize("case", SIMPLE_CASES, ids=[c["kind"] for c in SIMPLE_CASES])
def test_simple_capture_unsafe_area_rejected_without_mutation(
    vault, capsys, tmp_path, case, unsafe
):
    _write_registry(vault, ["acme"])
    before = _vault_files(vault)
    args = _simple_args(tmp_path, case, "Some Note", "Body text.\n")
    args[args.index("--area") + 1] = unsafe
    code, payload = _capture(vault, *args, capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"
    assert _vault_files(vault) == before
    # Nothing escaped the vault next to it either.
    assert not (vault.parent / "x.md").exists()


@pytest.mark.parametrize("case", SIMPLE_CASES, ids=[c["kind"] for c in SIMPLE_CASES])
def test_simple_capture_requires_title_and_area(vault, capsys, tmp_path, case):
    _write_registry(vault, ["acme"])
    no_title = _simple_args(tmp_path, case, "T", "Body.\n")
    del no_title[no_title.index("--title") : no_title.index("--title") + 2]
    code, payload = _capture(vault, *no_title, capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"
    no_area = _simple_args(tmp_path, case, "T", "Body.\n", name="b.md")
    del no_area[no_area.index("--area") : no_area.index("--area") + 2]
    code, payload = _capture(vault, *no_area, capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"


@pytest.mark.parametrize("case", SIMPLE_CASES, ids=[c["kind"] for c in SIMPLE_CASES])
def test_simple_capture_optional_origin_is_validated_and_stored(
    vault, capsys, tmp_path, case
):
    _write_registry(vault, ["acme"])
    args = _simple_args(tmp_path, case, "Origin Note", "Body.\n")
    args += ["--origin", "claude-code"]
    code, result = _capture(vault, *args, capsys=capsys)
    assert code == 0
    assert result["origin"] == "claude-code"
    front = parse_frontmatter(
        (vault / result["path"]).read_text(encoding="utf-8")
    )
    assert front["origin"] == "claude-code"

    bad = _simple_args(tmp_path, case, "Bad Origin", "Body.\n", name="c.md")
    bad += ["--origin", "Bad Origin!"]
    code, payload = _capture(vault, *bad, capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] == "invalid_origin"


def test_simple_capture_actor_stored_from_flag_env_and_explicit_wins(
    vault, capsys, tmp_path, monkeypatch
):
    _write_registry(vault, ["acme"])
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    case = {"kind": "idea", "extra": []}

    # Explicit flag wins over the environment.
    monkeypatch.setenv("LEXICON_ACTOR", "env-actor")
    args = _simple_args(tmp_path, case, "Flag Actor", "First body.\n", name="a.md")
    code, result = _capture(vault, *args, "--actor", "w1", capsys=capsys)
    assert code == 0, result
    assert result["captured_by"] == "w1"
    front = parse_frontmatter((vault / result["path"]).read_text(encoding="utf-8"))
    assert front["captured_by"] == "w1"

    # Environment supplies the actor when no flag is given.
    args = _simple_args(tmp_path, case, "Env Actor", "Second body.\n", name="b.md")
    code, result = _capture(vault, *args, capsys=capsys)
    assert code == 0, result
    assert result["captured_by"] == "env-actor"
    front = parse_frontmatter((vault / result["path"]).read_text(encoding="utf-8"))
    assert front["captured_by"] == "env-actor"

    # No actor anywhere omits the key entirely.
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    args = _simple_args(tmp_path, case, "No Actor", "Third body.\n", name="c.md")
    code, result = _capture(vault, *args, capsys=capsys)
    assert code == 0, result
    assert result["captured_by"] is None
    front = parse_frontmatter((vault / result["path"]).read_text(encoding="utf-8"))
    assert "captured_by" not in front


def test_simple_capture_actor_excluded_from_content_hash(
    vault, capsys, tmp_path, monkeypatch
):
    _write_registry(vault, ["acme"])
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    case = {"kind": "idea", "extra": []}
    args = _simple_args(tmp_path, case, "Hash Actor", "Same body.\n", name="a.md")
    code, with_actor = _capture(vault, *args, "--actor", "w1", capsys=capsys)
    assert code == 0, with_actor
    args = _simple_args(tmp_path, case, "Hash Actor", "Same body.\n", name="b.md")
    code, without_actor = _capture(vault, *args, capsys=capsys)
    assert code == 0, without_actor
    assert with_actor["content_sha256"] == without_actor["content_sha256"]
    # The actor-less repeat dedupes onto the actor-stamped note.
    assert without_actor["path"] == with_actor["path"]
    assert without_actor["created"] is False


def test_simple_capture_invalid_actor_rejected_without_mutation(
    vault, capsys, tmp_path, monkeypatch
):
    _write_registry(vault, ["acme"])
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    before = _vault_files(vault)
    case = {"kind": "idea", "extra": []}
    args = _simple_args(tmp_path, case, "Bad Actor", "Body.\n")
    code, payload = _capture(vault, *args, "--actor", "bad actor!", capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] == "invalid_actor"
    assert _vault_files(vault) == before


def test_simple_capture_reads_stdin(vault, capsys, monkeypatch):
    _write_registry(vault, ["acme"])
    monkeypatch.setattr(sys, "stdin", io.StringIO("Stdin body.\n"))
    code, result = _capture(
        vault,
        "--kind", "idea", "--input", "-",
        "--title", "Stdin Idea", "--area", "acme",
        capsys=capsys,
    )
    assert code == 0
    assert result["path"].startswith("Sources/Ideas/acme/")
    assert "Stdin body." in (vault / result["path"]).read_text(encoding="utf-8")


def test_simple_capture_custom_date_and_id(vault, capsys, tmp_path):
    _write_registry(vault, ["acme"])
    input_path = _write_text_input(tmp_path, "m.md", "Dated body.\n")
    code, result = _capture(
        vault,
        "--kind", "meeting", "--input", str(input_path),
        "--title", "Dated Meeting", "--area", "acme", "--date", "2026-01-15",
        capsys=capsys,
    )
    assert code == 0
    assert result["path"] == "Sources/Meetings/acme/2026-01-15-dated-meeting.md"
    front = parse_frontmatter(
        (vault / result["path"]).read_text(encoding="utf-8")
    )
    assert front["date"] == "2026-01-15"

    bad = _write_text_input(tmp_path, "bad.md", "Body.\n")
    code, payload = _capture(
        vault,
        "--kind", "idea", "--input", str(bad),
        "--title", "Bad Date", "--area", "acme", "--date", "15.01.2026",
        capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"

    with_id = _write_text_input(tmp_path, "i.md", "ID body.\n")
    code, result = _capture(
        vault,
        "--kind", "idea", "--input", str(with_id),
        "--title", "ID Idea", "--area", "acme", "--id", "my-idea",
        capsys=capsys,
    )
    assert code == 0
    assert result["path"] == "Sources/Ideas/acme/my-idea.md"


def test_simple_capture_empty_input_rejected(vault, capsys, tmp_path):
    _write_registry(vault, ["acme"])
    empty = _write_text_input(tmp_path, "empty.md", "  \n\n")
    code, payload = _capture(
        vault,
        "--kind", "idea", "--input", str(empty),
        "--title", "Empty", "--area", "acme",
        capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_record"


@pytest.mark.parametrize("kind", ["meeting", "idea"])
def test_simple_capture_source_url_only_for_clipping(
    vault, capsys, tmp_path, kind
):
    _write_registry(vault, ["acme"])
    input_path = _write_text_input(tmp_path, "n.md", "Body.\n")
    code, payload = _capture(
        vault,
        "--kind", kind, "--input", str(input_path),
        "--title", "T", "--area", "acme", "--source", "S",
        capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"


@pytest.mark.parametrize("case", SIMPLE_CASES, ids=[c["kind"] for c in SIMPLE_CASES])
def test_simple_capture_rejects_account(vault, capsys, tmp_path, case):
    _write_registry(vault, ["acme"])
    args = _simple_args(tmp_path, case, "T", "Body.\n")
    args += ["--account", "kite"]
    code, payload = _capture(vault, *args, capsys=capsys)
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"


@pytest.mark.parametrize("kind", ["chat", "transcript"])
def test_chat_and_transcript_still_require_origin(vault, capsys, kind):
    fixture = "record_chat.json" if kind == "chat" else "record_transcript.json"
    code, payload = _capture(
        vault, "--kind", kind, "--input", str(FIXTURES / fixture),
        capsys=capsys,
    )
    assert code == 2
    assert payload["error"]["code"] == "invalid_params"


def test_chat_area_hint_ignores_registry(vault, capsys):
    # Chat/transcript keep their contract: --area is an unvalidated hint.
    code, result = _capture(
        vault,
        "--kind", "chat", "--origin", "claude-code",
        "--input", str(FIXTURES / "claude.jsonl"),
        "--area", "never-registered",
        capsys=capsys,
    )
    assert code == 0
    assert result["created"] is True
    front = parse_frontmatter(
        (vault / result["path"]).read_text(encoding="utf-8")
    )
    assert front["area"] == "never-registered"


def test_simple_capture_time_change_does_not_duplicate(open_vault, vault):
    _write_registry(vault, ["acme"])
    first = capture_api(
        open_vault,
        kind="idea",
        raw="Timeless body.\n",
        title="Timeless",
        area="acme",
        now="2026-11-22T08:00:00Z",
    )
    assert first["created"] is True
    before = (vault / first["path"]).read_bytes()
    second = capture_api(
        open_vault,
        kind="idea",
        raw="Timeless body.\n",
        title="Timeless",
        area="acme",
        now="2026-11-23T09:30:00Z",
    )
    assert second["created"] is False
    assert second["path"] == first["path"]
    assert (vault / first["path"]).read_bytes() == before


def test_simple_capture_registry_accepts_plain_lines(vault, capsys, tmp_path):
    (vault / "Metadata" / "area_registry.md").write_text(
        "# Areas\n\nacme\n\n- beta\n", encoding="utf-8"
    )
    for area in ("acme", "beta"):
        input_path = _write_text_input(tmp_path, f"{area}.md", "Body.\n")
        code, result = _capture(
            vault,
            "--kind", "idea", "--input", str(input_path),
            "--title", f"Idea {area}", "--area", area,
            capsys=capsys,
        )
        assert code == 0, area
        assert result["path"].startswith(f"Sources/Ideas/{area}/")


def test_init_creates_area_registry(vault):
    reg = vault / "Metadata" / "area_registry.md"
    assert reg.is_file()
    assert "area" in reg.read_text(encoding="utf-8").lower()


def test_registry_strips_html_comment_variants(open_vault, vault):
    """Only active lines register slugs; comments never do.

    Multi-line, chained, inline, and unclosed ``<!--`` spans are all
    stripped before parsing, while ordinary bullets, tables, and
    ``areas:`` lines keep working.
    """
    (vault / "Metadata" / "area_registry.md").write_text(
        "# Area registry\n"
        "\n"
        "<!-- Example:\n"
        "- acme\n"
        "-->\n"
        "<!-- one --> <!-- two -->\n"
        "- beta <!-- inline note -->\n"
        "| delta | Team Delta |\n"
        "areas: epsilon\n"
        "<!-- trailing unclosed comment\n"
        "- gamma\n",
        encoding="utf-8",
    )
    assert load_registered_areas(open_vault) == {"beta", "delta", "epsilon"}


def test_simple_capture_commits_and_syncs_all_kinds(
    tmp_path, monkeypatch, capsys
):
    import subprocess

    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Lexicon Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "lexicon-test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Lexicon Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "lexicon-test@example.com")

    def git(*args: str, cwd: Path) -> str:
        proc = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True
        )
        assert proc.returncode == 0, f"git {args} failed: {proc.stderr}"
        return proc.stdout.strip()

    bare = tmp_path / "remote.git"
    git("init", "--bare", "-b", "main", str(bare), cwd=tmp_path)
    clone = tmp_path / "v"
    git("clone", str(bare), str(clone), cwd=tmp_path)
    assert main(["init", str(clone), "--vault-id", "sync-test"]) == 0
    capsys.readouterr()
    _write_registry(clone, ["acme"])

    # An unrelated change is present before the first capture.
    unrelated = clone / "Evidence" / "acme" / "keep.md"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("# keep\n", encoding="utf-8")

    kinds = [
        ("meeting", []),
        ("idea", []),
        ("clipping", ["--source", "S", "--url", "https://example.com"]),
    ]
    for kind, extra in kinds:
        input_path = _write_text_input(tmp_path, f"{kind}.md", f"{kind} body.\n")
        code = main([
            "--root", str(clone), "--json", "capture",
            "--kind", kind, "--input", str(input_path),
            "--title", f"{kind} title", "--area", "acme", *extra,
        ])
        payload = json.loads(capsys.readouterr().out)
        assert code == 0, payload
        assert payload["created"] is True
        assert payload["sync"]["status"] == "no_upstream"
        assert payload["sync"]["committed"] is True

    git("push", "-u", "origin", "main", cwd=clone)
    followup = _write_text_input(tmp_path, "followup.md", "Followup body.\n")
    code = main([
        "--root", str(clone), "--json", "capture",
        "--kind", "idea", "--input", str(followup),
        "--title", "Followup", "--area", "acme",
    ])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0, payload
    assert payload["sync"]["status"] == "pushed"
    assert payload["sync"]["pushed"] is True

    # The unrelated change is preserved byte-for-byte.
    assert unrelated.read_text(encoding="utf-8") == "# keep\n"
    # The pushed note reached the remote.
    proc = subprocess.run(
        ["git", "--git-dir", str(bare), "show", f"HEAD:{payload['path']}"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Followup body." in proc.stdout


MEETING_TEMPLATE_HEADINGS = (
    "# Context",
    "# Atmosphere",
    "# Summary (factual)",
    "# Decisions",
    "# Action Items",
    "# Unresolved Points",
    "# Signals (neutral)",
    "# Transcript Link",
    "# AI Evaluation (for the user)",
    "# Distilled",
)

MEETING_PLACEHOLDERS = (
    "Brief notes on tone",
    "What the user did well",
    "What they could improve",
    "One concrete experiment",
    "- Goal:",
    "- Background:",
)


def _heading_lines(body: str) -> list[str]:
    return [line.strip() for line in body.splitlines()]


def _section_between(body: str, heading: str, next_heading: str | None) -> str:
    start = body.index(heading) + len(heading)
    end = body.index(next_heading, start) if next_heading else len(body)
    return body[start:end]


@pytest.mark.parametrize("case", SIMPLE_CASES, ids=[c["kind"] for c in SIMPLE_CASES])
def test_simple_capture_lints_clean(vault, capsys, tmp_path, case):
    """Each new kind captures through the CLI and lints clean."""
    _write_registry(vault, ["acme"])
    args = _simple_args(
        tmp_path, case, f"Lintable {case['kind']}", f"{case['kind']} body.\n"
    )
    code, result = _capture(vault, *args, capsys=capsys)
    assert code == 0
    assert result["created"] is True
    code, linted = _lint(vault, result["path"], capsys=capsys)
    assert code == 0, linted
    assert linted["ok"] is True
    assert linted["errors"] == []
    assert linted["checked"] == 1


def test_meeting_capture_merges_sections_without_duplicates(
    vault, capsys, tmp_path
):
    _write_registry(vault, ["acme"])
    structured = (
        "Intro line before any heading.\n"
        "\n"
        "# Context\n"
        "Pilot kickoff with acme.\n"
        "\n"
        "## Summary\n"
        "We agreed to start Monday.\n"
        "\n"
        "# Decisions\n"
        "- Start Monday\n"
        "\n"
        "# Action Items\n"
        "- Alice ships notes\n"
    )
    input_path = _write_text_input(tmp_path, "structured.md", structured)
    code, result = _capture(
        vault,
        "--kind", "meeting", "--input", str(input_path),
        "--title", "Structured Sync", "--area", "acme",
        capsys=capsys,
    )
    assert code == 0
    text = (vault / result["path"]).read_text(encoding="utf-8")
    body = text.split("---", 2)[2]
    lines = _heading_lines(body)

    # Every template heading appears exactly once: no duplicated sections.
    for heading in MEETING_TEMPLATE_HEADINGS:
        assert lines.count(heading) == 1, heading

    # Supplied content merged into its section, in template order.
    context = _section_between(body, "# Context", "# Atmosphere")
    assert "Pilot kickoff with acme." in context
    assert "(None)" not in context
    summary = _section_between(body, "# Summary (factual)", "# Decisions")
    assert "Intro line before any heading." in summary
    assert "We agreed to start Monday." in summary
    assert summary.index("Intro line before any heading.") < summary.index(
        "We agreed to start Monday."
    )
    assert "(None)" not in summary
    decisions = _section_between(body, "# Decisions", "# Action Items")
    assert "- Start Monday" in decisions
    assert "(None)" not in decisions
    actions = _section_between(body, "# Action Items", "# Unresolved Points")
    assert "- Alice ships notes" in actions
    assert "(None)" not in actions

    # Empty sections stay neutral; instructional prompts never ship.
    for placeholder in MEETING_PLACEHOLDERS:
        assert placeholder not in body
    atmosphere = _section_between(body, "# Atmosphere", "# Summary (factual)")
    assert atmosphere.strip() == "- (None)"
    ai_eval = _section_between(
        body, "# AI Evaluation (for the user)", "# Distilled"
    )
    assert ai_eval.strip() == "- (None)"

    code, linted = _lint(vault, result["path"], capsys=capsys)
    assert code == 0, linted
    assert linted["ok"] is True


def test_meeting_capture_unstructured_goes_to_summary(vault, capsys, tmp_path):
    _write_registry(vault, ["acme"])
    input_path = _write_text_input(
        tmp_path, "plain.md", "Discussed the pilot rollout.\n"
    )
    code, result = _capture(
        vault,
        "--kind", "meeting", "--input", str(input_path),
        "--title", "Plain Sync", "--area", "acme",
        capsys=capsys,
    )
    assert code == 0
    text = (vault / result["path"]).read_text(encoding="utf-8")
    body = text.split("---", 2)[2]
    lines = _heading_lines(body)
    for heading in MEETING_TEMPLATE_HEADINGS:
        assert lines.count(heading) == 1, heading
    for placeholder in MEETING_PLACEHOLDERS:
        assert placeholder not in body

    # Unstructured input lives inside Summary, not before Context.
    assert body.index("# Context") < body.index("# Summary (factual)")
    assert body.index("# Summary (factual)") < body.index(
        "Discussed the pilot rollout."
    ) < body.index("# Decisions")
    assert body.index("Discussed the pilot rollout.") > body.index("# Context")

    code, linted = _lint(vault, result["path"], capsys=capsys)
    assert code == 0, linted
    assert linted["ok"] is True


def test_meeting_capture_stray_title_dedupes_and_extras_append(
    vault, capsys, tmp_path
):
    _write_registry(vault, ["acme"])
    raw = (
        "# Plain Sync\n"
        "\n"
        "Hallway note.\n"
        "\n"
        "# Context\n"
        "First context.\n"
        "\n"
        "# Context\n"
        "Second context.\n"
        "\n"
        "# Risks\n"
        "Risk body.\n"
    )
    input_path = _write_text_input(tmp_path, "stray.md", raw)
    code, result = _capture(
        vault,
        "--kind", "meeting", "--input", str(input_path),
        "--title", "Plain Sync", "--area", "acme",
        capsys=capsys,
    )
    assert code == 0
    text = (vault / result["path"]).read_text(encoding="utf-8")
    body = text.split("---", 2)[2]
    lines = _heading_lines(body)

    # The stray H1 title drops its heading; only the note title remains.
    assert lines.count("# Plain Sync") == 1
    # Duplicate Context sections merge under one heading.
    assert lines.count("# Context") == 1
    context = _section_between(body, "# Context", "# Atmosphere")
    assert "First context." in context
    assert "Second context." in context
    # The stray title body becomes unstructured Summary input.
    summary = _section_between(body, "# Summary (factual)", "# Decisions")
    assert "Hallway note." in summary
    # Unrecognized sections after the first recognized one are preserved.
    assert lines.count("# Risks") == 1
    assert "Risk body." in body
    assert body.index("# Distilled") < body.index("# Risks")
    for placeholder in MEETING_PLACEHOLDERS:
        assert placeholder not in body


def test_meeting_capture_preserves_colliding_extra_headings_verbatim(
    vault, capsys, tmp_path
):
    """Unrecognized sections with colliding normalized keys stay distinct.

    ``### Risks (technical):`` and ``## Risks (legal):`` both normalize
    to ``risks``, but each must keep its own original heading line
    (level markers and label intact), body, and order after ``Distilled``.
    """
    _write_registry(vault, ["acme"])
    raw = (
        "# Context\n"
        "Kickoff context.\n"
        "\n"
        "### Risks (technical):\n"
        "Latency risk.\n"
        "\n"
        "## Risks (legal):\n"
        "Contract risk.\n"
    )
    input_path = _write_text_input(tmp_path, "colliding.md", raw)
    code, result = _capture(
        vault,
        "--kind", "meeting", "--input", str(input_path),
        "--title", "Colliding Risks", "--area", "acme",
        capsys=capsys,
    )
    assert code == 0
    text = (vault / result["path"]).read_text(encoding="utf-8")
    body = text.split("---", 2)[2]
    lines = _heading_lines(body)

    # Both headings survive verbatim: level markers, labels, and order.
    assert lines.count("### Risks (technical):") == 1
    assert lines.count("## Risks (legal):") == 1
    assert "# Risks" not in lines
    tech_at = body.index("### Risks (technical):")
    legal_at = body.index("## Risks (legal):")
    assert body.index("# Distilled") < tech_at < legal_at
    # Bodies stay with their own headings, not concatenated.
    tech_body = body[tech_at:legal_at]
    assert "Latency risk." in tech_body
    assert "Contract risk." not in tech_body
    legal_body = body[legal_at:]
    assert "Contract risk." in legal_body
    assert "Latency risk." not in legal_body
    for placeholder in MEETING_PLACEHOLDERS:
        assert placeholder not in body


def _record_transcript(stable_id: str, body: str, title: str = "T") -> str:
    return json.dumps(
        {
            "kind": "transcript",
            "origin": "manual",
            "stable_id": stable_id,
            "title": title,
            "body": body,
        }
    )


def test_dedupe_stable_id_returns_existing_despite_changed_body(open_vault):
    first = capture_api(
        open_vault,
        kind="transcript",
        origin="manual",
        raw=_record_transcript("audio-dedupe-001", "First version.\n"),
        dedupe="stable_id",
    )
    assert first["created"] is True
    before = (open_vault.root / first["path"]).read_bytes()

    second = capture_api(
        open_vault,
        kind="transcript",
        origin="manual",
        raw=_record_transcript("audio-dedupe-001", "Second version.\n"),
        dedupe="stable_id",
    )
    assert second["created"] is False
    assert second["path"] == first["path"]
    assert second["revision"] == 1
    assert second["stable_id"] == "audio-dedupe-001"
    assert (open_vault.root / first["path"]).read_bytes() == before
    assert not list(
        (open_vault.root / "Sources/Transcripts/Manual").glob("*.r2.md")
    )


def test_dedupe_stable_id_yields_latest_revision(open_vault):
    capture_api(
        open_vault,
        kind="transcript",
        origin="manual",
        raw=_record_transcript("audio-dedupe-002", "First version.\n"),
    )
    rev2 = capture_api(
        open_vault,
        kind="transcript",
        origin="manual",
        raw=_record_transcript("audio-dedupe-002", "Second version.\n"),
    )
    assert rev2["revision"] == 2

    third = capture_api(
        open_vault,
        kind="transcript",
        origin="manual",
        raw=_record_transcript("audio-dedupe-002", "Third version.\n"),
        dedupe="stable_id",
    )
    assert third["created"] is False
    assert third["path"] == rev2["path"]
    assert third["revision"] == 2


def test_dedupe_unknown_mode_raises(open_vault):
    with pytest.raises(Exception) as excinfo:
        capture_api(
            open_vault,
            kind="transcript",
            origin="manual",
            raw=_record_transcript("audio-dedupe-003", "Body.\n"),
            dedupe="bogus",
        )
    assert excinfo.value.code == "invalid_params"


def test_dedupe_stable_id_rejected_for_simple_kinds(open_vault, tmp_path):
    from lexicon.errors import LexiconError

    with pytest.raises(LexiconError) as excinfo:
        capture_api(
            open_vault,
            kind="meeting",
            raw="notes",
            title="T",
            area="acme",
            dedupe="stable_id",
        )
    assert excinfo.value.code == "invalid_params"
