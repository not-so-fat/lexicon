"""Curated-first search over a fake QMD backend (no models, no network)."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from lexicon import index as index_mod
from lexicon.cli import main
from lexicon.vault import Vault

FAKE_QMD = Path(__file__).parent / "fixtures" / "fake_qmd.py"


@pytest.fixture
def qmd_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Select the fake QMD binary and return its control paths."""
    os.chmod(FAKE_QMD, 0o755)
    log_path = tmp_path / "qmd-log.jsonl"
    canned_path = tmp_path / "qmd-canned.json"
    canned_path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("LEXICON_QMD_BIN", str(FAKE_QMD))
    monkeypatch.setenv("FAKE_QMD_LOG", str(log_path))
    monkeypatch.setenv("FAKE_QMD_CANNED", str(canned_path))
    monkeypatch.delenv("FAKE_QMD_FAIL", raising=False)
    return {"log": log_path, "canned": canned_path}


def _set_canned(qmd_env: dict, canned: dict) -> None:
    qmd_env["canned"].write_text(json.dumps(canned), encoding="utf-8")


def _log_entries(qmd_env: dict) -> list:
    if not qmd_env["log"].is_file():
        return []
    return [json.loads(line) for line in
            qmd_env["log"].read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _search_calls(qmd_env: dict) -> list:
    return [entry for entry in _log_entries(qmd_env)
            if entry["argv"][:1] == ["search"]]


def _collection_of(argv: list) -> str | None:
    if "-c" in argv:
        return argv[argv.index("-c") + 1]
    return None


def _hit(collection: str, rest: str, **kwargs) -> dict:
    hit = {
        "docid": f"{collection}/{rest}",
        "score": 1.0,
        "file": f"qmd://{collection}/{rest}",
        "line": 1,
        "title": rest,
        "snippet": f"match in {rest}",
    }
    hit.update(kwargs)
    return hit


def _run_json(vault: Path, *args: str, capsys) -> tuple[int, dict]:
    code = main(["--root", str(vault), "--json", *args])
    return code, json.loads(capsys.readouterr().out)


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_index_runs_qmd_with_cache_env(vault, open_vault, qmd_env, capsys):
    code, payload = _run_json(vault, "index", capsys=capsys)

    assert code == 0
    assert payload["ok"] is True
    cache = open_vault.cache_dir
    assert payload["index_path"] == str(cache / "qmd" / "index.sqlite")
    assert payload["collections"] == {
        "synthesis": str(vault / "Synthesis"),
        "evidence": str(vault / "Evidence"),
        "sources": str(vault / "Sources"),
    }
    assert payload["indexed_at"]
    assert payload["stale"] is False
    assert isinstance(payload["duration_ms"], int)

    updates = [entry for entry in _log_entries(qmd_env)
               if entry["argv"][:1] == ["update"]]
    assert len(updates) == 1
    assert updates[0]["qmd_config_dir"] == str(cache / "qmd")
    assert updates[0]["xdg_cache_home"] == str(cache)

    state = json.loads((cache / "qmd" / "state.json").read_text(encoding="utf-8"))
    assert state["indexed_at"] == payload["indexed_at"]
    assert state["qmd_version"] == "2.9.0"
    assert state["root"] == str(open_vault.root)
    assert (cache / "qmd" / "index.sqlite").is_file()


def test_index_yml_has_exactly_three_tier_collections(
        vault, open_vault, qmd_env, capsys):
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    text = (open_vault.cache_dir / "qmd" / "index.yml").read_text(encoding="utf-8")
    assert "metadata" not in text
    top_level = [line[2:-1] for line in text.splitlines()
                 if line.startswith("  ") and line.endswith(":")
                 and not line.startswith("    ")]
    assert top_level == ["synthesis", "evidence", "sources"]
    assert '"**/*.md"' in text
    assert '"**/README.md"' in text
    assert '"**/.gitkeep"' in text
    for tier in ("Synthesis", "Evidence", "Sources"):
        assert str(vault / tier) in text


def test_default_scope_orders_tiers_and_marks_sources(
        vault, open_vault, qmd_env, capsys):
    _write(vault, "Synthesis/acme.md",
           "---\nsynthesized: 2025-01-10\n---\n# Acme\n\nA note on widgets.\n")
    _write(vault, "Evidence/acme/Product.md",
           "# Product\n\n- 2025-02-01: widgets shipped.\n")
    _write(vault, "Sources/Chats/x/y.md", "# Chat\n\nTalking about widgets.\n")
    _set_canned(qmd_env, {
        "synthesis": [_hit("synthesis", "acme.md", score=1.0, line=5)],
        "evidence": [_hit("evidence", "acme/Product.md", score=9.0, line=3)],
        "sources": [_hit("sources", "Chats/x/y.md", score=99.0, line=3)],
    })
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    code, payload = _run_json(vault, "search", "widgets", capsys=capsys)

    assert code == 0
    assert payload["ok"] is True
    assert payload["query"] == "widgets"
    assert payload["scope"] == "default"
    assert [item["tier"] for item in payload["results"]] == [
        "synthesis", "evidence", "sources"]
    assert [item["path"] for item in payload["results"]] == [
        "Synthesis/acme.md", "Evidence/acme/Product.md", "Sources/Chats/x/y.md"]
    assert [item["uncurated"] for item in payload["results"]] == [
        False, False, True]
    assert payload["results"][0]["heading"] == "Acme"
    assert payload["results"][1]["date"] == "2025-02-01"
    assert payload["index"]["indexed_at"]
    assert payload["index"]["stale"] is False

    # Two curated hits leave 8 of the default 10 slots for Sources.
    sources_calls = [entry for entry in _search_calls(qmd_env)
                     if _collection_of(entry["argv"]) == "sources"]
    assert len(sources_calls) == 1
    assert "-n" in sources_calls[0]["argv"]
    assert sources_calls[0]["argv"][
        sources_calls[0]["argv"].index("-n") + 1] == "8"


def test_sources_not_queried_when_curated_fills_limit(
        vault, qmd_env, capsys):
    _write(vault, "Synthesis/a1.md", "# A1\n\nwidgets here.\n")
    _write(vault, "Synthesis/a2.md", "# A2\n\nmore widgets.\n")
    _set_canned(qmd_env, {
        "synthesis": [_hit("synthesis", "a1.md", score=2.0, line=3),
                      _hit("synthesis", "a2.md", score=1.0, line=3)],
        "evidence": [_hit("evidence", "other.md", score=5.0)],
        "sources": [_hit("sources", "other.md", score=50.0)],
    })
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    code, payload = _run_json(
        vault, "search", "widgets", "--limit", "2", capsys=capsys)

    assert code == 0
    assert [item["tier"] for item in payload["results"]] == [
        "synthesis", "synthesis"]
    collections = [_collection_of(entry["argv"])
                   for entry in _search_calls(qmd_env)]
    assert "sources" not in collections
    assert collections == ["synthesis", "evidence"]


def test_newer_than_synthesis_flags_later_evidence(vault, qmd_env, capsys):
    _write(vault, "Synthesis/acme.md",
           "---\nsynthesized: 2025-01-10\n---\n# Acme\n")
    _write(vault, "Evidence/acme/new.md", "# New\n\n- 2025-03-01: update.\n")
    _write(vault, "Evidence/acme/old.md", "# Old\n\n- 2024-12-01: prior.\n")
    _set_canned(qmd_env, {
        "evidence": [_hit("evidence", "acme/new.md", score=2.0, line=3),
                      _hit("evidence", "acme/old.md", score=1.0, line=3)],
    })
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    code, payload = _run_json(
        vault, "search", "update", "--scope", "evidence", capsys=capsys)

    assert code == 0
    assert [item["path"] for item in payload["results"]] == [
        "Evidence/acme/new.md", "Evidence/acme/old.md"]
    assert [item["newer_than_synthesis"] for item in payload["results"]] == [
        True, False]


def test_area_filter_uses_path_and_frontmatter(vault, qmd_env, capsys):
    _write(vault, "Evidence/acme/a.md", "# A\n\nwidgets.\n")
    _write(vault, "Evidence/bravo/b.md", "# B\n\nwidgets.\n")
    _write(vault, "Sources/Clippings/misc/note.md",
           "---\narea: acme\n---\n# Note\n\nwidgets.\n")
    _set_canned(qmd_env, {
        "synthesis": [],
        "evidence": [_hit("evidence", "acme/a.md", score=2.0, line=3),
                      _hit("evidence", "bravo/b.md", score=1.0, line=3)],
        "sources": [_hit("sources", "Clippings/misc/note.md",
                          score=3.0, line=5)],
    })
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    code, payload = _run_json(
        vault, "search", "widgets", "--area", "acme", capsys=capsys)

    assert code == 0
    assert [item["path"] for item in payload["results"]] == [
        "Evidence/acme/a.md", "Sources/Clippings/misc/note.md"]


def test_area_filter_applies_before_limit_and_sources_decision(
        vault, qmd_env, capsys):
    # An out-of-area Synthesis hit must not fill --limit 1 and suppress the
    # Sources query when Sources holds an in-area hit.
    _write(vault, "Synthesis/bravo.md", "# Bravo\n\nwidgets.\n")
    _write(vault, "Sources/Chats/x/note.md",
           "---\narea: acme\n---\n# Note\n\nwidgets.\n")
    _set_canned(qmd_env, {
        "synthesis": [_hit("synthesis", "bravo.md", score=9.0, line=3)],
        "evidence": [],
        "sources": [_hit("sources", "Chats/x/note.md", score=1.0, line=5)],
    })
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    code, payload = _run_json(
        vault, "search", "widgets", "--area", "acme", "--limit", "1",
        capsys=capsys)

    assert code == 0
    assert [item["path"] for item in payload["results"]] == [
        "Sources/Chats/x/note.md"]
    assert "sources" in [_collection_of(entry["argv"])
                         for entry in _search_calls(qmd_env)]


def test_area_filter_overfetches_within_tier(vault, qmd_env, capsys):
    # Higher-scoring out-of-area hits must not consume QMD's requested count
    # and hide a lower-scoring in-area hit in the same tier.
    _write(vault, "Evidence/acme/a.md", "# A\n\nwidgets.\n")
    _write(vault, "Evidence/bravo/b.md", "# B\n\nwidgets.\n")
    _set_canned(qmd_env, {
        "evidence": [_hit("evidence", "bravo/b.md", score=9.0, line=3),
                      _hit("evidence", "acme/a.md", score=1.0, line=3)],
    })
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    code, payload = _run_json(
        vault, "search", "widgets", "--scope", "evidence",
        "--area", "acme", "--limit", "1", capsys=capsys)

    assert code == 0
    assert [item["path"] for item in payload["results"]] == [
        "Evidence/acme/a.md"]


@pytest.mark.parametrize("scope", ["evidence", "default", "all"])
def test_area_filter_pages_past_fifty_out_of_area_hits(
        vault, qmd_env, capsys, scope):
    # 60 higher-scoring out-of-area hits precede the in-area hit. A single
    # capped query would never return it, in any scope.
    canned = []
    for pos in range(60):
        name = f"b{pos:02d}.md"
        _write(vault, f"Evidence/bravo/{name}", "# B\n\nwidgets.\n")
        canned.append(_hit("evidence", f"bravo/{name}",
                           score=1000.0 - pos, line=3))
    _write(vault, "Evidence/acme/a.md", "# A\n\nwidgets.\n")
    canned.append(_hit("evidence", "acme/a.md", score=1.0, line=3))
    _set_canned(qmd_env, {"evidence": canned})
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    code, payload = _run_json(
        vault, "search", "widgets", "--scope", scope,
        "--area", "acme", "--limit", "1", capsys=capsys)

    assert code == 0
    assert [item["path"] for item in payload["results"]] == [
        "Evidence/acme/a.md"]
    counts = [int(entry["argv"][entry["argv"].index("-n") + 1])
              for entry in _search_calls(qmd_env)
              if _collection_of(entry["argv"]) == "evidence"]
    assert max(counts) > 50


def test_area_default_scope_pages_curated_before_sources_fill(
        vault, qmd_env, capsys):
    # 60 out-of-area Synthesis hits must not hide the absence of in-area
    # curated hits and suppress the Sources fill.
    synth_hits = []
    for pos in range(60):
        name = f"other{pos:02d}.md"
        _write(vault, f"Synthesis/{name}", "# Other\n\nwidgets.\n")
        synth_hits.append(_hit("synthesis", name,
                               score=1000.0 - pos, line=3))
    _write(vault, "Sources/Chats/x/note.md",
           "---\narea: acme\n---\n# Note\n\nwidgets.\n")
    _set_canned(qmd_env, {
        "synthesis": synth_hits,
        "evidence": [],
        "sources": [_hit("sources", "Chats/x/note.md", score=1.0, line=5)],
    })
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    code, payload = _run_json(
        vault, "search", "widgets", "--area", "acme", "--limit", "1",
        capsys=capsys)

    assert code == 0
    assert [item["path"] for item in payload["results"]] == [
        "Sources/Chats/x/note.md"]
    collections = [_collection_of(entry["argv"])
                   for entry in _search_calls(qmd_env)]
    assert "sources" in collections
    counts = [int(entry["argv"][entry["argv"].index("-n") + 1])
              for entry in _search_calls(qmd_env)
              if _collection_of(entry["argv"]) == "synthesis"]
    assert max(counts) > 50


def test_hit_line_date_only_for_evidence_bullets(vault, qmd_env, capsys):
    # A date on the hit line wins only for an Evidence bullet. Prose or
    # transcript lines mentioning a date fall back to frontmatter/filename.
    _write(vault, "Synthesis/acme.md",
           "---\nsynthesized: 2025-01-10\n---\n# Acme\n\n"
           "Shipped to customers on 2025-09-09.\n")
    _write(vault, "Evidence/acme/prose.md",
           "---\ndate: 2025-01-01\n---\n# Prose\n\n"
           "Someone mentioned 2025-09-09 in passing.\n")
    _write(vault, "Evidence/acme/bullets.md",
           "---\ndate: 2025-02-02\n---\n# Bullets\n\n"
           "- 2025-05-06: dated bullet here.\n\n"
           "- a bullet with no date.\n")
    _write(vault, "Sources/Chats/x/2024-07-08-chat.md",
           "# Chat\n\nTranscript says 2025-11-11 was busy.\n")
    _set_canned(qmd_env, {
        "synthesis": [_hit("synthesis", "acme.md", score=1.0, line=6)],
        "evidence": [
            _hit("evidence", "acme/prose.md", score=3.0, line=6),
            _hit("evidence", "acme/bullets.md", score=2.0, line=6),
            _hit("evidence", "acme/bullets.md", score=1.0, line=8),
        ],
        "sources": [_hit("sources", "Chats/x/2024-07-08-chat.md",
                         score=1.0, line=3)],
    })
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    code, payload = _run_json(
        vault, "search", "dates", "--scope", "all", capsys=capsys)

    assert code == 0
    by_hit = {(item["path"], item["line"]): item
              for item in payload["results"]}
    assert by_hit[("Synthesis/acme.md", 6)]["date"] == "2025-01-10"
    assert by_hit[("Evidence/acme/prose.md", 6)]["date"] == "2025-01-01"
    assert by_hit[("Evidence/acme/prose.md", 6)][
        "newer_than_synthesis"] is False
    assert by_hit[("Evidence/acme/bullets.md", 6)]["date"] == "2025-05-06"
    assert by_hit[("Evidence/acme/bullets.md", 6)][
        "newer_than_synthesis"] is True
    assert by_hit[("Evidence/acme/bullets.md", 8)]["date"] == "2025-02-02"
    assert by_hit[("Sources/Chats/x/2024-07-08-chat.md", 3)][
        "date"] == "2024-07-08"


def test_hit_details_date_heading_and_dropped_files(vault, qmd_env, capsys):
    _write(vault, "Evidence/acme/note.md",
           "---\ndate: 2025-02-02\n---\n# Top\n\n## Sub\n\n"
           "- 2025-05-06: dated bullet here.\n\nplain line.\n")
    _write(vault, "Sources/Chats/x/2024-07-08-chat.md",
           "# Chat\n\nno dates on this line.\n")
    _write(vault, "Sources/Chats/x/plain.md", "# Plain\n\nnothing dated.\n")
    _set_canned(qmd_env, {
        "evidence": [
            _hit("evidence", "acme/note.md", score=4.0, line=8,
                 title="Sub", snippet="dated bullet"),
            _hit("evidence", "acme/note.md", score=3.0, line=10,
                 title="Sub", snippet="plain"),
            _hit("evidence", "Does/Not-Exist.md", score=99.0),
            _hit("evidence", "acme/note.md", score=98.0,
                 file="not-a-qmd-ref"),
        ],
        "sources": [
            _hit("sources", "Chats/x/2024-07-08-chat.md", score=2.0, line=3),
            _hit("sources", "Chats/x/plain.md", score=1.0, line=3),
        ],
    })
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    code, payload = _run_json(
        vault, "search", "bullet", "--scope", "all", capsys=capsys)

    assert code == 0
    by_path = {}
    for item in payload["results"]:
        by_path.setdefault(item["path"], []).append(item)
    assert set(by_path) == {
        "Evidence/acme/note.md",
        "Sources/Chats/x/2024-07-08-chat.md",
        "Sources/Chats/x/plain.md",
    }
    bullet, plain = by_path["Evidence/acme/note.md"]
    assert bullet["date"] == "2025-05-06"
    assert bullet["heading"] == "Sub"
    assert bullet["title"] == "Sub"
    assert bullet["line"] == 8
    assert plain["date"] == "2025-02-02"
    assert plain["heading"] == "Sub"
    assert by_path["Sources/Chats/x/2024-07-08-chat.md"][0]["date"] == \
        "2024-07-08"
    assert by_path["Sources/Chats/x/plain.md"][0]["date"] is None


def test_single_scope_queries_one_collection(vault, qmd_env, capsys):
    _write(vault, "Evidence/acme/a.md", "# A\n\nwidgets.\n")
    _set_canned(qmd_env, {
        "synthesis": [_hit("synthesis", "s.md", score=9.0)],
        "evidence": [_hit("evidence", "acme/a.md", score=1.0, line=3)],
    })
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    code, payload = _run_json(
        vault, "search", "widgets", "--scope", "evidence", capsys=capsys)

    assert code == 0
    assert [item["tier"] for item in payload["results"]] == ["evidence"]
    assert [_collection_of(entry["argv"]) for entry in _search_calls(qmd_env)
            ] == ["evidence"]


def test_limit_must_be_within_range(vault, qmd_env, capsys):
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0
    for bad in ("0", "51"):
        code, payload = _run_json(
            vault, "search", "x", "--limit", bad, capsys=capsys)
        assert code == 2
        assert payload["ok"] is False
        assert payload["error"]["code"] == "invalid_limit"


def test_search_without_index_reports_hint(vault, qmd_env, capsys):
    code, payload = _run_json(vault, "search", "widgets", capsys=capsys)

    assert code == 2
    assert payload["ok"] is False
    assert payload["error"]["code"] == "index_missing"
    assert "lexicon index" in payload["error"]["message"]


def test_missing_binary_exits_2(vault, monkeypatch, capsys, tmp_path):
    monkeypatch.delenv("LEXICON_QMD_BIN", raising=False)
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))

    code, payload = _run_json(vault, "index", capsys=capsys)

    assert code == 2
    assert payload["ok"] is False
    assert payload["error"]["code"] == "qmd_unavailable"
    assert "npm install -g @tobilu/qmd@2.9.0" in payload["error"]["message"]


def test_search_with_missing_binary_exits_2(vault, qmd_env, monkeypatch,
                                            tmp_path, capsys):
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0
    monkeypatch.delenv("LEXICON_QMD_BIN", raising=False)
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))

    code, payload = _run_json(vault, "search", "widgets", capsys=capsys)

    assert code == 2
    assert payload["error"]["code"] == "qmd_unavailable"


def test_status_reports_stale_after_touch(vault, open_vault, qmd_env, capsys):
    code, payload = _run_json(vault, "index", "--status", capsys=capsys)
    assert code == 0
    assert payload["exists"] is False
    assert payload["stale"] is True

    note = _write(vault, "Evidence/acme/a.md", "# A\n")
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0
    calls_after_build = len(_log_entries(qmd_env))

    code, payload = _run_json(vault, "index", "--status", capsys=capsys)
    assert code == 0
    assert payload["exists"] is True
    assert payload["stale"] is False
    assert payload["stale_files"] == []

    future = time.time() + 120
    os.utime(note, (future, future))
    code, payload = _run_json(vault, "index", "--status", capsys=capsys)
    assert code == 0
    assert payload["stale"] is True
    assert payload["stale_files"] == ["Evidence/acme/a.md"]

    # --status never runs QMD.
    assert len(_log_entries(qmd_env)) == calls_after_build


def test_status_never_runs_qmd(vault, qmd_env, capsys):
    code, _ = _run_json(vault, "index", "--status", capsys=capsys)
    assert code == 0
    assert _log_entries(qmd_env) == []


def test_post_write_skipped_without_index(open_vault: Vault):
    assert index_mod.post_write(open_vault, ["Evidence/acme/a.md"]) == {
        "status": "skipped", "reason": "no_index"}


def test_post_write_refreshed_after_index(vault, open_vault, qmd_env, capsys):
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0
    before = len(_log_entries(qmd_env))

    result = index_mod.post_write(open_vault, ["Evidence/acme/a.md"])

    assert result["status"] == "refreshed"
    assert result["indexed_at"]
    assert len(_log_entries(qmd_env)) == before + 1


def test_post_write_error_without_raise(vault, open_vault, qmd_env, capsys,
                                        monkeypatch):
    code, _ = _run_json(vault, "index", capsys=capsys)
    assert code == 0

    monkeypatch.setenv("LEXICON_QMD_BIN", "/nonexistent/qmd")
    result = index_mod.post_write(open_vault, ["Evidence/acme/a.md"])
    assert result["status"] == "error"
    assert result["message"]

    monkeypatch.setenv("LEXICON_QMD_BIN", str(FAKE_QMD))
    monkeypatch.setenv("FAKE_QMD_FAIL", "update")
    result = index_mod.post_write(open_vault, ["Evidence/acme/a.md"])
    assert result["status"] == "error"
    assert result["message"]

    assert index_mod.post_write(object(), [])["status"] == "error"
