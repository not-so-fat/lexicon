"""Fireflies plugin: mocked GraphQL records, dedupe, emit-only, credentials."""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

# Tests never hit the network: stub `requests` before importing the plugin so
# this module also passes where the plugin-only dependency is not installed.
_requests_stub = types.ModuleType("requests")
_requests_stub.exceptions = types.SimpleNamespace(
    RequestException=type("RequestException", (Exception,), {})
)


def _no_network(*args, **kwargs):  # pragma: no cover - replaced by fixtures
    raise AssertionError("network disabled in tests")


_requests_stub.post = _no_network
sys.modules.setdefault("requests", _requests_stub)

PLUGIN = (
    Path(__file__).resolve().parent.parent
    / "plugins"
    / "fireflies"
    / "lexicon_fireflies.py"
)
_spec = importlib.util.spec_from_file_location("lexicon_fireflies", PLUGIN)
ff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ff)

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
        # Same title + same 15-minute bucket: deduped in favour of ff-own-001.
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


class _FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload
        self.ok = True
        self.status_code = 200
        self.reason = "OK"
        self.headers = {"content-type": "application/json"}
        self.text = json.dumps(payload)

    def json(self):
        return self._payload


@pytest.fixture
def graphql(monkeypatch):
    """Serve canned Fireflies responses; record which details were fetched."""
    fetched: list[str] = []

    def fake_post(url, json=None, headers=None):
        assert url == ff.URL
        assert headers["Authorization"] == f"Bearer {API_KEY}"
        query = (json or {}).get("query", "")
        variables = (json or {}).get("variables") or {}
        if "transcripts(" in query:
            return _FakeResponse({"data": {"transcripts": SUMMARIES}})
        if "transcript(" in query:
            fetched.append(variables.get("id"))
            return _FakeResponse({"data": {"transcript": DETAILS.get(variables.get("id"))}})
        raise AssertionError(f"unexpected query: {query[:60]}")

    monkeypatch.setattr(sys.modules["requests"], "post", fake_post)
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


def _note_paths(vault: Path, account: str = ACCOUNT) -> list[Path]:
    base = vault / "Sources" / "Transcripts" / "Fireflies" / account
    if not base.is_dir():
        return []
    return sorted(base.glob("*.md"))


def test_fetch_date_captures_deduped_records(vault, capsys, graphql, creds):
    code = ff.main(
        ["fetch-date", "2026-03-10", "--account", ACCOUNT, "--root", str(vault)]
    )
    assert code == 0
    assert graphql == ["ff-own-001", "ff-other-004"]

    notes = _note_paths(vault)
    assert [p.name for p in notes] == ["ff-other-004.md", "ff-own-001.md"]

    text = (
        vault / f"Sources/Transcripts/Fireflies/{ACCOUNT}/ff-own-001.md"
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
    first = ff.main(
        ["fetch-date", "2026-03-10", "--account", ACCOUNT, "--root", str(vault)]
    )
    assert first == 0
    capsys.readouterr()
    before = {
        path.name: path.read_bytes() for path in _note_paths(vault)
    }

    second = ff.main(
        ["fetch-date", "2026-03-10", "--account", ACCOUNT, "--root", str(vault)]
    )
    assert second == 0
    out = capsys.readouterr().out
    assert f"exists Sources/Transcripts/Fireflies/{ACCOUNT}/ff-own-001.md" in out
    assert f"exists Sources/Transcripts/Fireflies/{ACCOUNT}/ff-other-004.md" in out
    assert "created " not in out
    assert {p.name: p.read_bytes() for p in _note_paths(vault)} == before


def test_lexicon_root_honored_without_flag(vault, capsys, graphql, creds, monkeypatch):
    monkeypatch.setenv("LEXICON_ROOT", str(vault))
    code = ff.main(["fetch-date", "2026-03-10", "--account", ACCOUNT])
    assert code == 0
    assert (
        vault / f"Sources/Transcripts/Fireflies/{ACCOUNT}/ff-own-001.md"
    ).is_file()


def test_emit_only_prints_json_lines_and_writes_nothing(
    vault, capsys, graphql, creds
):
    code = ff.main(
        [
            "fetch-date",
            "2026-03-10",
            "--account",
            ACCOUNT,
            "--emit-only",
            "--root",
            str(vault),
        ]
    )
    assert code == 0
    out = capsys.readouterr()
    records = [json.loads(line) for line in out.out.splitlines() if line.strip()]
    assert [r["stable_id"] for r in records] == ["ff-own-001", "ff-other-004"]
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
    code = ff.main(["fetch", "ff-own-001", "--account", ACCOUNT, "--root", str(vault)])
    assert code == 0
    assert graphql == ["ff-own-001"]
    assert (
        vault / f"Sources/Transcripts/Fireflies/{ACCOUNT}/ff-own-001.md"
    ).is_file()

    capsys.readouterr()
    missing = ff.main(
        ["fetch", "ff-nope-999", "--account", ACCOUNT, "--root", str(vault)]
    )
    assert missing == 1


def test_dedup_prefers_organizer_and_skips_short():
    chosen, ignored = ff.dedup_transcripts(SUMMARIES, EMAIL)
    assert sorted(t["id"] for t in chosen) == ["ff-other-004", "ff-own-001"]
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

    code = ff.main(
        ["fetch-date", "2026-03-10", "--account", ACCOUNT, "--emit-only"]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert '"stable_id": "ff-own-001"' in out


def test_credentials_never_read_from_or_written_to_vault(
    vault, capsys, graphql, monkeypatch, tmp_path
):
    (vault / ".env").write_text(
        f"FIREFLIES_API_KEY_{ACCOUNT}={API_KEY}\nEMAIL_{ACCOUNT}={EMAIL}\n",
        encoding="utf-8",
    )
    empty_config = tmp_path / "xdg"
    empty_config.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(empty_config))
    monkeypatch.delenv(f"FIREFLIES_API_KEY_{ACCOUNT}", raising=False)
    monkeypatch.delenv(f"EMAIL_{ACCOUNT}", raising=False)
    monkeypatch.delenv(f"AREA_{ACCOUNT}", raising=False)

    with pytest.raises(SystemExit) as excinfo:
        ff.main(["fetch-date", "2026-03-10", "--account", ACCOUNT, "--emit-only"])
    assert excinfo.value.code == 1

    monkeypatch.setenv(f"FIREFLIES_API_KEY_{ACCOUNT}", API_KEY)
    monkeypatch.setenv(f"EMAIL_{ACCOUNT}", EMAIL)
    monkeypatch.setenv(f"AREA_{ACCOUNT}", AREA)
    code = ff.main(
        ["fetch-date", "2026-03-10", "--account", ACCOUNT, "--root", str(vault)]
    )
    assert code == 0
    for path in vault.rglob("*"):
        if path.is_file() and path.name != ".env":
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

    code = ff.main(
        ["fetch", "ff-own-001", "--account", "kite", "--root", str(vault)]
    )
    assert code == 0
    assert (vault / "Sources/Transcripts/Fireflies/kite/ff-own-001.md").is_file()
    assert not (vault / "Sources/Transcripts/fireflies").exists()

    capsys.readouterr()
    code = ff.main(
        [
            "fetch", "ff-own-001", "--account", "kite",
            "--emit-only", "--root", str(vault),
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    record = json.loads([line for line in out.splitlines() if line.strip()][0])
    assert record["account"] == "kite"
