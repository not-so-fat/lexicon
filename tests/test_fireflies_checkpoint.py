"""NOT-798: per-account checkpoint, bounded backfill, in-place revisions.

Fixtures mirror the December incident: the 5:00 AM PT timer (13:00 UTC
in PST) failed for days on credentials, the bridge ran fetch without
``--since``, and a transcript that grew from 706 to 1,020 lines kept its
first, UTC-dated copy.
"""

from __future__ import annotations

import argparse
import io
import json
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event

import pytest

from lexicon.capture import capture
from lexicon.capture.store import parse_frontmatter
from lexicon.cli import main
from lexicon.commands import fetch as fetch_cmd
from lexicon.plugins import fireflies as ff
from lexicon.plugins import fireflies_checkpoint as checkpoint
from lexicon.vault import Vault

ACCOUNT = "personal"
KEY = "ff-checkpoint-key-001"
BASE = Path("Sources/Transcripts/Fireflies") / ACCOUNT


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def ms(text: str) -> int:
    return int(utc(text).timestamp() * 1000)


def iso(dt: datetime) -> str:
    return ff.iso_ms(dt)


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


class FakeFireflies:
    """Listing honours the requested window; failures are switchable."""

    def __init__(self):
        self.meetings: dict[str, dict] = {}
        self.lists: list[dict] = []
        # "auth" | "server" (HTTP errors) | "gql_auth" | "gql_server" (HTTP 200
        # with a GraphQL errors payload) | None
        self.fail: str | None = None
        self.fail_detail: set[str] = set()
        self.missing: set[str] = set()  # listed, but the detail is null
        self.list_error_code = "object_not_found"  # for fail="gql_list_not_found"

    def add(self, mid: str, title: str, start: str, lines: int = 3, prefix: str = "Line"):
        self.meetings[mid] = {
            "id": mid, "title": title, "date": ms(start), "duration": 60,
            "participants": [], "transcript_url": "",
            "sentences": [
                {"speaker_name": "A", "text": f"{prefix} {i}.",
                 "start_time": float(i), "end_time": float(i) + 0.9}
                for i in range(lines)
            ],
        }

    def __call__(self, request, timeout=None):
        if self.fail == "auth":
            raise urllib.error.HTTPError(
                ff.URL, 401, "Unauthorized", {}, io.BytesIO(b'{"errors": ["bad key"]}')
            )
        if self.fail == "server":
            raise urllib.error.HTTPError(
                ff.URL, 500, "Server Error", {}, io.BytesIO(b"oops")
            )
        if self.fail == "gql_server":
            return _Resp({"data": None, "errors": [
                {"message": "Internal error", "extensions": {"code": "internal_server_error"}}]})
        if self.fail == "gql_auth":
            return _Resp({"data": None, "errors": [
                {"message": "Invalid API key", "extensions": {"code": "invalid_api_key"}}]})
        assert request.get_header("Authorization") == f"Bearer {KEY}"
        body = json.loads(request.data.decode("utf-8"))
        variables = body.get("variables") or {}
        if "transcripts(" in body["query"]:
            self.lists.append(variables)
            if self.fail == "gql_list_not_found":
                # HTTP 200 whose listing carries a "not found" GraphQL error:
                # the interval was never listed and must not count as empty.
                return _Resp({"data": None, "errors": [
                    {"message": "Not found", "extensions": {"code": self.list_error_code}}]})
            lo, hi = ms(variables["fromDate"]), ms(variables["toDate"])
            rows = [
                {k: m[k] for k in ("id", "title", "date", "duration", "transcript_url")}
                for m in self.meetings.values() if lo <= m["date"] <= hi
            ]
            return _Resp({"data": {"transcripts": rows[variables["skip"]:][:50]}})
        mid = variables["id"]
        if mid in self.fail_detail:
            raise urllib.error.HTTPError(ff.URL, 502, "Bad Gateway", {}, io.BytesIO(b""))
        if mid in self.missing:
            return _Resp({"data": {"transcript": None}, "errors": [
                {"message": "Transcript not found", "extensions": {"code": "object_not_found"}}]})
        return _Resp({"data": {"transcript": self.meetings.get(mid)}})


@pytest.fixture
def api(monkeypatch, tmp_path):
    monkeypatch.setenv(f"FIREFLIES_API_KEY_{ACCOUNT}", KEY)
    monkeypatch.delenv(f"AREA_{ACCOUNT}", raising=False)
    monkeypatch.delenv(f"PROJECT_{ACCOUNT}", raising=False)
    monkeypatch.delenv(checkpoint.BACKFILL_ENV, raising=False)
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    fake = FakeFireflies()
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return fake


@pytest.fixture
def clock(monkeypatch):
    state = {"now": utc("2026-12-01T13:00:00Z")}
    monkeypatch.setattr(fetch_cmd, "_now", lambda: state["now"])
    return state


def run(vault: Path, *extra: str) -> int:
    return main(["--root", str(vault), "fetch", "fireflies", "--account", ACCOUNT, *extra])


def state(vault: Path) -> dict:
    return checkpoint.load(Vault(vault), ACCOUNT)


def notes(vault: Path) -> list[str]:
    base = vault / BASE
    return sorted(p.relative_to(base).as_posix() for p in base.rglob("*.md")) if base.is_dir() else []


# --- R2: first enablement backfill -------------------------------------------


def test_first_enablement_backfills_default_60_days(vault, api, clock, capsys):
    api.add("ff-old", "Old sync", "2026-10-05T18:00:00Z")   # 57 days back: inside
    api.add("ff-older", "Older", "2026-09-20T18:00:00Z")    # 72 days back: outside
    assert run(vault) == 0
    window = api.lists[0]
    assert window["fromDate"] == iso(clock["now"] - timedelta(days=60))
    assert window["toDate"] == iso(clock["now"])
    assert notes(vault) == ["2026-10-05_Old sync_ff-old.md"]
    saved = state(vault)
    assert saved["checkpoint"] == iso(clock["now"])
    outcome = saved["last_outcome"]
    assert (outcome["mode"], outcome["reason"], outcome["status"]) == (
        "backfill", "first_enablement", "ok")
    assert outcome["advanced"] and outcome["checkpoint_before"] is None
    assert "reason=first_enablement" in capsys.readouterr().out


@pytest.mark.parametrize("how", ["flag", "env"])
def test_custom_backfill_bound(vault, api, clock, monkeypatch, how):
    if how == "flag":
        assert run(vault, "--backfill-days", "14") == 0
    else:
        monkeypatch.setenv(checkpoint.BACKFILL_ENV, "14")
        assert run(vault) == 0
    assert api.lists[0]["fromDate"] == iso(clock["now"] - timedelta(days=14))
    assert state(vault)["last_outcome"]["mode"] == "backfill"


def test_backfill_days_rejects_explicit_windows_and_bad_values(vault, api, clock, monkeypatch):
    assert run(vault, "--day", "2026-11-30", "--backfill-days", "5") == 2
    assert run(vault, "--backfill-days", "0") == 2
    monkeypatch.setenv(checkpoint.BACKFILL_ENV, "lots")
    assert run(vault) == 2
    assert api.lists == []


# --- R1: incremental scans, overlap, restarts ---------------------------------


def test_incremental_scan_resumes_from_checkpoint_with_overlap(vault, api, clock):
    assert run(vault) == 0
    first = clock["now"]
    clock["now"] = first + timedelta(days=1)
    api.lists.clear()
    # A fresh invocation (process restart) reads the stored checkpoint.
    assert run(vault) == 0
    assert api.lists[0]["fromDate"] == iso(first - timedelta(hours=48))
    assert api.lists[0]["toDate"] == iso(clock["now"])
    saved = state(vault)
    assert saved["checkpoint"] == iso(clock["now"])
    assert saved["last_outcome"]["mode"] == "incremental"
    assert saved["last_outcome"]["checkpoint_before"] == iso(first)


def test_explicit_windows_never_touch_the_checkpoint(vault, api, clock):
    assert run(vault) == 0
    before = state(vault)
    assert run(vault, "--day", "2026-11-30") == 0
    assert run(vault, "--since", "2026-11-20") == 0
    assert run(vault, "--emit-only") == 0
    assert state(vault) == before


def test_crash_mid_capture_keeps_checkpoint(vault, api, clock, monkeypatch):
    assert run(vault) == 0
    saved = state(vault)
    clock["now"] += timedelta(days=1)
    api.add("ff-x", "Crash", "2026-12-02T01:00:00Z")

    def boom(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(ff, "engine_capture", boom)
    with pytest.raises(KeyboardInterrupt):
        run(vault)
    assert state(vault) == saved


def test_missed_timer_days_leave_no_gap(vault, api, clock):
    assert run(vault) == 0
    first = clock["now"]
    # The timer does not fire for three days; meetings keep happening.
    for day in range(1, 4):
        api.add(f"ff-gap-{day}", f"Gap {day}", iso(first + timedelta(days=day, hours=-6)))
    clock["now"] = first + timedelta(days=4)
    assert run(vault) == 0
    assert api.lists[-1]["fromDate"] == iso(first - timedelta(hours=48))
    assert len(notes(vault)) == 3


# --- R5: five-day outage --------------------------------------------------------


def test_five_day_outage_preserves_checkpoint_until_catch_up(vault, api, clock):
    assert run(vault) == 0
    original = state(vault)["checkpoint"]
    start = clock["now"]
    for day in range(1, 6):
        api.add(f"ff-out-{day}", f"Outage {day}", iso(start + timedelta(days=day, hours=-4)))
        clock["now"] = start + timedelta(days=day)
        api.fail = "server" if day % 2 else None
        api.fail_detail = set() if day % 2 else {f"ff-out-{day}"}
        assert run(vault) != 0
        saved = state(vault)
        assert saved["checkpoint"] == original
        assert saved["consecutive_failures"] == day
        assert saved["last_outcome"]["status"] == "failed"
        assert saved["last_outcome"]["advanced"] is False
        assert saved["credential_failure"] is False
    # Day 2's listing succeeded but one detail failed: that is a failure too.
    api.fail, api.fail_detail = None, set()
    clock["now"] = start + timedelta(days=6)
    api.lists.clear()
    assert run(vault) == 0
    assert api.lists[0]["fromDate"] == iso(utc(original) - timedelta(hours=48))
    assert notes(vault) == sorted(
        f"{(start + timedelta(days=d, hours=-4)).astimezone(ff.PACIFIC).date()}"
        f"_Outage {d}_ff-out-{d}.md" for d in range(1, 6)
    )
    saved = state(vault)
    assert saved["checkpoint"] == iso(clock["now"])
    assert saved["consecutive_failures"] == 0


def test_partial_capture_failure_is_visible_and_not_advanced(vault, api, clock, capsys):
    assert run(vault) == 0
    original = state(vault)["checkpoint"]
    clock["now"] += timedelta(days=1)
    api.add("ff-ok", "Fine", "2026-12-02T01:00:00Z")
    api.add("ff-gone", "Gone", "2026-12-02T02:00:00Z")
    api.missing = {"ff-gone"}
    assert run(vault) == 1
    out = capsys.readouterr().out
    assert "status=failed" in out and "missing_details=1" in out
    assert state(vault)["checkpoint"] == original


def test_empty_transcript_advances_with_pending_and_retries_outside_overlap(
    vault, api, clock, capsys,
):
    assert run(vault) == 0
    first = clock["now"]
    # Listed, but Fireflies has not produced sentences yet: saved as pending,
    # checkpoint still advances.
    api.add("ff-pending", "Pending", iso(first + timedelta(hours=2)), lines=0)
    clock["now"] = first + timedelta(days=1)
    assert run(vault) == 0
    out = capsys.readouterr().out
    assert "status=ok" in out and "empty_transcripts=1" in out
    assert "pending_empty=1" in out
    saved = state(vault)
    assert saved["checkpoint"] == iso(clock["now"])
    assert saved["pending_empty"] == ["ff-pending"]
    assert saved["last_outcome"]["status"] == "ok"
    assert saved["last_outcome"]["pending_empty"] == 1
    assert saved["last_outcome"]["advanced"] is True
    assert notes(vault) == []
    # Still empty days later: still pending, still advancing.
    clock["now"] = first + timedelta(days=5)
    api.lists.clear()
    assert run(vault) == 0
    assert state(vault)["pending_empty"] == ["ff-pending"]
    assert state(vault)["checkpoint"] == iso(clock["now"])
    assert notes(vault) == []
    # Body arrives well past the 48 h overlap: retried by ID, captured once,
    # cleared.
    api.add("ff-pending", "Pending", iso(first + timedelta(hours=2)), lines=5)
    clock["now"] = first + timedelta(days=9)
    api.lists.clear()
    assert run(vault) == 0
    out = capsys.readouterr().out
    assert "pending_empty=0" in out
    assert [n for n in notes(vault) if "ff-pending" in n]
    assert len([n for n in notes(vault) if "ff-pending" in n]) == 1
    saved = state(vault)
    assert saved["pending_empty"] == []
    assert saved["checkpoint"] == iso(clock["now"])
    assert saved["last_outcome"]["pending_captured"] == 1
    # The retry happened outside the listing window.
    window_start = utc(api.lists[0]["fromDate"])
    assert window_start > utc(iso(first + timedelta(hours=2)))
    # Next run is a no-op: still cleared, no duplicate.
    clock["now"] += timedelta(days=1)
    assert run(vault) == 0
    assert state(vault)["pending_empty"] == []
    assert len([n for n in notes(vault) if "ff-pending" in n]) == 1


def test_empty_alongside_many_exists_succeeds_and_records_pending(
    vault, api, clock, capsys,
):
    """VPS journal shape: 137 chosen, 136 already present, one empty."""
    assert run(vault) == 0
    first = clock["now"]
    for i in range(136):
        api.add(f"ff-many-{i:03d}", f"Many {i}",
                iso(first + timedelta(hours=2, minutes=i)), lines=3)
    clock["now"] = first + timedelta(days=1)
    assert run(vault) == 0
    assert len(notes(vault)) == 136
    capsys.readouterr()
    api.add("ff-empty-136", "Empty one",
            iso(first + timedelta(days=1, hours=2)), lines=0)
    clock["now"] = first + timedelta(days=2)
    assert run(vault) == 0
    out = capsys.readouterr().out
    assert "status=ok" in out
    assert "empty_transcripts=1" in out and "pending_empty=1" in out
    saved = state(vault)
    assert saved["pending_empty"] == ["ff-empty-136"]
    assert saved["checkpoint"] == iso(clock["now"])
    assert saved["last_outcome"]["exists"] == 136
    assert len(notes(vault)) == 136
    # Body arrives: next run captures it exactly once and clears it.
    api.add("ff-empty-136", "Empty one",
            iso(first + timedelta(days=1, hours=2)), lines=4)
    clock["now"] = first + timedelta(days=3)
    assert run(vault) == 0
    assert len(notes(vault)) == 137
    assert len([n for n in notes(vault) if "ff-empty-136" in n]) == 1
    assert state(vault)["pending_empty"] == []


def test_pending_in_window_is_fetched_once(vault, api, clock, monkeypatch):
    assert run(vault) == 0
    first = clock["now"]
    api.add("ff-once", "Once", iso(first + timedelta(hours=2)), lines=0)
    clock["now"] = first + timedelta(days=1)
    assert run(vault) == 0
    assert state(vault)["pending_empty"] == ["ff-once"]
    api.add("ff-once", "Once", iso(first + timedelta(hours=2)), lines=5)
    calls: list[str] = []
    real_detail = ff.fetch_detail

    def counting_detail(mid: str, config: dict):
        calls.append(mid)
        return real_detail(mid, config)

    monkeypatch.setattr(ff, "fetch_detail", counting_detail)
    # Still inside the 48 h overlap: listed in the window and pending.
    clock["now"] = first + timedelta(days=1, hours=12)
    assert run(vault) == 0
    assert calls.count("ff-once") == 1
    assert state(vault)["pending_empty"] == []
    assert len([n for n in notes(vault) if "ff-once" in n]) == 1


def test_pending_retry_missing_detail_still_fails(vault, api, clock):
    assert run(vault) == 0
    first = clock["now"]
    api.add("ff-vanish", "Vanish", iso(first + timedelta(hours=2)), lines=0)
    clock["now"] = first + timedelta(days=1)
    assert run(vault) == 0
    assert state(vault)["pending_empty"] == ["ff-vanish"]
    # Advance past the overlap with the ID still empty.
    clock["now"] = first + timedelta(days=5)
    assert run(vault) == 0
    assert state(vault)["pending_empty"] == ["ff-vanish"]
    before = state(vault)["checkpoint"]
    # The pending transcript disappears from the API outside the overlap.
    api.missing = {"ff-vanish"}
    clock["now"] = first + timedelta(days=9)
    api.lists.clear()
    assert run(vault) == 1
    saved = state(vault)
    assert saved["checkpoint"] == before
    assert saved["pending_empty"] == ["ff-vanish"]
    assert saved["last_outcome"]["status"] == "failed"
    assert saved["last_outcome"]["missing_details"] == 1
    window_start = utc(api.lists[0]["fromDate"])
    assert window_start > utc(iso(first + timedelta(hours=2)))


def test_pending_capture_failure_keeps_pending(vault, api, clock, monkeypatch):
    assert run(vault) == 0
    first = clock["now"]
    api.add("ff-write", "Write", iso(first + timedelta(hours=2)), lines=0)
    clock["now"] = first + timedelta(days=1)
    assert run(vault) == 0
    assert state(vault)["pending_empty"] == ["ff-write"]
    before = state(vault)["checkpoint"]
    api.add("ff-write", "Write", iso(first + timedelta(hours=2)), lines=5)
    real_capture = ff._capture_one

    def capture_with_sync_error(record, target_vault):
        result, output = real_capture(record, target_vault)
        assert result is not None
        return {**result, "sync": {"status": "error"}}, output

    monkeypatch.setattr(ff, "_capture_one", capture_with_sync_error)
    clock["now"] = first + timedelta(days=2)
    assert run(vault) == 1
    saved = state(vault)
    assert saved["checkpoint"] == before
    assert saved["pending_empty"] == ["ff-write"]
    assert saved["last_outcome"]["capture_failures"] == 1
    monkeypatch.setattr(ff, "_capture_one", real_capture)
    assert run(vault) == 0
    assert state(vault)["pending_empty"] == []
    assert len([n for n in notes(vault) if "ff-write" in n]) == 1


def test_credential_failure_preserves_pending(vault, api, clock, monkeypatch):
    assert run(vault) == 0
    first = clock["now"]
    api.add("ff-cred", "Cred", iso(first + timedelta(hours=2)), lines=0)
    clock["now"] = first + timedelta(days=1)
    assert run(vault) == 0
    assert state(vault)["pending_empty"] == ["ff-cred"]
    before = state(vault)["checkpoint"]
    monkeypatch.delenv(f"FIREFLIES_API_KEY_{ACCOUNT}")
    clock["now"] = first + timedelta(days=2)
    assert run(vault) == 2
    saved = state(vault)
    assert saved["checkpoint"] == before
    assert saved["pending_empty"] == ["ff-cred"]
    assert saved["credential_failure"] is True


def test_corrupt_pending_list_fails_loudly(vault, api, clock):
    assert run(vault) == 0
    path = checkpoint.state_path(Vault(vault), ACCOUNT)
    data = json.loads(path.read_text(encoding="utf-8"))
    data[checkpoint.PENDING_KEY] = ["ok-id", 123]
    path.write_text(json.dumps(data), encoding="utf-8")
    clock["now"] += timedelta(days=1)
    api.lists.clear()
    assert run(vault) == 2
    assert api.lists == []


def test_pending_save_failure_fails(vault, api, clock, monkeypatch):
    assert run(vault) == 0
    first = clock["now"]
    api.add("ff-save", "Save", iso(first + timedelta(hours=2)), lines=0)
    clock["now"] = first + timedelta(days=1)
    before = state(vault)

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(checkpoint, "save", boom)
    with pytest.raises(OSError):
        run(vault)
    assert state(vault) == before


def test_explicit_windows_leave_pending_untouched(vault, api, clock, capsys):
    assert run(vault) == 0
    first = clock["now"]
    api.add("ff-manual", "Manual", iso(first + timedelta(hours=2)), lines=0)
    clock["now"] = first + timedelta(days=1)
    assert run(vault) == 0
    assert state(vault)["pending_empty"] == ["ff-manual"]
    before = state(vault)
    api.add("ff-manual", "Manual", iso(first + timedelta(hours=2)), lines=5)
    # On-demand capture writes the note but never reads or clears pending.
    assert run(vault, "--day", "2026-12-01") == 0
    capsys.readouterr()
    assert state(vault) == before
    assert [n for n in notes(vault) if "ff-manual" in n]
    # The next scheduled run sees the note already exists and clears pending.
    assert run(vault) == 0
    assert state(vault)["pending_empty"] == []
    assert len([n for n in notes(vault) if "ff-manual" in n]) == 1


def test_status_reports_pending_empty(vault, api, clock, capsys):
    assert run(vault) == 0
    first = clock["now"]
    api.add("ff-status", "Status", iso(first + timedelta(hours=2)), lines=0)
    clock["now"] = first + timedelta(days=1)
    assert run(vault) == 0
    capsys.readouterr()
    assert main(["--root", str(vault), "fireflies", "status",
                 "--account", ACCOUNT]) == 0
    out = capsys.readouterr().out
    assert "pending_empty: 1 (ff-status)" in out
    assert "pending_empty=1" in out
    capsys.readouterr()
    assert main(["--root", str(vault), "--json", "fireflies", "status",
                 "--account", ACCOUNT]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pending_empty"] == ["ff-status"]


def test_nonzero_fetch_exit_never_advances_checkpoint(vault, api, clock, monkeypatch, capsys):
    assert run(vault) == 0
    original = state(vault)["checkpoint"]
    clock["now"] += timedelta(days=1)
    api.add("ff-ok", "Fine", "2026-12-02T01:00:00Z")
    real_apply = ff.fireflies_migrate.apply

    def conflicted(*args, **kwargs):
        result = real_apply(*args, **kwargs)
        return {**result, "conflicts": [{"id": "ff-ok"}]}

    monkeypatch.setattr(ff.fireflies_migrate, "apply", conflicted)
    monkeypatch.setattr(ff.fireflies_migrate, "render", lambda result: "conflict")
    capsys.readouterr()
    assert main(["--json", "--root", str(vault), "fetch", "fireflies",
                 "--account", ACCOUNT]) == 1
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["ok"] is False
    assert payload["outcome"]["status"] == "failed"
    assert payload["outcome"]["error"]["code"] == "fetch_failed"
    saved = state(vault)
    assert saved["checkpoint"] == original
    assert saved["last_outcome"]["status"] == "failed"
    assert saved["last_outcome"]["advanced"] is False


@pytest.mark.parametrize("sync_status", ["conflict", "error"])
def test_capture_sync_failure_keeps_checkpoint(vault, api, clock, monkeypatch, sync_status):
    assert run(vault) == 0
    original = state(vault)["checkpoint"]
    first = clock["now"]
    api.add("ff-sync", "Pending sync", iso(first + timedelta(hours=2)))
    clock["now"] = first + timedelta(days=1)
    real_capture = ff._capture_one

    def capture_with_sync_error(record, target_vault):
        result, output = real_capture(record, target_vault)
        assert result is not None
        return {**result, "sync": {"status": sync_status}}, output

    monkeypatch.setattr(ff, "_capture_one", capture_with_sync_error)
    assert run(vault) == 1
    saved = state(vault)
    assert saved["checkpoint"] == original
    assert saved["last_outcome"]["status"] == "failed"
    assert saved["last_outcome"]["capture_failures"] == 1
    assert saved["last_outcome"]["advanced"] is False
    assert len(notes(vault)) == 1

    monkeypatch.setattr(ff, "_capture_one", real_capture)
    assert run(vault) == 0
    assert state(vault)["checkpoint"] == iso(clock["now"])
    assert len(notes(vault)) == 1


@pytest.mark.parametrize("mode, credential", [("gql_server", False), ("gql_auth", True)])
def test_graphql_errors_with_http_200_keep_checkpoint(vault, api, clock, mode, credential):
    assert run(vault) == 0
    original = state(vault)["checkpoint"]
    clock["now"] += timedelta(days=1)
    api.fail = mode
    assert run(vault) == 2
    saved = state(vault)
    assert saved["checkpoint"] == original
    assert saved["last_outcome"]["status"] == "failed"
    assert saved["last_outcome"]["error"]["code"] == "fireflies_api_error"
    assert saved["credential_failure"] is credential


@pytest.mark.parametrize("code", ["object_not_found", "not_found"])
def test_listing_not_found_graphql_error_keeps_checkpoint(vault, api, clock, capsys, code):
    """A not-found error is only benign for a transcript-ID lookup.

    On a scheduled scan's listing it means the interval was never listed, so
    the run fails and the stored checkpoint stays put until a later scan
    actually lists the interval.
    """
    assert run(vault) == 0
    original = state(vault)["checkpoint"]
    first = clock["now"]
    api.add("ff-hidden", "Hidden", iso(first + timedelta(hours=3)))
    clock["now"] = first + timedelta(days=1)
    api.fail, api.list_error_code = "gql_list_not_found", code
    api.lists.clear()
    capsys.readouterr()
    assert run(vault) == 2
    assert api.lists, "the scheduled scan must have attempted the listing"
    saved = state(vault)
    assert saved["checkpoint"] == original
    assert saved["last_outcome"]["status"] == "failed"
    assert saved["last_outcome"]["advanced"] is False
    assert saved["last_outcome"]["error"]["code"] == "fireflies_api_error"
    assert notes(vault) == []
    # Next scan lists successfully from the preserved checkpoint.
    api.fail = None
    clock["now"] = first + timedelta(days=2)
    api.lists.clear()
    assert run(vault) == 0
    assert api.lists[0]["fromDate"] == iso(utc(original) - timedelta(hours=48))
    assert notes(vault) == [
        f"{(first + timedelta(hours=3)).astimezone(ff.PACIFIC).date()}_Hidden_ff-hidden.md"]
    assert state(vault)["checkpoint"] == iso(clock["now"])


def test_not_found_is_tolerated_only_for_detail_lookups(api):
    config = ff.get_config(ACCOUNT)
    query = "query GetTranscripts { transcripts(limit: 1) { id } }"
    api.fail = "gql_list_not_found"
    with pytest.raises(ff.LexiconError) as excinfo:
        ff.run_query(query, config, {"fromDate": iso(utc("2026-12-01T00:00:00Z")),
                                     "toDate": iso(utc("2026-12-02T00:00:00Z")),
                                     "limit": 50, "skip": 0})
    assert excinfo.value.code == "fireflies_api_error"
    with pytest.raises(ff.LexiconError):
        ff.list_between(utc("2026-12-01T00:00:00Z"), utc("2026-12-02T00:00:00Z"), config)
    api.fail = None
    api.missing = {"ff-gone"}
    assert ff.fetch_detail("ff-gone", config) is None


# --- R5: credential-missing runs and recovery -------------------------------------


def test_credential_missing_runs_then_recovery_backfills(vault, api, clock, monkeypatch, capsys):
    assert run(vault) == 0
    original = state(vault)["checkpoint"]
    start = clock["now"]
    api.lists.clear()
    monkeypatch.delenv(f"FIREFLIES_API_KEY_{ACCOUNT}")
    for day in (1, 2):
        clock["now"] = start + timedelta(days=day)
        assert run(vault) == 2
        assert "FIREFLIES_API_KEY_personal" in capsys.readouterr().err
        saved = state(vault)
        assert saved["checkpoint"] == original
        assert saved["credential_failure"] is True
        assert saved["last_outcome"]["credential_error"] is True
        assert saved["last_outcome"]["error"]["code"] == "missing_config"
    assert api.lists == []
    monkeypatch.setenv(f"FIREFLIES_API_KEY_{ACCOUNT}", KEY)
    clock["now"] = start + timedelta(days=3)
    assert run(vault) == 0
    outcome = state(vault)["last_outcome"]
    assert (outcome["mode"], outcome["reason"]) == ("backfill", "credential_recovery")
    # The 60-day bound reaches further back than the 3-day-old checkpoint.
    assert api.lists[0]["fromDate"] == iso(clock["now"] - timedelta(days=60))
    assert state(vault)["credential_failure"] is False
    clock["now"] += timedelta(days=1)
    assert run(vault) == 0
    assert state(vault)["last_outcome"]["mode"] == "incremental"


def test_rejected_key_is_a_credential_failure(vault, api, clock):
    assert run(vault) == 0
    api.fail = "auth"
    clock["now"] += timedelta(days=1)
    assert run(vault) == 2
    assert state(vault)["credential_failure"] is True
    assert state(vault)["last_outcome"]["error"]["code"] == "fireflies_api_error"


def test_recovery_after_long_outage_covers_older_checkpoint(vault, api, clock, monkeypatch):
    assert run(vault) == 0
    original = utc(state(vault)["checkpoint"])
    monkeypatch.delenv(f"FIREFLIES_API_KEY_{ACCOUNT}")
    clock["now"] = original + timedelta(days=1)
    assert run(vault) == 2
    # Credentials come back 90 days later: the backfill bound (60 days)
    # must not truncate catch-up from the older checkpoint.
    api.add("ff-day75", "Mid outage", iso(original + timedelta(days=15)))
    monkeypatch.setenv(f"FIREFLIES_API_KEY_{ACCOUNT}", KEY)
    clock["now"] = original + timedelta(days=90)
    assert run(vault) == 0
    assert api.lists[-1]["fromDate"] == iso(original - timedelta(hours=48))
    assert any("ff-day75" in n for n in notes(vault))


# --- R5: PT/UTC boundary and the default-window regression ------------------------


def test_default_utc_midnight_window_is_gone():
    assert not hasattr(ff, "default_window")


def test_pt_utc_boundary_no_longer_set_by_previous_utc_midnight(vault, api, clock):
    # Dec 7, 5:00 AM PST timer succeeds; Dec 8 timer fails; Dec 9 runs.
    clock["now"] = utc("2026-12-07T13:00:00Z")
    assert run(vault) == 0
    api.fail = "server"
    clock["now"] = utc("2026-12-08T13:00:00Z")
    assert run(vault) != 0
    api.fail = None
    # 3:30 PM PST Dec 7 = 23:30 UTC Dec 7: before the old "previous UTC day
    # 00:00" start (Dec 8 00:00 UTC) of a Dec 9 run.
    api.add("ff-afternoon", "Afternoon", "2026-12-07T23:30:00Z")
    # 9:25 PM PST Dec 8 = 05:25 UTC Dec 9.
    api.add("ff-evening", "Evening", "2026-12-09T05:25:00Z")
    clock["now"] = utc("2026-12-09T13:00:00Z")
    api.lists.clear()
    assert run(vault) == 0
    assert api.lists[0]["fromDate"] != "2026-12-08T00:00:00.000Z"
    assert api.lists[0]["fromDate"] == "2026-12-05T13:00:00.000Z"
    assert notes(vault) == [
        "2026-12-07_Afternoon_ff-afternoon.md",
        "2026-12-08_Evening_ff-evening.md",
    ]


# --- R4 / R5: 706 -> 1,020 line revision ------------------------------------------


DECA_ID = "01JDECACORN0000000000000000"
DECA_START = "2026-12-04T05:30:00Z"  # 9:30 PM PST on December 3
UTC_NAME = f"2026-12-04_DecaCorn sync_{DECA_ID}.md"
PT_NAME = f"2026-12-03_DecaCorn sync_{DECA_ID}.md"


def _legacy_utc_note(vault: Path, lines: int) -> Path:
    """A 706-line copy stored by an older engine under its UTC date."""
    path = vault / BASE / UTC_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "\n".join(f"A: Line {i}." for i in range(lines))
    path.write_text(
        "---\n"
        'kind: "transcript"\norigin: "fireflies"\n'
        f'stable_id: "{DECA_ID}"\ntitle: "DecaCorn sync"\ncreated: "2026-12-04"\n'
        'captured: "2026-12-04T13:00:00Z"\ncontent_sha256: "old"\nrevision: 1\n'
        "participants:\n  - a@example.invalid\n"
        f"---\n\n{body}\n",
        encoding="utf-8",
    )
    return path


def test_grown_transcript_revises_in_place_with_pt_name_and_repaired_link(
    vault, api, clock, capsys
):
    old = _legacy_utc_note(vault, 706)
    linker = vault / "Synthesis" / "deca.md"
    linker.write_text(
        f"See [[{UTC_NAME[:-3]}|the call]] and ![[{BASE.as_posix()}/{UTC_NAME[:-3]}#Intro]].\n",
        encoding="utf-8",
    )
    api.add(DECA_ID, "DecaCorn sync", DECA_START, lines=1020)
    clock["now"] = utc("2026-12-09T13:00:00Z")
    assert run(vault) == 0
    out = capsys.readouterr().out
    assert f"updated {BASE.as_posix()}/{PT_NAME}" in out
    assert "revision: 2" in out
    assert f"moved_from: {BASE.as_posix()}/{UTC_NAME}" in out

    assert notes(vault) == [PT_NAME]
    assert not old.exists()
    text = (vault / BASE / PT_NAME).read_text(encoding="utf-8")
    front = parse_frontmatter(text)
    assert front["revision"] == 2
    assert front["created"] == "2026-12-03"
    assert front["stable_id"] == DECA_ID
    assert "participants:\n  - a@example.invalid\n" in text  # metadata kept
    assert sum(1 for line in text.split("---\n", 2)[2].splitlines() if line.strip()) == 1020
    assert linker.read_text(encoding="utf-8") == (
        f"See [[{PT_NAME[:-3]}|the call]] and ![[{BASE.as_posix()}/{PT_NAME[:-3]}#Intro]].\n"
    )

    # Repeated identical input: no duplicate, no further revision.
    before = text
    assert run(vault, "--since", "2026-12-01") == 0
    assert "exists " in capsys.readouterr().out
    assert notes(vault) == [PT_NAME]
    assert (vault / BASE / PT_NAME).read_text(encoding="utf-8") == before


def _record(lines: int, prefix: str = "Line", title: str = "DecaCorn sync") -> str:
    return json.dumps({
        "kind": "transcript", "origin": "fireflies", "stable_id": DECA_ID,
        "timestamp": DECA_START, "title": title, "account": ACCOUNT,
        "body": "\n".join(f"A: {prefix} {i}." for i in range(lines)),
    })


def _cap(vault: Path, raw: str) -> dict:
    return capture(Vault(vault), kind="transcript", origin="fireflies", raw=raw)


def test_engine_revisions_are_numbered_and_idempotent(vault):
    first = _cap(vault, _record(706))
    assert first["created"] and first["path"].endswith(PT_NAME)
    grown = _cap(vault, _record(1020))
    assert grown["updated"] and grown["revision"] == 2 and grown["path"] == first["path"]
    assert grown["moved_from"] is None
    again = _cap(vault, _record(1020))
    assert not again["updated"] and again["revision"] == 2
    grown_more = _cap(vault, _record(1100))
    assert grown_more["revision"] == 3
    assert notes(vault) == [PT_NAME]


def test_shorter_or_same_length_body_never_revises(vault):
    _cap(vault, _record(1020))
    shorter = _cap(vault, _record(706))
    assert not shorter["updated"] and shorter["revision"] == 1
    reworded = _cap(vault, _record(1020, prefix="Word"))  # same lines and length
    assert not reworded["updated"]
    assert "A: Line 1019." in (vault / BASE / PT_NAME).read_text(encoding="utf-8")


def test_revision_keeps_path_when_a_link_is_ambiguous(vault):
    old = _legacy_utc_note(vault, 706)
    other = vault / "Synthesis" / UTC_NAME  # same bare name elsewhere
    other.write_text("unrelated\n", encoding="utf-8")
    (vault / "Synthesis" / "deca.md").write_text(f"[[{UTC_NAME[:-3]}]]\n", encoding="utf-8")
    result = _cap(vault, _record(1020))
    assert result["updated"] and result["revision"] == 2
    assert result["path"] == f"{BASE.as_posix()}/{UTC_NAME}"
    assert result["moved_from"] is None
    assert old.exists()
    assert (vault / "Synthesis" / "deca.md").read_text(encoding="utf-8") == f"[[{UTC_NAME[:-3]}]]\n"


# --- outcomes for the Agent Box bridge and watch -----------------------------------


def test_status_reports_account_specific_outcome(vault, api, clock, monkeypatch, capsys):
    assert main(["--root", str(vault), "fireflies", "status", "--account", ACCOUNT]) == 0
    assert "none; next scan backfills" in capsys.readouterr().out
    assert run(vault) == 0
    monkeypatch.delenv(f"FIREFLIES_API_KEY_{ACCOUNT}")
    clock["now"] += timedelta(days=1)
    assert run(vault) == 2
    capsys.readouterr()
    assert main(["--root", str(vault), "--json", "fireflies", "status",
                 "--account", ACCOUNT]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["account"] == ACCOUNT
    assert payload["checkpoint"] == iso(clock["now"] - timedelta(days=1))
    assert payload["credential_failure"] is True
    assert payload["consecutive_failures"] == 1
    assert payload["last_outcome"]["status"] == "failed"
    # Accounts are independent.
    assert main(["--root", str(vault), "--json", "fireflies", "status",
                 "--account", "kite"]) == 0
    assert json.loads(capsys.readouterr().out)["checkpoint"] is None


def test_scheduled_json_result_carries_outcome(vault, api, clock, capsys):
    assert main(["--root", str(vault), "--json", "fetch", "fireflies",
                 "--account", ACCOUNT]) == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["outcome"]["status"] == "ok"
    assert payload["outcome"]["checkpoint_after"] == iso(clock["now"])


@pytest.mark.parametrize("failure, error_code", [
    ("missing", "missing_config"), ("api", "fireflies_api_error"),
])
def test_scheduled_failure_reports_account_outcome(vault, api, clock, capsys, monkeypatch, failure, error_code):
    if failure == "missing":
        monkeypatch.delenv(f"FIREFLIES_API_KEY_{ACCOUNT}")
    else:
        api.fail = "auth"
    assert main(["--root", str(vault), "--json", "fetch", "fireflies", "--account", ACCOUNT]) == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert captured.err == ""
    assert payload["ok"] is False
    assert payload["account"] == ACCOUNT
    assert payload["error"]["code"] == error_code
    assert payload["outcome"] == state(vault)["last_outcome"]
    assert payload["outcome"]["status"] == "failed"
    assert payload["outcome"]["checkpoint_after"] is None

    assert run(vault) == 2
    captured = capsys.readouterr()
    assert f"scan: account={ACCOUNT} status=failed" in captured.out
    assert f"error={error_code}" in captured.out
    assert f"error [{error_code}]" in captured.err

    monkeypatch.setenv(f"FIREFLIES_API_KEY_{ACCOUNT}", KEY)
    api.fail = None
    assert run(vault) == 0
    outcome = state(vault)["last_outcome"]
    assert outcome["reason"] == "credential_recovery"
    assert outcome["from"] == iso(clock["now"] - timedelta(days=60))


def test_overlapping_failed_scan_preserves_successful_checkpoint(vault, clock, monkeypatch):
    first_entered, finish_first = Event(), Event()
    second_started, second_fetch = Event(), Event()
    cutoff = clock["now"]
    window_starts = []
    args = argparse.Namespace(account=ACCOUNT, json=True)
    config = {"name": ACCOUNT}
    checkpoint_vault = Vault(vault)

    def fetch_window(start, end, config, **kwargs):
        window_starts.append(start)
        if len(window_starts) == 1:
            first_entered.set()
            assert finish_first.wait(5), "test did not release the first scan"
            return 0
        second_fetch.set()
        return 1

    def second_scan():
        second_started.set()
        return fetch_cmd._scheduled(args, config, checkpoint_vault, 60)

    monkeypatch.setattr(ff, "validate_config", lambda *_: None)
    monkeypatch.setattr(ff, "fetch_window_command", fetch_window)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(fetch_cmd._scheduled, args, config, checkpoint_vault, 60)
        try:
            assert first_entered.wait(5)
            clock["now"] += timedelta(days=1)
            second = pool.submit(second_scan)
            assert second_started.wait(5)
            assert not second_fetch.wait(0.2), "second scan entered before the first released the account"
        finally:
            finish_first.set()
        assert first.result(timeout=5)[1] == 0
        result, code = second.result(timeout=5)

    assert code == 1 and result["outcome"]["status"] == "failed"
    assert result["outcome"]["checkpoint_before"] == iso(cutoff)
    assert state(vault)["checkpoint"] == iso(cutoff)
    assert window_starts[1] == cutoff - timedelta(hours=48)


def test_corrupt_checkpoint_fails_loudly(vault, api, clock):
    path = checkpoint.state_path(Vault(vault), ACCOUNT)
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    assert run(vault) == 2
    assert api.lists == []
    assert path.read_text(encoding="utf-8") == "{not json"
