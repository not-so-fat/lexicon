"""Fireflies name migration on synthetic fixture vaults only."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from lexicon.capture import capture
from lexicon.capture import fireflies_migrate as migrate
from lexicon.cli import main
from lexicon.vault import Vault

FF = "Sources/Transcripts/Fireflies"
KITE = f"{FF}/kite"
PERSONAL = f"{FF}/personal"


def _note(stable_id: str | None, title: str | None, created: str | None,
          body: str, revision: int = 1, previous: str | None = None) -> str:
    lines = ["---", 'kind: "transcript"', 'origin: "fireflies"']
    if stable_id:
        lines.append(f'stable_id: "{stable_id}"')
    if title is not None:
        lines.append(f"title: {json.dumps(title)}")
    if created:
        lines.append(f'created: "{created}"')
    lines.append('captured: "2026-03-20T00:00:00Z"')
    lines.append(f"revision: {revision}")
    if previous:
        lines.append(f'previous: "{previous}"')
    lines.append("---")
    return "\n".join(lines) + "\n\n" + body


def _put(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


LINKS_BEFORE = """# Links

See [[ff-bare-1]] and [[ff-bare-1#Decisions|the sync]].
Embed ![[ff-dup-2.r2]] and path [[Sources/Transcripts/Fireflies/kite/ff-dup-2.md|old]].
Block [[ff-bare-1#^abc123]].
| table | [[ff-bare-1\\|alias]] |
Nested [[Acme sync_ff-nest-3|nested]].
Kept [[2026-03-09_Old Title_ff-keep-4]] and [[Other note]].
"""

LINKS_AFTER = """# Links

See [[2026-03-10_Weekly Sync_ff-bare-1]] and [[2026-03-10_Weekly Sync_ff-bare-1#Decisions|the sync]].
Embed ![[2026-03-11_Design Review_ff-dup-2]] and path [[Sources/Transcripts/Fireflies/kite/2026-03-11_Design Review_ff-dup-2.md|old]].
Block [[2026-03-10_Weekly Sync_ff-bare-1#^abc123]].
| table | [[2026-03-10_Weekly Sync_ff-bare-1\\|alias]] |
Nested [[2026-03-12_Kite-Acme sync_ff-nest-3|nested]].
Kept [[2026-03-09_Old Title_ff-keep-4]] and [[Other note]].
"""


@pytest.fixture
def legacy(vault: Path) -> Path:
    """Synthetic history: bare IDs, revisions, copies, nesting, conflicts."""
    _put(vault, f"{KITE}/ff-bare-1.md",
         _note("ff-bare-1", "Weekly Sync", "2026-03-10", "A: bare body.\n"))
    _put(vault, f"{KITE}/ff-dup-2.md",
         _note("ff-dup-2", "Design Review", "2026-03-11", "A: first take.\n"))
    _put(vault, f"{KITE}/ff-dup-2.r2.md",
         _note("ff-dup-2", "Design Review", "2026-03-11", "A: second take.\n",
               revision=2, previous="[[ff-dup-2]]"))
    # Mac legacy copy, byte-identical body to ff-dup-2.md.
    _put(vault, f"{KITE}/2026-03-11_Design Review_ff-dup-2.md",
         _note("ff-dup-2", "Design Review", "2026-03-11", "A: first take.\n"))
    # Slash-created nested path (no frontmatter, Mac legacy).
    _put(vault, f"{KITE}/2026-03-12_Kite/Acme sync_ff-nest-3.md", "A: nested.\n")
    # Healthy legacy single copy: must stay untouched.
    _put(vault, f"{KITE}/2026-03-09_Old Title_ff-keep-4.md",
         _note("ff-keep-4", "Old: Title", "2026-03-09", "A: keep.\n"))
    _put(vault, f"{PERSONAL}/ff-p-6.md",
         _note("ff-p-6", "1:1 [notes]", "2026-03-13", "A: personal.\n"))
    _put(vault, "Synthesis/links.md", LINKS_BEFORE)
    return vault


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*") if p.is_file() and ".git" not in p.parts
    }


def _files(vault: Path, rel: str) -> list[str]:
    base = vault / rel
    return sorted(p.relative_to(base).as_posix() for p in base.rglob("*.md"))


def test_preview_is_read_only_and_repeatable(legacy, capsys):
    before = _snapshot(legacy)
    assert main(["--root", str(legacy), "fireflies", "migrate"]) == 0
    first = capsys.readouterr().out
    assert main(["--root", str(legacy), "fireflies", "migrate"]) == 0
    second = capsys.readouterr().out
    assert first == second
    assert _snapshot(legacy) == before
    assert "preview; no changes written" in first
    assert (
        f"rename   {KITE}/ff-bare-1.md -> {KITE}/2026-03-10_Weekly Sync_ff-bare-1.md"
        in first
    )
    assert (
        f"flatten  {KITE}/2026-03-12_Kite/Acme sync_ff-nest-3.md -> "
        f"{KITE}/2026-03-12_Kite-Acme sync_ff-nest-3.md" in first
    )
    assert f"rename   {PERSONAL}/ff-p-6.md -> {PERSONAL}/2026-03-13_1-1 -notes_ff-p-6.md" in first
    assert f"merge    {KITE}/ff-dup-2.md, {KITE}/ff-dup-2.r2.md -> " in first
    assert "links    Synthesis/links.md (7 link(s))" in first
    assert "ff-keep-4" not in first.replace("[[2026-03-09_Old Title_ff-keep-4]]", "")
    assert (
        "summary: renamed=2 flattened=1 merged_groups=1 duplicates_removed=2 "
        "distinct_merged=1 link_files=1 links=7 conflicts=0 ambiguous_links=0"
    ) in first
    assert "Rerun with --apply" in first


def test_apply_renames_flattens_merges_and_repairs_links(legacy, capsys):
    assert main(["--root", str(legacy), "fireflies", "migrate", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "applied through the engine" in out
    assert _files(legacy, KITE) == [
        "2026-03-09_Old Title_ff-keep-4.md",
        "2026-03-10_Weekly Sync_ff-bare-1.md",
        "2026-03-11_Design Review_ff-dup-2.md",
        "2026-03-12_Kite-Acme sync_ff-nest-3.md",
    ]
    assert not (legacy / KITE / "2026-03-12_Kite").exists()
    assert _files(legacy, PERSONAL) == ["2026-03-13_1-1 -notes_ff-p-6.md"]
    assert (legacy / "Synthesis/links.md").read_text(encoding="utf-8") == LINKS_AFTER

    merged = (legacy / KITE / "2026-03-11_Design Review_ff-dup-2.md").read_text(
        encoding="utf-8")
    assert "A: second take." in merged  # newest revision is primary
    assert merged.count("A: first take.") == 1  # identical copies collapse
    assert merged.count(migrate.MERGE_MARKER) == 1
    assert "previous:" not in merged
    assert 'stable_id: "ff-dup-2"' in merged

    bare = (legacy / KITE / "2026-03-10_Weekly Sync_ff-bare-1.md").read_text(
        encoding="utf-8")
    assert bare == _note("ff-bare-1", "Weekly Sync", "2026-03-10", "A: bare body.\n")


def test_repeat_preview_after_apply_is_empty(legacy, capsys):
    assert main(["--root", str(legacy), "fireflies", "migrate", "--apply"]) == 0
    capsys.readouterr()
    after = _snapshot(legacy)
    for _ in range(2):
        assert main(["--root", str(legacy), "fireflies", "migrate"]) == 0
        out = capsys.readouterr().out
        assert "Nothing to migrate." in out
        assert "renamed=0 flattened=0 merged_groups=0 duplicates_removed=0" in out
    assert main(["--root", str(legacy), "fireflies", "migrate", "--apply"]) == 0
    assert _snapshot(legacy) == after


def test_recapture_after_migration_is_noop(legacy, capsys):
    assert main(["--root", str(legacy), "fireflies", "migrate", "--apply"]) == 0
    for stable_id, title, ts in (
        ("ff-bare-1", "Weekly Sync", "2026-03-10T09:00:00Z"),
        ("ff-nest-3", "Kite/Acme sync", "2026-03-12T09:00:00Z"),
        ("ff-keep-4", "Old: Title", "2026-03-09T09:00:00Z"),
    ):
        raw = json.dumps({"kind": "transcript", "origin": "fireflies",
                          "stable_id": stable_id, "timestamp": ts, "title": title,
                          "account": "kite", "body": "A: new bytes."})
        result = capture(Vault(legacy), kind="transcript", origin="fireflies", raw=raw)
        assert result["created"] is False, stable_id
    assert len(_files(legacy, KITE)) == 4


def test_conflicts_reported_and_block_apply(legacy, capsys):
    # No date or title anywhere: the canonical name cannot be derived.
    _put(legacy, f"{KITE}/ff-nodate-5.md", _note("ff-nodate-5", None, None, "x\n"))
    # Frontmatter and filename disagree on the ID.
    _put(legacy, f"{KITE}/2026-03-14_X/Y_ff-name-7.md",
         _note("ff-other-8", "X/Y", "2026-03-14", "y\n"))
    assert main(["--root", str(legacy), "fireflies", "migrate"]) == 0
    out = capsys.readouterr().out
    assert f"conflict {KITE}/ff-nodate-5.md: missing meeting date or title" in out
    assert f"conflict {KITE}/2026-03-14_X/Y_ff-name-7.md: frontmatter id" in out
    before = _snapshot(legacy)
    assert main(["--root", str(legacy), "fireflies", "migrate", "--apply"]) == 2
    assert "migration_conflicts" in capsys.readouterr().err
    assert _snapshot(legacy) == before

    assert main(["--root", str(legacy), "fireflies", "migrate", "--apply",
                 "--skip-conflicts"]) == 0
    assert (legacy / KITE / "ff-nodate-5.md").is_file()
    assert (legacy / KITE / "2026-03-14_X/Y_ff-name-7.md").is_file()
    assert (legacy / KITE / "2026-03-10_Weekly Sync_ff-bare-1.md").is_file()


def test_target_occupied_by_other_note_is_conflict(vault, capsys):
    _put(vault, f"{KITE}/ff-c-1.md", _note("ff-c-1", "T", "2026-03-10", "a\n"))
    _put(vault, f"{KITE}/2026-03-10_T_ff-c-1.md", "unrelated, no id\n")
    # The plain-name copy has no frontmatter but its name encodes the ID, so
    # both are one group; distinct content is preserved in the merge.
    result = migrate.plan(Vault(vault))
    (group,) = result["groups"]
    assert group["action"] == "merge"
    assert group["target"] == f"{KITE}/2026-03-10_T_ff-c-1.md"
    assert group["distinct_content_from"]


def test_ambiguous_bare_link_left_unchanged(vault, capsys):
    _put(vault, f"{KITE}/ff-amb-1.md", _note("ff-amb-1", "T", "2026-03-10", "a\n"))
    _put(vault, "Notes/ff-amb-1.md", "a different note with the same name\n")
    _put(vault, "Notes/ref.md", "[[ff-amb-1]] and [[Sources/Transcripts/Fireflies/kite/ff-amb-1]]\n")
    assert main(["--root", str(vault), "fireflies", "migrate", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "ambiguous link [[ff-amb-1]] in Notes/ref.md" in out
    assert (vault / "Notes/ref.md").read_text(encoding="utf-8") == (
        "[[ff-amb-1]] and [[Sources/Transcripts/Fireflies/kite/2026-03-10_T_ff-amb-1]]\n"
    )


def test_account_filter_limits_scope(legacy, capsys):
    assert main(["--root", str(legacy), "fireflies", "migrate", "--account",
                 "personal", "--apply"]) == 0
    assert _files(legacy, PERSONAL) == ["2026-03-13_1-1 -notes_ff-p-6.md"]
    assert (legacy / KITE / "ff-bare-1.md").is_file()


def test_apply_commits_through_engine(legacy, capsys, monkeypatch):
    for key, value in (("GIT_AUTHOR_NAME", "T"), ("GIT_AUTHOR_EMAIL", "t@example.invalid"),
                       ("GIT_COMMITTER_NAME", "T"), ("GIT_COMMITTER_EMAIL", "t@example.invalid"),
                       ("GIT_CONFIG_NOSYSTEM", "1")):
        monkeypatch.setenv(key, value)

    def git(*args):
        return subprocess.run(["git", *args], cwd=legacy, capture_output=True,
                              text=True, check=True).stdout.strip()

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "seed")
    assert main(["--root", str(legacy), "--json", "fireflies", "migrate", "--apply"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["applied"] is True
    assert payload["sync"]["committed"] is True
    assert payload["sync"]["status"] == "no_remote"
    assert git("log", "-1", "--format=%s") == "lexicon: migrate fireflies transcript names"
    assert git("status", "--porcelain") == ""
    assert "content" not in payload["groups"][0]
