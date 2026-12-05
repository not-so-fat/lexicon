"""Fireflies name migration on synthetic fixture vaults only."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from lexicon.capture import capture
from lexicon.capture import fireflies_migrate as migrate
from lexicon.cli import main
from lexicon.errors import LexiconError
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
        lines.append(f"title: {json.dumps(title, ensure_ascii=False)}")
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


#: Legacy Mac frontmatter schema (``fireflies_id``, ``date: YYYY/MM/DD``).
MAC_FRONT = """---
title: "{title}"
date: {date}
fireflies_id: {id}
participants:
  - Owner
  - Guest
meeting_link: https://meet.example.invalid/{id}
source: fireflies
---
"""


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
Kept [[2026-03-09_Old: Title_ff-keep-4]] and [[Other note]].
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
    # Mac legacy copy (legacy schema), byte-identical body to ff-dup-2.md.
    _put(vault, f"{KITE}/2026-03-11_Design Review_ff-dup-2.md",
         MAC_FRONT.format(id="ff-dup-2", title="Design Review", date="2026/03/11")
         + "\nA: first take.\n")
    # Slash-created nested path (no frontmatter, Mac legacy).
    _put(vault, f"{KITE}/2026-03-12_Kite/Acme sync_ff-nest-3.md", "A: nested.\n")
    # Top-level legacy spelling: restore the stored punctuation.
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
    assert f"rename   {PERSONAL}/ff-p-6.md -> {PERSONAL}/2026-03-13_1:1 [notes]_ff-p-6.md" in first
    assert f"merge    {KITE}/ff-dup-2.md, {KITE}/ff-dup-2.r2.md -> " in first
    assert "links    Synthesis/links.md (8 link(s))" in first
    assert "2026-03-09_Old: Title_ff-keep-4.md" in first
    assert (
        "summary: redated=0 missing_start=7 renamed=3 flattened=1 merged_groups=1 duplicates_removed=2 "
        "distinct_merged=1 link_files=2 links=9 conflicts=0 ambiguous_links=0"
    ) in first
    assert "Rerun with --apply" in first


def test_apply_renames_flattens_merges_and_repairs_links(legacy, capsys):
    assert main(["--root", str(legacy), "fireflies", "migrate", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "applied through the engine" in out
    assert _files(legacy, KITE) == [
        "2026-03-09_Old: Title_ff-keep-4.md",
        "2026-03-10_Weekly Sync_ff-bare-1.md",
        "2026-03-11_Design Review_ff-dup-2.md",
        "2026-03-12_Kite-Acme sync_ff-nest-3.md",
    ]
    assert not (legacy / KITE / "2026-03-12_Kite").exists()
    assert _files(legacy, PERSONAL) == ["2026-03-13_1:1 [notes]_ff-p-6.md"]
    assert (legacy / "Synthesis/links.md").read_text(encoding="utf-8") == LINKS_AFTER

    merged = (legacy / KITE / "2026-03-11_Design Review_ff-dup-2.md").read_text(
        encoding="utf-8")
    assert "A: second take." in merged  # newest revision is primary
    assert merged.count("A: first take.") == 1  # identical copies collapse
    assert merged.count(migrate.MERGE_MARKER) == 1
    assert "previous:" not in merged
    assert 'stable_id: "ff-dup-2"' in merged
    # Unique metadata from the legacy Mac copy survives consolidation.
    front = merged.split("\n---\n", 1)[0] + "\n"
    assert "participants:\n  - Owner\n  - Guest\n" in front
    assert "meeting_link: https://meet.example.invalid/ff-dup-2\n" in front
    assert "source: fireflies\n" in front
    assert "fireflies_id: ff-dup-2\n" in front
    assert "date: 2026/03/11\n" in front
    assert front.count("title:") == 1  # same value, not duplicated
    assert migrate.MERGE_METADATA_MARKER not in merged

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


def test_ambiguous_bare_link_blocks_its_group(vault, capsys):
    _put(vault, f"{KITE}/ff-amb-1.md", _note("ff-amb-1", "T", "2026-03-10", "a\n"))
    _put(vault, f"{KITE}/ff-ok-2.md", _note("ff-ok-2", "U", "2026-03-10", "b\n"))
    _put(vault, "Notes/ff-amb-1.md", "a different note with the same name\n")
    ref = "[[ff-amb-1]] and [[Sources/Transcripts/Fireflies/kite/ff-amb-1]] [[ff-ok-2]]\n"
    _put(vault, "Notes/ref.md", ref)
    assert main(["--root", str(vault), "fireflies", "migrate"]) == 0
    out = capsys.readouterr().out
    assert (
        f"conflict {KITE}/ff-amb-1.md: ambiguous link(s) [[ff-amb-1]] in Notes/ref.md"
        in out
    )
    assert f"rename   {KITE}/ff-ok-2.md -> {KITE}/2026-03-10_U_ff-ok-2.md" in out
    assert "conflicts=1" in out
    before = _snapshot(vault)
    assert main(["--root", str(vault), "fireflies", "migrate", "--apply"]) == 2
    assert "migration_conflicts" in capsys.readouterr().err
    assert _snapshot(vault) == before

    assert main(["--root", str(vault), "fireflies", "migrate", "--apply",
                 "--skip-conflicts"]) == 0
    capsys.readouterr()
    # The blocked note is not moved, so neither link to it is touched.
    assert (vault / KITE / "ff-amb-1.md").is_file()
    assert (vault / "Notes/ref.md").read_text(encoding="utf-8") == ref.replace(
        "[[ff-ok-2]]", "[[2026-03-10_U_ff-ok-2]]")
    assert _files(vault, KITE) == ["2026-03-10_U_ff-ok-2.md", "ff-amb-1.md"]


def test_ambiguous_partial_path_blocks_both_account_groups(vault):
    suffix = "nested/ff-partial.md"
    note = _note("ff-partial", "Nested", "2026-03-10", "Transcript.\n")
    for account in (KITE, PERSONAL):
        _put(vault, f"{account}/{suffix}", note)
    _put(vault, "Notes/reference.md", "[[nested/ff-partial#Heading|alias]]\n")
    engine_vault = Vault(vault)
    before = _snapshot(vault)

    preview = migrate.plan(engine_vault)
    assert preview["groups"] == []
    assert len(preview["conflicts"]) == 2
    assert all("[[nested/ff-partial]]" in item["reason"] for item in preview["conflicts"])
    assert migrate.apply(engine_vault, skip_conflicts=True)["applied"] is False
    assert _snapshot(vault) == before


def test_migration_does_not_follow_symlinked_account_files(vault):
    other = "Sources/Transcripts/Manual/ff-linked.md"
    text = _note("ff-linked", "Manual", "2026-03-10", "Keep this.\n")
    _put(vault, other, text)
    (vault / KITE).mkdir(parents=True, exist_ok=True)
    link = vault / KITE / "ff-linked.md"
    link.symlink_to(vault / other)

    result = migrate.apply(Vault(vault))
    assert result["applied"] is False
    assert link.is_symlink()
    assert (vault / other).read_text(encoding="utf-8") == text


def test_legacy_mac_slash_date_drives_nested_flatten(vault, capsys):
    # Nested path from a "/" title whose leaf has no date prefix; only the
    # legacy ``date: YYYY/MM/DD`` frontmatter carries the meeting date.
    _put(vault, f"{KITE}/Partner/Kite sync_ff-mac-9.md",
         MAC_FRONT.format(id="ff-mac-9", title="Partner/Kite sync", date="2026/11/26")
         + "\nA: mac body.\n")
    result = migrate.plan(Vault(vault))
    assert result["conflicts"] == []
    (group,) = result["groups"]
    assert group["action"] == "flatten"
    assert group["target"] == f"{KITE}/2026-11-26_Partner-Kite sync_ff-mac-9.md"
    assert main(["--root", str(vault), "fireflies", "migrate", "--apply"]) == 0
    capsys.readouterr()
    assert _files(vault, KITE) == ["2026-11-26_Partner-Kite sync_ff-mac-9.md"]
    assert not (vault / KITE / "Partner").exists()
    raw = json.dumps({"kind": "transcript", "origin": "fireflies",
                      "stable_id": "ff-mac-9", "timestamp": "2026-11-26T09:00:00Z",
                      "title": "Partner/Kite sync", "account": "kite", "body": "x"})
    again = capture(Vault(vault), kind="transcript", origin="fireflies", raw=raw)
    assert again["created"] is False


def test_merge_combines_metadata_from_engine_and_mac_copies(vault):
    # Engine copy (newest revision, primary) and a Mac copy with distinct
    # body, extra fields, and a conflicting participants list.
    _put(vault, f"{KITE}/ff-meta-1.r2.md",
         _note("ff-meta-1", "Passport Security", "2026-11-26", "A: engine.\n",
               revision=2).replace("revision: 2\n",
                                   "revision: 2\nparticipants:\n  - Owner\n"))
    _put(vault, f"{KITE}/2026-11-26_Passport Security_ff-meta-1.md",
         MAC_FRONT.format(id="ff-meta-1", title="Passport Security", date="2026/11/26")
         + "\nA: mac.\n")
    result = migrate.plan(Vault(vault))
    (group,) = result["groups"]
    assert group["target"] == f"{KITE}/2026-11-26_Passport Security_ff-meta-1.md"
    content = group["content"]
    front, body = content.split("\n---\n", 1)
    assert 'stable_id: "ff-meta-1"' in front
    assert "participants:\n  - Owner\n" in front
    assert "meeting_link: https://meet.example.invalid/ff-meta-1" in front
    assert "source: fireflies" in front
    assert "fireflies_id: ff-meta-1" in front
    assert "revision: 2" in front and "captured:" in front
    # Conflicting value cannot share the key: kept verbatim in the body.
    assert (
        f"{migrate.MERGE_METADATA_MARKER} {KITE}/2026-11-26_Passport Security_ff-meta-1.md"
        "\n\n```yaml\nparticipants:\n  - Owner\n  - Guest\n```" in body
    )
    assert "A: engine." in body and "A: mac." in body


def test_write_failure_keeps_every_source(legacy, monkeypatch):
    from lexicon import writes

    real = writes.WriteSession.write_text

    def flaky(self, rel, text):
        if str(rel) == "Synthesis/links.md":
            raise OSError("disk full")
        return real(self, rel, text)

    before = {k: v for k, v in _snapshot(legacy).items() if k.endswith(".md")}
    monkeypatch.setattr(writes.WriteSession, "write_text", flaky)
    with pytest.raises(OSError, match="disk full"):
        migrate.apply(Vault(legacy))
    after = {k: v for k, v in _snapshot(legacy).items() if k.endswith(".md")}
    assert after == before


def test_apply_writes_before_deleting(legacy, monkeypatch):
    from lexicon import writes

    order: list[tuple[str, str]] = []
    real_write, real_delete = writes.WriteSession.write_text, writes.WriteSession.delete
    monkeypatch.setattr(writes.WriteSession, "write_text",
                        lambda self, rel, text: (order.append(("w", rel)),
                                                 real_write(self, rel, text))[1])
    monkeypatch.setattr(writes.WriteSession, "delete",
                        lambda self, rel: (order.append(("d", rel)),
                                           real_delete(self, rel))[1])
    migrate.apply(Vault(legacy))
    kinds = [k for k, _ in order]
    assert "d" in kinds and "w" in kinds
    assert kinds.index("d") > max(i for i, k in enumerate(kinds) if k == "w")


def test_account_filter_limits_scope(legacy, capsys):
    assert main(["--root", str(legacy), "fireflies", "migrate", "--account",
                 "personal", "--apply"]) == 0
    assert _files(legacy, PERSONAL) == ["2026-03-13_1:1 [notes]_ff-p-6.md"]
    assert (legacy / KITE / "ff-bare-1.md").is_file()


@pytest.mark.parametrize("account", ["../Manual", "..", "kite/../../Manual", "Kite", ""])
def test_account_filter_rejects_non_slug_without_touching_vault(vault, capsys, account):
    manual = "Sources/Transcripts/Manual"
    _put(vault, f"{manual}/ff-man-1.md", _note("ff-man-1", "M", "2026-03-10", "m\n"))
    _put(vault, f"{KITE}/ff-k-1.md", _note("ff-k-1", "K", "2026-03-10", "k\n"))
    before = _snapshot(vault)
    with pytest.raises(LexiconError) as err:
        migrate.plan(Vault(vault), [account])
    assert err.value.code == "invalid_account"
    for argv in (["migrate"], ["migrate", "--apply"]):
        code = main(["--root", str(vault), "fireflies", *argv, "--account", account])
        assert code == 2
        assert "invalid_account" in capsys.readouterr().err
    assert _snapshot(vault) == before


def test_account_dirs_skip_symlinks_out_of_fireflies_root(vault, capsys):
    manual = "Sources/Transcripts/Manual"
    _put(vault, f"{manual}/ff-man-1.md", _note("ff-man-1", "M", "2026-03-10", "m\n"))
    (vault / FF).mkdir(parents=True, exist_ok=True)
    (vault / FF / "linked").symlink_to(vault / manual, target_is_directory=True)
    before = _snapshot(vault)
    assert migrate.plan(Vault(vault), ["linked"])["groups"] == []
    assert migrate.plan(Vault(vault))["groups"] == []
    assert main(["--root", str(vault), "fireflies", "migrate", "--apply"]) == 0
    capsys.readouterr()
    assert _snapshot(vault) == before
    assert (vault / manual / "ff-man-1.md").is_file()


def test_whitespace_distinct_bodies_are_both_kept(vault):
    # Two trailing spaces are a Markdown hard line break: not a duplicate.
    _put(vault, f"{KITE}/ff-ws-1.md",
         _note("ff-ws-1", "WS", "2026-03-10", "line one\nline two\n"))
    _put(vault, f"{KITE}/ff-ws-1.r2.md",
         _note("ff-ws-1", "WS", "2026-03-10", "line one  \nline two\n", revision=2))
    # A copy differing only in CRLF line endings is the same text.
    _put(vault, f"{KITE}/ff-ws-1.r3.md",
         _note("ff-ws-1", "WS", "2026-03-10", "line one  \r\nline two\r\n", revision=3))
    (group,) = migrate.plan(Vault(vault))["groups"]
    assert group["distinct_content_from"] == [f"{KITE}/ff-ws-1.md"]
    body = group["content"].split("\n---\n", 1)[1]
    assert "line one  \nline two" in body
    assert f"{migrate.MERGE_MARKER} {KITE}/ff-ws-1.md\n\nline one\nline two\n" in body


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
    assert git("log", "-1", "--format=%s") == "lexicon: archive and migrate meeting notes"
    assert git("status", "--porcelain") == ""
    assert "content" not in payload["groups"][0]

def test_redate_filename_and_metadata_preserving_links(vault):
    marker = vault / ".lexicon.toml"
    marker.write_text('timezone = "America/Los_Angeles"\n' + marker.read_text())
    stale = f"{KITE}/2026-12-03_Original Title_ff-id.md"
    target = f"{KITE}/2026-12-02_Current title_ff-id.md"
    fixed_name = f"{KITE}/2026-12-02_Existing_ff-other.md"
    _put(vault, stale, _note("ff-id", "Current title", "2026-12-03", "Body"))
    _put(vault, fixed_name, _note("ff-other", "Existing", "2026-12-03", "Body"))
    _put(vault, "Synthesis/links.md", f"![[{stale[:-3]}#Agenda|Call]]")
    start = datetime.fromisoformat("2026-12-03T02:00:00Z")

    def dates(account, ids):
        assert account == "kite"
        return dict.fromkeys(ids, start)

    engine = Vault(vault)
    preview = migrate.plan(engine, lookup_dates=dates)
    assert preview["summary"]["redated"] == 2
    assert (vault / stale).exists()
    assert not (vault / target).exists()
    migrate.apply(engine, lookup_dates=dates)
    assert not (vault / stale).exists()
    assert 'created: "2026-12-02"' in (vault / target).read_text()
    assert 'started_at: "2026-12-03T02:00:00+00:00"' in (vault / target).read_text()
    assert 'created: "2026-12-02"' in (vault / fixed_name).read_text()
    assert (vault / "Synthesis/links.md").read_text() == f"![[{target[:-3]}#Agenda|Call]]"
    assert migrate.plan(engine)["groups"] == []


@pytest.mark.parametrize("started_at", [None, 'null', '"2026-12-02"'])
def test_lookup_persists_start_when_local_date_already_correct(vault, started_at):
    marker = vault / ".lexicon.toml"
    marker.write_text('timezone = "America/Los_Angeles"\n' + marker.read_text())
    rel = f"{KITE}/2026-12-02_Already Right_ff-ok.md"
    note = _note("ff-ok", "Already Right", "2026-12-02", "Body")
    if started_at is not None:
        note = note.replace('created: ', f'started_at: {started_at}\ncreated: ', 1)
    _put(vault, rel, note)
    start = datetime.fromisoformat("2026-12-03T02:00:00Z")  # 2026-12-02 Pacific
    calls: list[list[str]] = []

    def dates(account, ids):
        calls.append(list(ids))
        return dict.fromkeys(ids, start)

    engine = Vault(vault)
    preview = migrate.plan(engine, lookup_dates=dates)
    assert [(g["action"], g["target"]) for g in preview["groups"]] == [("update", rel)]
    assert preview["summary"]["redated"] == 0
    migrate.apply(engine, lookup_dates=dates)
    text = (vault / rel).read_text()
    assert 'created: "2026-12-02"' in text
    assert 'started_at: "2026-12-03T02:00:00+00:00"' in text
    assert text.count("started_at:") == 1
    assert calls == [["ff-ok"], ["ff-ok"]]
    # The persisted start makes the next lookup unnecessary and a no-op.
    assert migrate.plan(engine, lookup_dates=dates)["groups"] == []
    assert calls == [["ff-ok"], ["ff-ok"]]

def test_preview_counts_a_missing_date_field(vault):
    rel = f"{KITE}/2026-12-03_Missing Date_ff-id.md"
    note = _note("ff-id", "Missing Date", None, "Body")
    note = note.replace('captured: ', 'started_at: "2026-12-03T02:00:00Z"\ncaptured: ', 1)
    _put(vault, rel, note)

    engine = Vault(vault)
    preview = migrate.plan(engine)
    assert preview["summary"]["redated"] == 1
    assert preview["groups"][0]["redated"] == [rel]
    migrate.apply(engine)
    assert 'date: "2026-12-02"' in (vault / KITE / "2026-12-02_Missing Date_ff-id.md").read_text()
    assert migrate.plan(engine)["groups"] == []


def test_archive_and_repair_separate_meeting_and_transcript_notes(vault, monkeypatch):
    from datetime import date

    from lexicon.capture import meeting_archive

    monkeypatch.setattr(meeting_archive, "retention_cutoff", lambda: date(2026, 10, 5))
    meetings = "Sources/Meetings/kite"
    examples = [
        ("2026-09-01", "Demo flow — Passport seller/buyer walkthrough & Google Summit prep", "ff-demo"),
        ("2026-10-07", "Edwin × Yusuke — Hermes GPT git/sign path, Paperclip glance", "ff-hermes"),
    ]
    for day, title, ident in examples:
        _put(vault, f"{meetings}/{day} {title}.md", _note(ident, title, day, "Meeting analysis"))
        _put(vault, f"{KITE}/{day}_{title}_{ident}.md", _note(ident, title, day, "Raw transcript"))
    old = "Sources/Transcripts/Manual/kite/2025-12-30_Interview.md"
    boundary = "Sources/Transcripts/HiDock/2026-10-05 Recording.md"
    _put(vault, old, _note(
        "manual", "Interview", "2025-12-30", "Meeting recording. [[../../../../links#Section]]"
    ))
    _put(vault, boundary, _note("recording", "Recording", "2026-10-05", "Boundary"))
    _put(vault, "links.md", f"[[2025-12-30_Interview]]\n![[{old}#Topic|alias]]\n[Recording]({old}#Topic)")
    engine = Vault(vault)
    preview = migrate.plan(engine)
    assert preview["summary"]["archived"] == 3
    assert preview["summary"]["flattened"] == 4
    assert preview["summary"]["links"] == 3
    assert not preview["conflicts"]
    assert (vault / old).exists()
    assert not (vault / "Sources/Transcripts/Manual/kite/archive").exists()

    migrate.apply(engine)
    for day, title, ident in examples:
        canonical = f"{day}_{title.replace('/', '-')}_{ident}.md"
        folder = "archive/2026/" if day == "2026-09-01" else ""
        assert "Meeting analysis" in (vault / meetings / folder / canonical).read_text()
        assert "Raw transcript" in (vault / KITE / folder / canonical).read_text()
        assert not (vault / meetings / (day + " " + title.split("/")[0])).exists()
    target = old.replace("/kite/", "/kite/archive/2025/")
    assert (vault / "links.md").read_text() == (
        f"[[2025-12-30_Interview]]\n![[{target}#Topic|alias]]\n[Recording]({target}#Topic)"
    )
    assert (vault / boundary).exists()
    assert "[[../../../../../../links#Section]]" in (vault / target).read_text()
    assert not migrate.plan(engine)["groups"]


def test_two_calendar_month_cutoff_clamps_in_pacific():
    from datetime import date

    from lexicon.capture import meeting_archive

    assert meeting_archive.retention_cutoff(
        datetime.fromisoformat("2026-05-01T06:00:00+00:00")
    ) == date(2026, 2, 28)
    assert meeting_archive.retention_cutoff(
        datetime.fromisoformat("2026-01-05T12:00:00+00:00")
    ) == date(2025, 11, 5)
