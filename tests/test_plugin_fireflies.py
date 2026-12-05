"""Fireflies plugin: mocked GraphQL records, dedupe, emit-only, credentials."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.plugins import fireflies as ff

ACCOUNT = "acct"
API_KEY = "ff-test-key-001"
EMAIL = "owner@example.com"
AREA = "demo"


def _ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)


SUMMARIES = [
    {
        "id": "ff-own-001",
        "title": "Weekly Sync",
        "date": _ms("2026-03-10T09:02:00Z"),
        "organizer_email": EMAIL,
        "duration": 30,
        "transcript_url": "https://example.invalid/t/ff-own-001",
    },
    {
        # Same title + same 15-minute bucket, distinct ID: kept.
        "id": "ff-guest-002",
        "title": "Weekly Sync",
        "date": _ms("2026-03-10T09:06:00Z"),
        "organizer_email": "guest@example.com",
        "duration": 30,
        "transcript_url": "https://example.invalid/t/ff-guest-002",
    },
    {
        # Under 5 minutes: skipped.
        "id": "ff-short-003",
        "title": "Quick Call",
        "date": _ms("2026-03-10T11:00:00Z"),
        "organizer_email": EMAIL,
        "duration": 3,
        "transcript_url": "https://example.invalid/t/ff-short-003",
    },
    {
        "id": "ff-other-004",
        "title": "Design Review",
        "date": _ms("2026-03-10T14:00:00Z"),
        "organizer_email": "guest@example.com",
        "duration": 45,
        "transcript_url": "https://example.invalid/t/ff-other-004",
    },
]

DETAILS = {
    "ff-own-001": {
        "id": "ff-own-001",
        "title": "Weekly Sync",
        "date": _ms("2026-03-10T09:02:00Z"),
        "participants": ["Owner", "Guest"],
        "transcript_url": "https://example.invalid/t/ff-own-001",
        "sentences": [
            {"speaker_name": "Owner", "text": "Let us review the outline."},
            {"speaker_name": "Guest", "text": "The draft looks good."},
        ],
    },
    "ff-guest-002": {
        "id": "ff-guest-002",
        "title": "Weekly Sync",
        "date": _ms("2026-03-10T09:06:00Z"),
        "participants": ["Owner", "Guest"],
        "transcript_url": "https://example.invalid/t/ff-guest-002",
        "sentences": [{"speaker_name": "Guest", "text": "Guest recording."}],
    },
    "ff-other-004": {
        "id": "ff-other-004",
        "title": "Design Review",
        "date": _ms("2026-03-10T14:00:00Z"),
        "participants": ["Guest"],
        "transcript_url": "https://example.invalid/t/ff-other-004",
        "sentences": [
            {"speaker_name": "Guest", "text": "Here is the new layout."},
        ],
    },
}


class _FakeHTTPResponse:
    def __init__(self, payload: dict):
        self._payload = payload
        self.status = 200
        self.reason = "OK"
        self.headers = {"content-type": "application/json"}

    def read(self):
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def graphql(monkeypatch):
    """Serve canned Fireflies responses; record which details were fetched."""
    fetched: list[str] = []

    def fake_urlopen(request, timeout=None):
        assert request.full_url == ff.URL
        assert request.get_header("Authorization") == f"Bearer {API_KEY}"
        assert "Authorization" not in request.headers
        body = json.loads(request.data.decode("utf-8"))
        query = body.get("query", "")
        variables = body.get("variables") or {}
        if "transcripts(" in query:
            return _FakeHTTPResponse({"data": {"transcripts": SUMMARIES}})
        if "transcript(" in query:
            fetched.append(variables.get("id"))
            return _FakeHTTPResponse({"data": {"transcript": DETAILS.get(variables.get("id"))}})
        raise AssertionError(f"unexpected query: {query[:60]}")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return fetched


@pytest.fixture
def creds(monkeypatch, tmp_path):
    """Per-account credentials via env; plugin config dir kept empty."""
    monkeypatch.setenv(f"FIREFLIES_API_KEY_{ACCOUNT}", API_KEY)
    monkeypatch.setenv(f"EMAIL_{ACCOUNT}", EMAIL)
    monkeypatch.setenv(f"AREA_{ACCOUNT}", AREA)
    empty_config = tmp_path / "xdg"
    empty_config.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(empty_config))
    return empty_config


OWN = "2026-03-10_Weekly Sync_ff-own-001.md"
GUEST = "2026-03-10_Weekly Sync_ff-guest-002.md"
OTHER = "2026-03-10_Design Review_ff-other-004.md"


def _note_paths(vault: Path, account: str = ACCOUNT) -> list[Path]:
    base = vault / "Sources" / "Transcripts" / "Fireflies" / account
    if not base.is_dir():
        return []
    return sorted(base.glob("*.md"))


def test_fetch_date_captures_deduped_records(vault, capsys, graphql, creds):
    code = main(
        ["--root", str(vault), "fireflies", "fetch-date", "2026-03-10",
         "--account", ACCOUNT]
    )
    assert code == 0
    assert graphql == ["ff-own-001", "ff-guest-002", "ff-other-004"]

    notes = _note_paths(vault)
    assert sorted(p.name for p in notes) == sorted([OWN, GUEST, OTHER])

    text = (
        vault / f"Sources/Transcripts/Fireflies/{ACCOUNT}/{OWN}"
    ).read_text(encoding="utf-8")
    from lexicon.capture.store import parse_frontmatter

    front = parse_frontmatter(text)
    assert front["kind"] == "transcript"
    assert front["origin"] == "fireflies"
    assert front["stable_id"] == "ff-own-001"
    assert front["title"] == "Weekly Sync"
    assert front["area"] == AREA
    assert front["created"] == "2026-03-10"
    assert "Owner: Let us review the outline." in text
    assert "Guest: The draft looks good." in text


def test_second_run_dedupes_without_rewrite(vault, capsys, graphql, creds):
    first = main(
        ["--root", str(vault), "fireflies", "fetch-date", "2026-03-10",
         "--account", ACCOUNT]
    )
    assert first == 0
    capsys.readouterr()
    before = {
        path.name: path.read_bytes() for path in _note_paths(vault)
    }

    second = main(
        ["--root", str(vault), "fireflies", "fetch-date", "2026-03-10",
         "--account", ACCOUNT]
    )
    assert second == 0
    out = capsys.readouterr().out
    assert f"exists Sources/Transcripts/Fireflies/{ACCOUNT}/{OWN}" in out
    assert f"exists Sources/Transcripts/Fireflies/{ACCOUNT}/{GUEST}" in out
    assert f"exists Sources/Transcripts/Fireflies/{ACCOUNT}/{OTHER}" in out
    assert "created " not in out
    assert {p.name: p.read_bytes() for p in _note_paths(vault)} == before


def test_lexicon_root_honored_without_flag(vault, capsys, graphql, creds, monkeypatch):
    monkeypatch.setenv("LEXICON_ROOT", str(vault))
    code = main(["fireflies", "fetch-date", "2026-03-10", "--account", ACCOUNT])
    assert code == 0
    assert (vault / f"Sources/Transcripts/Fireflies/{ACCOUNT}/{OWN}").is_file()


def test_emit_only_prints_json_lines_and_writes_nothing(
    vault, capsys, graphql, creds
):
    code = main(
        [
            "--root", str(vault), "fireflies", "fetch-date", "2026-03-10",
            "--account", ACCOUNT, "--emit-only",
        ]
    )
    assert code == 0
    out = capsys.readouterr()
    records = [json.loads(line) for line in out.out.splitlines() if line.strip()]
    assert [r["stable_id"] for r in records] == [
        "ff-own-001", "ff-guest-002", "ff-other-004"
    ]
    for record in records:
        assert record["kind"] == "transcript"
        assert record["origin"] == "fireflies"
        assert record["area"] == AREA
        assert record["account"] == ACCOUNT
        assert record["timestamp"].startswith("2026-03-10T")
        assert record["title"]
        assert record["body"].strip()
    assert records[0]["body"] == (
        "Owner: Let us review the outline.\nGuest: The draft looks good."
    )
    assert _note_paths(vault) == []
    assert not (vault / "Sources/Transcripts/fireflies").exists()


def test_fetch_single_transcript(vault, capsys, graphql, creds):
    code = main(
        ["--root", str(vault), "fireflies", "fetch", "ff-own-001",
         "--account", ACCOUNT]
    )
    assert code == 0
    assert graphql == ["ff-own-001"]
    assert (vault / f"Sources/Transcripts/Fireflies/{ACCOUNT}/{OWN}").is_file()

    capsys.readouterr()
    missing = main(
        ["--root", str(vault), "fireflies", "fetch", "ff-nope-999",
         "--account", ACCOUNT]
    )
    assert missing == 1


def test_dedup_keeps_distinct_ids_in_same_bucket_and_skips_short():
    repeated = SUMMARIES + [dict(SUMMARIES[0])]  # same ID listed twice
    chosen, ignored = ff.dedup_transcripts(repeated)
    assert [t["id"] for t in chosen] == ["ff-own-001", "ff-guest-002", "ff-other-004"]
    assert ignored == ["Quick Call (3 min)"]


def test_credentials_from_config_file(tmp_path, capsys, graphql, monkeypatch):
    config_home = tmp_path / "xdg"
    env_file = config_home / "lexicon" / "plugins" / "fireflies.env"
    env_file.parent.mkdir(parents=True)
    env_file.write_text(
        f"FIREFLIES_API_KEY_{ACCOUNT}={API_KEY}\n"
        f"EMAIL_{ACCOUNT}={EMAIL}\n"
        f"AREA_{ACCOUNT}={AREA}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.delenv(f"FIREFLIES_API_KEY_{ACCOUNT}", raising=False)
    monkeypatch.delenv(f"EMAIL_{ACCOUNT}", raising=False)
    monkeypatch.delenv(f"AREA_{ACCOUNT}", raising=False)

    code = main(
        ["fireflies", "fetch-date", "2026-03-10", "--account", ACCOUNT,
         "--emit-only"]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert '"stable_id": "ff-own-001"' in out


def test_credentials_never_read_from_or_written_to_vault(
    vault, capsys, graphql, monkeypatch, tmp_path
):
    (vault / "fireflies.env").write_text(
        f"FIREFLIES_API_KEY_{ACCOUNT}={API_KEY}\nEMAIL_{ACCOUNT}={EMAIL}\n",
        encoding="utf-8",
    )
    empty_config = tmp_path / "xdg"
    empty_config.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(empty_config))
    monkeypatch.delenv(f"FIREFLIES_API_KEY_{ACCOUNT}", raising=False)
    monkeypatch.delenv(f"EMAIL_{ACCOUNT}", raising=False)
    monkeypatch.delenv(f"AREA_{ACCOUNT}", raising=False)

    code = main(
        ["fireflies", "fetch-date", "2026-03-10", "--account", ACCOUNT,
         "--emit-only"]
    )
    assert code == 2
    err = capsys.readouterr().err
    assert "missing_config" in err

    monkeypatch.setenv(f"FIREFLIES_API_KEY_{ACCOUNT}", API_KEY)
    monkeypatch.setenv(f"EMAIL_{ACCOUNT}", EMAIL)
    monkeypatch.setenv(f"AREA_{ACCOUNT}", AREA)
    code = main(
        ["--root", str(vault), "fireflies", "fetch-date", "2026-03-10",
         "--account", ACCOUNT]
    )
    assert code == 0
    for path in vault.rglob("*"):
        if path.is_file() and path.name != "fireflies.env":
            assert API_KEY not in path.read_text(encoding="utf-8", errors="replace")


def test_build_record_sets_account_default_personal():
    record = ff.build_record(DETAILS["ff-own-001"], AREA)
    assert record is not None
    assert record["account"] == "personal"
    kite = ff.build_record(DETAILS["ff-own-001"], AREA, "kite")
    assert kite is not None
    assert kite["account"] == "kite"


def test_fetch_with_account_kite_lands_under_kite(
    vault, capsys, graphql, monkeypatch, tmp_path
):
    monkeypatch.setenv("FIREFLIES_API_KEY_kite", API_KEY)
    monkeypatch.setenv("EMAIL_kite", EMAIL)
    monkeypatch.setenv("AREA_kite", AREA)
    empty_config = tmp_path / "xdg"
    empty_config.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(empty_config))

    code = main(
        ["--root", str(vault), "fireflies", "fetch", "ff-own-001",
         "--account", "kite"]
    )
    assert code == 0
    assert (vault / f"Sources/Transcripts/Fireflies/kite/{OWN}").is_file()
    assert not (vault / "Sources/Transcripts/fireflies").exists()

    capsys.readouterr()
    code = main(
        [
            "--root", str(vault), "fireflies", "fetch", "ff-own-001",
            "--account", "kite", "--emit-only",
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    record = json.loads([line for line in out.splitlines() if line.strip()][0])
    assert record["account"] == "kite"


def test_network_error_becomes_unavailable(capsys, creds, monkeypatch):
    def failing_urlopen(request, timeout=None):
        raise urllib.error.URLError("boom")

    monkeypatch.setattr(urllib.request, "urlopen", failing_urlopen)
    code = main(
        ["fireflies", "fetch-date", "2026-03-10", "--account", ACCOUNT,
         "--emit-only"]
    )
    assert code == 2
    err = capsys.readouterr().err
    assert "error [fireflies_unavailable]" in err


def test_unauthorized_becomes_api_error_with_hint(capsys, creds, monkeypatch):
    body = json.dumps({"errors": [{"message": "bad key"}]}).encode("utf-8")

    def denied_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            ff.URL, 401, "Unauthorized", {"content-type": "application/json"},
            io.BytesIO(body),
        )

    monkeypatch.setattr(urllib.request, "urlopen", denied_urlopen)
    code = main(
        ["fireflies", "fetch-date", "2026-03-10", "--account", ACCOUNT,
         "--emit-only"]
    )
    assert code == 2
    err = capsys.readouterr().err
    assert "error [fireflies_api_error]" in err
    assert f"FIREFLIES_API_KEY_{ACCOUNT}" in err


def test_invalid_date_rejected(vault, capsys, graphql, creds):
    code = main(
        ["--root", str(vault), "fireflies", "fetch-date", "10 March 2026",
         "--account", ACCOUNT, "--emit-only"]
    )
    assert code == 2
    err = capsys.readouterr().err
    assert "invalid_params" in err
    assert _note_paths(vault) == []


@pytest.mark.parametrize("phase", ["list", "detail"])
@pytest.mark.parametrize("exhausted", [False, True])
def test_graphql_throttling_retries_or_fails_loudly(
    phase, exhausted, creds, graphql, monkeypatch, capsys,
):
    delegate = urllib.request.urlopen
    delays = []
    attempts = 0

    def fake_urlopen(request, timeout=None):
        nonlocal attempts
        query = json.loads(request.data)["query"]
        matches = ("transcripts(" if phase == "list" else "transcript(") in query
        if matches and (exhausted or attempts < 2):
            attempts += 1
            return _FakeHTTPResponse({
                "data": None,
                "errors": [{"message": "Rate limited", "extensions": {"code": "too_many_requests"}}],
            })
        return delegate(request, timeout)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(ff.time, "sleep", delays.append)
    code = main(["fireflies", "fetch-date", "2026-03-10", "--account", ACCOUNT, "--emit-only"])
    output = capsys.readouterr()
    assert "not found; skipping" not in output.err
    if exhausted:
        assert attempts == 5
        assert delays == [5, 10, 20, 40]
        assert code == 2
        assert "error [fireflies_rate_limited]" in output.err
        assert output.out == ""
    else:
        assert attempts == 2
        assert delays == [5, 10]
        assert code == 0
        assert [json.loads(line)["stable_id"] for line in output.out.splitlines()] == [
            "ff-own-001", "ff-guest-002", "ff-other-004",
        ]
