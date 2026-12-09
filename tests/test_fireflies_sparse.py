"""NOT-796: sparse Fireflies transcripts are flagged, not captured silently.

The fixture mirrors the December 8 incident: the listing and the detail
both report a 123-minute meeting, the detail carries exactly one sentence
spanning 91.268-96.772 s, and there is no usable processing status.
"""

from __future__ import annotations

import json
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest

from lexicon.capture import capture
from lexicon.capture.store import parse_frontmatter
from lexicon.cli import main
from lexicon.errors import LexiconError
from lexicon.plugins import fireflies as ff
from lexicon.vault import Vault

ACCOUNT = "personal"
API_KEY = "ff-sparse-key-001"
MEETING_ID = "01M9CM6X5ZRCB64H0VNVXWDT6X"
TITLE = "Nathan - Chi - Yijing"
# 9:25 PM PT on December 8 is 05:25 UTC on December 9.
START_MS = int(datetime.fromisoformat("2026-12-09T05:25:00+00:00").timestamp() * 1000)
FILENAME = f"2026-12-08_Nathan - Chi - Yijing_{MEETING_ID}.md"


SPARSE_DETAIL = {
    "id": MEETING_ID,
    "title": TITLE,
    "date": START_MS,
    "duration": 123,
    "participants": [],
    "transcript_url": "",
    # No usable processing status: the field is absent / null.
    "sentences": [
        {"speaker_name": "Speaker 1", "text": "Can you hear me?",
         "start_time": 91.268, "end_time": 96.772},
    ],
}

FULL_DETAIL = {
    **SPARSE_DETAIL,
    "sentences": [
        {"speaker_name": "Speaker 1", "text": f"Line {i}.",
         "start_time": float(i * 60), "end_time": float(i * 60 + 45)}
        for i in range(120)
    ],
}

LISTING = [{
    "id": MEETING_ID, "title": TITLE, "date": START_MS,
    "organizer_email": "owner@example.invalid", "duration": 123,
    "transcript_url": "",
}]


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
    """Serve the fixture listing and a swappable detail payload."""
    state = {"detail": SPARSE_DETAIL, "queries": []}
    monkeypatch.setenv(f"FIREFLIES_API_KEY_{ACCOUNT}", API_KEY)
    monkeypatch.delenv(f"AREA_{ACCOUNT}", raising=False)
    monkeypatch.delenv(f"PROJECT_{ACCOUNT}", raising=False)
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))

    def fake_urlopen(request, timeout=None):
        body = json.loads(request.data.decode("utf-8"))
        state["queries"].append(body["query"])
        if "transcripts(" in body["query"]:
            return _Resp({"data": {"transcripts": LISTING}})
        return _Resp({"data": {"transcript": state["detail"]}})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return state


def _notes(vault: Path) -> list[Path]:
    base = vault / "Sources" / "Transcripts" / "Fireflies" / ACCOUNT
    return sorted(base.rglob("*.md")) if base.is_dir() else []


def _fetch_day(vault: Path) -> int:
    return main(["--root", str(vault), "fireflies", "fetch-date", "2026-12-09",
                 "--account", ACCOUNT])


# --- R1: threshold, units, both sides --------------------------------------


def _detail(duration_min, covered_sec):
    return {"id": "ff-x", "title": "T", "date": START_MS, "duration": duration_min,
            "sentences": [{"speaker_name": "A", "text": "hi",
                           "start_time": 10.0, "end_time": 10.0 + covered_sec}]}


def test_incident_coverage_is_far_below_threshold():
    stats = ff.transcript_coverage(SPARSE_DETAIL)
    assert stats["duration_min"] == 123
    assert stats["covered_sec"] == pytest.approx(5.504)
    assert stats["coverage"] == pytest.approx(5.504 / 7380)
    assert stats["sparse"] is True


@pytest.mark.parametrize(
    "duration_min, covered_sec, sparse",
    [
        (123, 73.7, True),    # 0.9986% of 7380 s: just under 1%
        (123, 73.8, False),   # exactly 1%: not sparse
        (123, 74.0, False),   # just over 1%
        (5, 2.9, True),       # shortest admitted meeting: under 3 s of 300 s
        (5, 3.1, False),
    ],
)
def test_threshold_both_sides(duration_min, covered_sec, sparse):
    assert ff.SPARSE_COVERAGE_THRESHOLD == 0.01
    stats = ff.transcript_coverage(_detail(duration_min, covered_sec))
    assert stats["sparse"] is sparse


def test_overlapping_sentences_count_once():
    detail = _detail(10, 0)
    detail["sentences"] = [
        {"start_time": 0.0, "end_time": 4.0},
        {"start_time": 2.0, "end_time": 5.0},
        {"start_time": 1.0, "end_time": 3.0},
    ]
    assert ff.transcript_coverage(detail)["covered_sec"] == pytest.approx(5.0)


def test_unjudgeable_coverage_is_not_flagged():
    no_times = {"id": "x", "duration": 60, "sentences": [{"text": "a"}]}
    no_duration = {"id": "x", "sentences": [{"start_time": 0, "end_time": 1}]}
    assert ff.transcript_coverage(no_times) is None
    assert ff.transcript_coverage(no_duration) is None
    # The listing duration backs up a detail without one.
    assert ff.transcript_coverage(no_duration, listed_duration=123)["sparse"] is True


def test_detail_query_requests_duration_and_sentence_times(api):
    ff.fetch_detail(MEETING_ID, ff.get_config(ACCOUNT))
    query = api["queries"][-1]
    assert "duration" in query
    assert "start_time" in query and "end_time" in query


# --- R2 / R4 / R5: incident fixture end to end ------------------------------


def test_incident_fixture_warns_and_marks_incomplete(vault, capsys, api):
    assert _fetch_day(vault) == 0
    out = capsys.readouterr()
    warnings = [line for line in out.err.splitlines() if MEETING_ID in line]
    assert len(warnings) == 1
    warning = warnings[0]
    assert warning.startswith(f"warning: Fireflies transcript {MEETING_ID} looks incomplete")
    assert "1 sentence(s) cover 5.5s of 123 min (0.07% < 1%)" in warning
    # R5: the human-facing start is Pacific time, not UTC.
    assert "started 2026-12-08 21:25 PST" in warning
    assert "05:25" not in warning
    assert "incomplete: true" in out.out

    notes = _notes(vault)
    assert [p.name for p in notes] == [FILENAME]  # R5: filename unchanged
    front = parse_frontmatter(notes[0].read_text(encoding="utf-8"))
    assert front["incomplete"] == "true"
    assert "\nincomplete: true\n" in notes[0].read_text(encoding="utf-8")
    assert front["stable_id"] == MEETING_ID
    assert front["created"] == "2026-12-08"
    assert front["revision"] == 1


def test_repeat_sparse_fetch_is_noop_and_keeps_flag(vault, capsys, api):
    assert _fetch_day(vault) == 0
    before = _notes(vault)[0].read_text(encoding="utf-8")
    capsys.readouterr()
    assert _fetch_day(vault) == 0
    out = capsys.readouterr()
    assert MEETING_ID in out.err  # still warns each run
    assert "exists " in out.out and "incomplete: true" in out.out
    assert [p.read_text(encoding="utf-8") for p in _notes(vault)] == [before]


def test_grown_content_updates_existing_note_in_place(vault, capsys, api):
    assert _fetch_day(vault) == 0
    capsys.readouterr()
    api["detail"] = FULL_DETAIL
    assert _fetch_day(vault) == 0
    out = capsys.readouterr()
    assert MEETING_ID not in out.err
    assert "updated " in out.out and "revision: 2" in out.out

    notes = _notes(vault)
    assert [p.name for p in notes] == [FILENAME]  # no duplicate
    text = notes[0].read_text(encoding="utf-8")
    front = parse_frontmatter(text)
    assert "incomplete" not in front
    assert front["revision"] == 2
    assert "Line 119." in text

    # A complete note is never rewritten again by a later fetch.
    api["detail"] = SPARSE_DETAIL
    assert _fetch_day(vault) == 0
    assert notes[0].read_text(encoding="utf-8") == text


def test_emit_only_record_carries_incomplete(vault, capsys, api):
    code = main(["fireflies", "fetch", MEETING_ID, "--account", ACCOUNT, "--emit-only"])
    assert code == 0
    out = capsys.readouterr()
    record = json.loads(out.out.strip())
    assert record["incomplete"] is True
    assert record["stable_id"] == MEETING_ID
    assert MEETING_ID in out.err


def test_record_capture_rejects_non_boolean_incomplete(vault):
    record = {"kind": "transcript", "origin": "fireflies", "stable_id": "x1",
              "timestamp": "2026-12-09T05:25:00Z", "title": "T", "body": "A: hi",
              "incomplete": "yes"}
    with pytest.raises(LexiconError, match="incomplete"):
        capture(Vault(vault), kind="transcript", origin="fireflies",
                raw=json.dumps(record), fmt="record")
