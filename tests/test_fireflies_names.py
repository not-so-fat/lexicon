"""Canonical Fireflies names: sanitization, capture identity, and dedupe."""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from lexicon.capture import capture
from lexicon.capture.fireflies_names import (
    MAX_FILENAME_BYTES,
    canonical_filename,
    meeting_date,
    sanitize_title,
)
from lexicon.capture.store import parse_frontmatter
from lexicon.vault import Vault

KITE = "Sources/Transcripts/Fireflies/kite"


def _record(stable_id: str, title: str, ts: str = "2026-03-10T09:00:00Z",
            body: str = "Owner: hello.") -> str:
    return json.dumps(
        {
            "kind": "transcript",
            "origin": "fireflies",
            "stable_id": stable_id,
            "timestamp": ts,
            "title": title,
            "account": "kite",
            "body": body,
        }
    )


def _cap(vault: Path, raw: str) -> dict:
    return capture(Vault(vault), kind="transcript", origin="fireflies", raw=raw)


def _files(vault: Path, rel: str = KITE) -> list[str]:
    base = vault / rel
    return sorted(p.relative_to(base).as_posix() for p in base.rglob("*.md"))


@pytest.mark.parametrize(
    "title,expected",
    [
        ("Weekly Sync", "Weekly_Sync"),
        ("Passport Security", "Passport_Security"),
        ("Kite / Acme sync", "Kite_-_Acme_sync"),
        ("Kite/Acme sync", "Kite-Acme_sync"),
        ("a\\b", "a-b"),
        ('Q1: plan? "go" <now> *|*', "Q1-_plan-_-go-_-now"),
        ("Roadmap #3 [draft] ^x", "Roadmap_-3_-draft-_-x"),
        ("tab\there\nnewline\x00nul", "tab_here_newline-nul"),
        ("  many    spaces  ", "many_spaces"),
        ("  ...  ", "Untitled"),
        ("", "Untitled"),
        ("会議 / レビュー", "会議_-_レビュー"),
    ],
)
def test_sanitize_title(title, expected):
    out = sanitize_title(title)
    assert out == expected
    for bad in '/\\:*?"<>|#[]^ \t\n':
        assert bad not in out


def test_canonical_filename_bounds_bytes_and_keeps_suffix():
    long_title = "長い会議タイトル" * 40
    name = canonical_filename("2026-03-10", long_title, "01JABCDEFGHJKMNPQRSTVWXYZ0")
    assert len(name.encode("utf-8")) <= MAX_FILENAME_BYTES
    assert name.startswith("2026-03-10_長い")
    assert name.endswith("_01JABCDEFGHJKMNPQRSTVWXYZ0.md")
    name.encode("utf-8").decode("utf-8")  # cut on a character boundary


def test_slash_title_creates_flat_file_and_keeps_original_title(vault):
    result = _cap(vault, _record("ff-slash-1", "Kite / Acme: Q1 #2"))
    assert result["created"] is True
    assert result["path"] == f"{KITE}/2026-03-10_Kite_-_Acme-_Q1_-2_ff-slash-1.md"
    assert _files(vault) == ["2026-03-10_Kite_-_Acme-_Q1_-2_ff-slash-1.md"]
    front = parse_frontmatter((vault / result["path"]).read_text(encoding="utf-8"))
    assert front["title"] == "Kite / Acme: Q1 #2"
    assert front["stable_id"] == "ff-slash-1"


def test_meeting_date_accepts_engine_and_legacy_mac_forms():
    assert meeting_date({"created": "2026-11-26"}) == "2026-11-26"
    assert meeting_date({"date": "2026/11/26"}) == "2026-11-26"
    assert meeting_date({"date": "2026-11-26T09:00:00Z"}) == "2026-11-26"
    assert meeting_date({"date": "2026/11-26"}) is None
    assert meeting_date({"date": "soon"}) is None


def test_same_title_same_day_distinct_ids_get_separate_files(vault):
    a = _cap(vault, _record("ff-a", "Standup", "2026-03-10T09:00:00Z"))
    b = _cap(vault, _record("ff-b", "Standup", "2026-03-10T09:05:00Z"))
    assert a["created"] and b["created"]
    assert _files(vault) == [
        "2026-03-10_Standup_ff-a.md",
        "2026-03-10_Standup_ff-b.md",
    ]


def test_repeat_capture_is_noop_even_with_changed_body_or_title(vault):
    first = _cap(vault, _record("ff-r", "Retro"))
    before = (vault / first["path"]).read_bytes()
    again = _cap(vault, _record("ff-r", "Retro"))
    renamed = _cap(vault, _record("ff-r", "Retro (edited)", body="Owner: new."))
    assert again["created"] is False and renamed["created"] is False
    assert again["path"] == renamed["path"] == first["path"]
    assert (vault / first["path"]).read_bytes() == before
    assert _files(vault) == ["2026-03-10_Retro_ff-r.md"]


@pytest.mark.parametrize(
    "legacy",
    [
        "ff-legacy.md",  # engine bare ID
        "ff-legacy.r2.md",  # engine revision copy
        "2026-03-10_Old Title_ff-legacy.md",  # Mac date/title/ID
        "2026-03-10_Kite/Acme_ff-legacy.md",  # nested from a slash
    ],
)
def test_legacy_names_dedupe_by_id_without_frontmatter_id(vault, legacy):
    path = vault / KITE / legacy
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("Legacy body without frontmatter.\n", encoding="utf-8")
    result = _cap(vault, _record("ff-legacy", "New Title"))
    assert result["created"] is False
    assert result["path"] == f"{KITE}/{legacy}"
    assert _files(vault) == [legacy]


def test_legacy_frontmatter_id_dedupes_under_any_name(vault):
    path = vault / KITE / "Whatever name.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '---\nstable_id: "ff-front"\ntitle: "X"\n---\n\nbody\n', encoding="utf-8"
    )
    result = _cap(vault, _record("ff-front", "X"))
    assert result["created"] is False
    assert result["path"] == f"{KITE}/Whatever name.md"


def test_other_id_with_shared_suffix_is_not_a_match(vault):
    other = vault / KITE / "2026-03-10_T_xff-1.md"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text('---\nstable_id: "xff-1"\n---\n\nbody\n', encoding="utf-8")
    result = _cap(vault, _record("ff-1", "T"))
    assert result["created"] is True
    assert result["path"] == f"{KITE}/2026-03-10_T_ff-1.md"


def test_ids_scoped_per_account(vault):
    kite = _cap(vault, _record("ff-shared", "Sync"))
    raw = json.loads(_record("ff-shared", "Sync"))
    raw["account"] = "personal"
    personal = _cap(vault, json.dumps(raw))
    assert kite["created"] and personal["created"]
    assert personal["path"].startswith("Sources/Transcripts/Fireflies/personal/")


def test_concurrent_captures_store_one_file(vault):
    results: list[dict] = []
    errors: list[BaseException] = []

    def worker():
        try:
            results.append(_cap(vault, _record("ff-race", "Race")))
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert sum(1 for r in results if r["created"]) == 1
    assert _files(vault) == ["2026-03-10_Race_ff-race.md"]

@pytest.mark.parametrize("zone, expected", [(None, "2026-12-03"), ("America/Los_Angeles", "2026-12-02")])
def test_capture_uses_vault_calendar(vault, zone, expected):
    if zone:
        marker = vault / ".lexicon.toml"
        marker.write_text(f'timezone = "{zone}"\n' + marker.read_text())
    result = _cap(vault, _record("late", "Evening meeting", "2026-12-03T02:15:00Z"))
    assert result["path"] == f"{KITE}/{expected}_Evening_meeting_late.md"
    front = parse_frontmatter((vault / result["path"]).read_text())
    assert front["created"] == expected
    assert front["started_at"] == "2026-12-03T02:15:00+00:00"
