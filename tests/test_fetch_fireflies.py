"""``lexicon fetch fireflies``: shared window fetch, per-account raw keys."""

from __future__ import annotations

import json
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.plugins import fireflies as ff

KEYS = {"kite": "ff-kite-key-001", "personal": "ff-personal-key-002"}
DAY = "2026-03-10"


def _ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)


MEETINGS = {
    # Same title inside one 15-minute bucket, distinct IDs: both survive.
    "ff-a-001": ("Kite / Acme sync", "2026-03-10T09:02:00Z"),
    "ff-b-002": ("Kite / Acme sync", "2026-03-10T09:06:00Z"),
}


class _Resp:
    def __init__(self, payload: dict):
        self.status = 200
        self.headers = {"content-type": "application/json"}
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def api(monkeypatch, tmp_path):
    """Mock Fireflies per account key; record list windows and auth."""
    calls: list[dict] = []
    for account, key in KEYS.items():
        monkeypatch.setenv(f"FIREFLIES_API_KEY_{account}", key)
        monkeypatch.delenv(f"EMAIL_{account}", raising=False)
        monkeypatch.delenv(f"AREA_{account}", raising=False)
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))

    def fake_urlopen(request, timeout=None):
        auth = request.get_header("Authorization")
        account = next(a for a, k in KEYS.items() if auth == f"Bearer {k}")
        body = json.loads(request.data.decode("utf-8"))
        variables = body.get("variables") or {}
        if "transcripts(" in body["query"]:
            calls.append({"account": account, "list": variables})
            rows = [
                {"id": mid, "title": title, "date": _ms(ts),
                 "organizer_email": f"{account}@example.invalid", "duration": 30,
                 "transcript_url": ""}
                for mid, (title, ts) in MEETINGS.items()
            ]
            return _Resp({"data": {"transcripts": rows}})
        mid = variables["id"]
        calls.append({"account": account, "detail": mid})
        title, ts = MEETINGS[mid]
        return _Resp({"data": {"transcript": {
            "id": mid, "title": title, "date": _ms(ts), "participants": [],
            "transcript_url": "",
            "sentences": [{"speaker_name": "A", "text": f"{account} {mid}"}],
        }}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return calls


def _notes(vault: Path, account: str) -> list[str]:
    base = vault / "Sources/Transcripts/Fireflies" / account
    return sorted(p.relative_to(base).as_posix() for p in base.rglob("*.md"))


EXPECTED = [
    "2026-03-10_Kite - Acme sync_ff-a-001.md",
    "2026-03-10_Kite - Acme sync_ff-b-002.md",
]


def test_help_documents_account_window_and_credentials(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["fetch", "fireflies", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for needle in ("--account {kite,personal}", "--since DATE", "--day DATE",
                   "FIREFLIES_API_KEY_kite", "FIREFLIES_API_KEY_personal",
                   "last fully successful scan", "--backfill-days N",
                   "default 60",
                   "No organizer email is required"):
        assert needle in " ".join(out.split()) or needle in out


@pytest.mark.parametrize("account", ["kite", "personal"])
def test_day_fetch_per_account_key_keeps_distinct_ids(vault, capsys, api, account):
    code = main(["--root", str(vault), "fetch", "fireflies",
                 "--account", account, "--day", DAY])
    assert code == 0, capsys.readouterr().err
    assert _notes(vault, account) == EXPECTED
    assert {c["account"] for c in api} == {account}
    window = api[0]["list"]
    assert window["fromDate"] == "2026-03-10T00:00:00.000Z"
    assert window["toDate"] == "2026-03-10T23:59:59.999Z"


@pytest.mark.parametrize("account", ["kite", "personal"])
def test_scheduled_and_on_demand_entry_points_share_identity(
    vault, capsys, api, account
):
    first = main(["--root", str(vault), "fireflies", "fetch-date", DAY,
                  "--account", account])
    assert first == 0
    before = {n: (vault / "Sources/Transcripts/Fireflies" / account / n).read_bytes()
              for n in _notes(vault, account)}
    capsys.readouterr()
    second = main(["--root", str(vault), "fetch", "fireflies",
                   "--account", account, "--day", DAY])
    assert second == 0
    out = capsys.readouterr().out
    assert "created " not in out
    for name in EXPECTED:
        assert f"exists Sources/Transcripts/Fireflies/{account}/{name}" in out
    after = {n: (vault / "Sources/Transcripts/Fireflies" / account / n).read_bytes()
             for n in _notes(vault, account)}
    assert after == before


def test_on_demand_first_then_scheduled_is_noop(vault, capsys, api):
    assert main(["--root", str(vault), "fetch", "fireflies",
                 "--account", "kite", "--since", DAY]) == 0
    capsys.readouterr()
    assert main(["--root", str(vault), "fireflies", "fetch-date", DAY,
                 "--account", "kite"]) == 0
    assert "created " not in capsys.readouterr().out
    assert _notes(vault, "kite") == EXPECTED


def test_since_and_default_windows_use_same_key(vault, capsys, api):
    assert main(["--root", str(vault), "fetch", "fireflies",
                 "--account", "kite", "--since", "2026-03-01"]) == 0
    since = api[0]["list"]
    assert since["fromDate"] == "2026-03-01T00:00:00.000Z"
    to = datetime.strptime(since["toDate"], "%Y-%m-%dT%H:%M:%S.%fZ")
    assert to.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc)

    api.clear()
    assert main(["--root", str(vault), "fetch", "fireflies",
                 "--account", "kite"]) == 0
    default = api[0]["list"]
    # NOT-798: no checkpoint yet, so the scheduled scan backfills 60 days
    # instead of starting at the previous UTC midnight.
    start = datetime.strptime(default["fromDate"], "%Y-%m-%dT%H:%M:%S.%fZ")
    end = datetime.strptime(default["toDate"], "%Y-%m-%dT%H:%M:%S.%fZ")
    assert end - start == timedelta(days=60)
    assert {c["account"] for c in api} == {"kite"}


def test_since_and_day_are_exclusive(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["fetch", "fireflies", "--account", "kite",
              "--since", DAY, "--day", DAY])
    assert exc.value.code == 2


def test_missing_key_names_only_the_api_key(vault, capsys, monkeypatch, tmp_path):
    monkeypatch.delenv("FIREFLIES_API_KEY_kite", raising=False)
    monkeypatch.delenv("EMAIL_kite", raising=False)
    xdg = tmp_path / "xdg2"
    xdg.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    code = main(["--root", str(vault), "fetch", "fireflies", "--account", "kite"])
    assert code == 2
    err = capsys.readouterr().err
    assert "FIREFLIES_API_KEY_kite" in err
    assert "EMAIL_kite" not in err


def test_pasted_bearer_prefix_is_stripped(vault, capsys, api, monkeypatch):
    monkeypatch.setenv("FIREFLIES_API_KEY_kite", f"Bearer {KEYS['kite']}")
    assert main(["--root", str(vault), "fetch", "fireflies",
                 "--account", "kite", "--day", DAY]) == 0
    assert _notes(vault, "kite") == EXPECTED


def test_invalid_account_slug_rejected(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["fetch", "fireflies", "--account", "../x"])
    assert exc.value.code == 2

@pytest.mark.parametrize(
    "day, start, end",
    [
        ("2026-03-08", "2026-03-08T08:00:00.000Z", "2026-03-09T06:59:59.999Z"),
        ("2026-11-01", "2026-11-01T07:00:00.000Z", "2026-11-02T07:59:59.999Z"),
    ],
)
def test_day_uses_vault_timezone_across_dst(vault, api, day, start, end):
    marker = vault / ".lexicon.toml"
    marker.write_text('timezone = "America/Los_Angeles"\n' + marker.read_text())
    assert main(["--root", str(vault), "fetch", "fireflies",
                 "--account", "kite", "--day", day, "--emit-only"]) == 0
    assert api[0]["list"]["fromDate"] == start
    assert api[0]["list"]["toDate"] == end


def test_lookup_meeting_starts_requests_dates_only(monkeypatch):
    monkeypatch.setenv("FIREFLIES_API_KEY_kite", KEYS["kite"])

    def run_query(query, config, variables, allow_not_found=False):
        # ID lookups may treat "not found" as an absent date; listings may not.
        assert allow_not_found is True
        assert "sentences" not in query
        assert "id0: transcript(id: $id0) { date }" in query
        assert config["api_key"] == KEYS["kite"]
        assert variables == {"id0": "known", "id1": "missing"}
        return {"id0": {"date": _ms("2026-12-03T02:00:00Z")}, "id1": None}

    monkeypatch.setattr(ff, "run_query", run_query)
    assert ff.lookup_meeting_starts("kite", ["known", "missing"]) == {
        "known": datetime(2026, 12, 3, 2, tzinfo=timezone.utc)
    }


def test_backfill_dedupes_archive_and_empty_fetch_ages_existing_notes(vault, api, monkeypatch):
    from datetime import date

    from lexicon.capture import meeting_archive

    monkeypatch.setattr(meeting_archive, "retention_cutoff", lambda: date(2026, 3, 10))
    args = ["--root", str(vault), "fetch", "fireflies", "--account", "kite", "--day", DAY]
    assert main(args) == 0
    assert _notes(vault, "kite") == EXPECTED
    monkeypatch.setattr(meeting_archive, "retention_cutoff", lambda: date(2026, 3, 11))
    meeting = vault / "Sources/Meetings/personal/2026-03-10 Meeting.md"
    meeting.parent.mkdir(parents=True)
    meeting.write_text("---\ndate: 2026-03-10\n---\nMeeting body.")
    with monkeypatch.context() as mock:
        mock.setattr(ff, "list_between", lambda *_: [])
        assert main(args) == 0
    archived = [f"archive/2026/{name}" for name in EXPECTED]
    assert _notes(vault, "kite") == archived
    assert not meeting.exists()
    assert (meeting.parent / "archive/2026" / meeting.name).exists()
    assert main(args) == 0
    assert _notes(vault, "kite") == archived

    assert main(["--root", str(vault), "fetch", "fireflies", "--account", "personal", "--day", DAY]) == 0
    assert _notes(vault, "personal") == archived


def test_manual_backfill_routes_by_pacific_date_and_dedupes_archive(open_vault, monkeypatch):
    from datetime import date

    from lexicon.capture import capture, meeting_archive

    monkeypatch.setattr(meeting_archive, "retention_cutoff", lambda: date(2026, 10, 5))
    record = {
        "kind": "transcript",
        "origin": "manual",
        "title": "Late meeting",
        "timestamp": "2026-10-05T01:00:00+00:00",
        "stable_id": "manual-late",
        "body": "First export.",
    }
    result = capture(
        open_vault, kind="transcript", origin="manual", account="personal",
        raw=json.dumps(record), dedupe="stable_id",
    )
    assert result["path"] == "Sources/Transcripts/Manual/personal/archive/2026/manual-late.md"
    assert result["created"]

    record.update(body="Second export.", timestamp="2026-10-05T16:00:00+00:00")
    repeat = capture(
        open_vault, kind="transcript", origin="manual", account="personal",
        raw=json.dumps(record), dedupe="stable_id",
    )
    assert repeat["path"] == result["path"]
    assert not repeat["created"]
