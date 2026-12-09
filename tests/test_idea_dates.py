"""NOT-793: idea filename dates (vault timezone, one prefix) and their repair.

Every test uses a temporary fixture vault; no real vault is touched.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from lexicon import capture as capture_pkg
from lexicon import mcp_server
from lexicon.capture import capture, idea_dates
from lexicon.capture.store import parse_frontmatter, simple_stem, split_leading_dates
from lexicon.cli import main
from lexicon.errors import LexiconError
from lexicon.vault import Vault

IDEAS = "Sources/Ideas"
#: 6:31 PM Pacific on December 8 is already December 9 in UTC.
EVENING_PT = "2026-12-09T02:31:00Z"
ARMS_TITLE = "2026-12-08 ARMS lab PRD v2 — concepts, flows, requirements"


def _pacific(vault: Path) -> None:
    marker = vault / ".lexicon.toml"
    marker.write_text('timezone = "America/Los_Angeles"\n' + marker.read_text())


def _registry(vault: Path, areas: list[str]) -> None:
    reg = vault / "Metadata" / "area_registry.md"
    reg.parent.mkdir(parents=True, exist_ok=True)
    reg.write_text("# Areas\n\n" + "".join(f"- {a}\n" for a in areas), encoding="utf-8")


def _put(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _idea(title: str, created: str | None, captured: str | None, body: str = "Body.\n") -> str:
    lines = ["---", 'kind: "idea"', 'area: "robotics"']
    if created is not None:
        lines.append(f'created: "{created}"')
    lines.append(f"title: {json.dumps(title, ensure_ascii=False)}")
    lines += ["tags:", "  - idea", 'content_sha256: "abc"']
    if captured is not None:
        lines.append(f'captured: "{captured}"')
    lines.append("---")
    return "\n".join(lines) + f"\n\n# {title}\n\n{body}"


def _snapshot(vault: Path) -> dict[str, bytes]:
    return {
        p.relative_to(vault).as_posix(): p.read_bytes()
        for p in sorted(vault.rglob("*"))
        if p.is_file() and ".git" not in p.relative_to(vault).parts
    }


@pytest.fixture
def pacific(vault: Path) -> Path:
    _pacific(vault)
    _registry(vault, ["robotics", "personal", "kite", "leaders"])
    return vault


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def test_split_leading_dates_only_takes_valid_dates():
    assert split_leading_dates("2026-12-09-2026-12-08-arms") == (
        ["2026-12-09", "2026-12-08"], "arms")
    assert split_leading_dates("2026-12-08") == (["2026-12-08"], "")
    assert split_leading_dates("2026-13-40-x") == ([], "2026-13-40-x")
    assert split_leading_dates("plain-idea") == ([], "plain-idea")


def test_simple_stem_has_one_prefix():
    assert simple_stem("2026-12-08", "Plain idea") == "2026-12-08-plain-idea"
    assert simple_stem("2026-12-08", "2026-12-04: Calibration") == "2026-12-08-calibration"
    assert simple_stem("2026-12-08", "2026-12-08") == "2026-12-08"
    assert simple_stem("2026-12-08", "2026-13-01 not a date") == "2026-12-08-2026-13-01-not-a-date"


# ---------------------------------------------------------------------------
# capture: CLI and MCP
# ---------------------------------------------------------------------------


def _cli_capture(vault, tmp_path, capsys, title, *extra):
    src = tmp_path / "idea.md"
    src.write_text("An idea body.\n", encoding="utf-8")
    code = main([
        "--root", str(vault), "--json", "capture", "--kind", "idea",
        "--input", str(src), "--title", title, "--area", "robotics", *extra,
    ])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    return out


def test_cli_defaults_to_vault_pacific_date_and_one_prefix(pacific, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(capture_pkg, "_utc_now_iso", lambda: EVENING_PT)
    out = _cli_capture(pacific, tmp_path, capsys, ARMS_TITLE)
    assert out["path"] == (
        f"{IDEAS}/robotics/2026-12-08-arms-lab-prd-v2-concepts-flows-requirements.md"
    )
    front = parse_frontmatter((pacific / out["path"]).read_text())
    assert front["created"] == "2026-12-08"
    assert front["title"] == ARMS_TITLE
    assert front["captured"] == EVENING_PT


def test_cli_undated_title_uses_pacific_date(pacific, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(capture_pkg, "_utc_now_iso", lambda: EVENING_PT)
    out = _cli_capture(pacific, tmp_path, capsys, "Robot exploration map")
    assert out["path"] == f"{IDEAS}/robotics/2026-12-08-robot-exploration-map.md"


def test_title_date_differing_from_capture_date_keeps_one_prefix(
    pacific, tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(capture_pkg, "_utc_now_iso", lambda: EVENING_PT)
    title = "2026-12-04 Calibration robust policies: what to try"
    out = _cli_capture(pacific, tmp_path, capsys, title)
    assert out["path"] == (
        f"{IDEAS}/robotics/2026-12-08-calibration-robust-policies-what-to-try.md"
    )
    text = (pacific / out["path"]).read_text()
    assert parse_frontmatter(text)["title"] == title
    assert f"# {title}" in text


def test_cli_explicit_date_is_kept(pacific, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(capture_pkg, "_utc_now_iso", lambda: EVENING_PT)
    out = _cli_capture(pacific, tmp_path, capsys, "Plain idea", "--date", "2026-11-30")
    assert out["path"] == f"{IDEAS}/robotics/2026-11-30-plain-idea.md"
    out = _cli_capture(pacific, tmp_path, capsys, "2026-12-01 Dated idea", "--date", "2026-11-30")
    assert out["path"] == f"{IDEAS}/robotics/2026-11-30-dated-idea.md"
    assert parse_frontmatter((pacific / out["path"]).read_text())["created"] == "2026-11-30"


def test_cli_invalid_explicit_date_still_rejected(pacific, tmp_path, capsys):
    src = tmp_path / "idea.md"
    src.write_text("Body.\n", encoding="utf-8")
    code = main([
        "--root", str(pacific), "--json", "capture", "--kind", "idea", "--input", str(src),
        "--title", "x", "--area", "robotics", "--date", "2026-02-30",
    ])
    assert code == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "invalid_params"


def test_utc_vault_keeps_utc_default(vault, tmp_path, capsys, monkeypatch):
    _registry(vault, ["robotics"])
    monkeypatch.setattr(capture_pkg, "_utc_now_iso", lambda: EVENING_PT)
    out = _cli_capture(vault, tmp_path, capsys, "Plain idea")
    assert out["path"] == f"{IDEAS}/robotics/2026-12-09-plain-idea.md"


def test_mcp_capture_defaults_to_vault_pacific_date(pacific, monkeypatch):
    monkeypatch.setattr(capture_pkg, "_utc_now_iso", lambda: EVENING_PT)
    reply = mcp_server.handle_message(Vault(pacific), {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "lexicon_capture", "arguments": {
            "kind": "idea", "input": "Body.\n", "title": ARMS_TITLE, "area": "robotics",
        }},
    })
    result = reply["result"]
    assert result["isError"] is False, result
    assert result["structuredContent"]["path"] == (
        f"{IDEAS}/robotics/2026-12-08-arms-lab-prd-v2-concepts-flows-requirements.md"
    )
    reply = mcp_server.handle_message(Vault(pacific), {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "lexicon_capture", "arguments": {
            "kind": "idea", "input": "Other.\n", "title": "Explicit", "area": "robotics",
            "date": "2026-11-30",
        }},
    })
    assert reply["result"]["structuredContent"]["path"] == (
        f"{IDEAS}/robotics/2026-11-30-explicit.md"
    )


# ---------------------------------------------------------------------------
# migration
# ---------------------------------------------------------------------------

ARMS_OLD = f"{IDEAS}/robotics/2026-12-09-2026-12-08-arms-lab-prd-v2-concepts-flows-requirements.md"
ARMS_NEW = f"{IDEAS}/robotics/2026-12-08-arms-lab-prd-v2-concepts-flows-requirements.md"
CALIB_OLD = f"{IDEAS}/robotics/2026-12-04-2026-12-04-calibration-robust-policies-what-to-try.md"
CALIB_NEW = f"{IDEAS}/robotics/2026-12-04-calibration-robust-policies-what-to-try.md"
MAP_OLD = f"{IDEAS}/robotics/2026-12-08-2026-12-08-robot-exploration-map-what-solves-what.md"
MAP_NEW = f"{IDEAS}/robotics/2026-12-08-robot-exploration-map-what-solves-what.md"
# Captured late on Dec 8 PT: the outer prefix and created are UTC Dec 9.
HICCUPS_OLD = f"{IDEAS}/robotics/2026-12-09-2026-12-09-arms-lab-prd-v2-review-hiccups-check.md"
HICCUPS_NEW = f"{IDEAS}/robotics/2026-12-08-arms-lab-prd-v2-review-hiccups-check.md"
# Single prefix, UTC error, in an area the ticket does not name.
LEADER_OLD = f"{IDEAS}/leaders/2026-12-03-offsite-agenda.md"
LEADER_NEW = f"{IDEAS}/leaders/2026-12-02-offsite-agenda.md"
# Nested subfolder of another area, double prefix.
KITE_OLD = f"{IDEAS}/kite/drafts/2026-11-20-2026-11-20-pricing-v3.md"
KITE_NEW = f"{IDEAS}/kite/drafts/2026-11-20-pricing-v3.md"
# Untouched: explicit date, already-correct local date, no prefix.
EXPLICIT = f"{IDEAS}/personal/2026-12-09-explicit-date.md"
CORRECT = f"{IDEAS}/personal/2026-12-08-already-right.md"
UNDATED = f"{IDEAS}/personal/no-date-prefix.md"

LINKS = "Synthesis/robotics/links.md"
LINKS_TEXT = (
    "# Links\n\n"
    "- [[2026-12-09-2026-12-08-arms-lab-prd-v2-concepts-flows-requirements]]\n"
    "- [[2026-12-09-2026-12-08-arms-lab-prd-v2-concepts-flows-requirements|the PRD]]\n"
    "- [[2026-12-09-2026-12-08-arms-lab-prd-v2-concepts-flows-requirements#Flows|flows]]\n"
    "- ![[2026-12-09-2026-12-08-arms-lab-prd-v2-concepts-flows-requirements#^req-1]]\n"
    f"- [[{CALIB_OLD[:-3]}#Ideas]]\n"
    "- [[2026-12-03-offsite-agenda.md|Offsite]]\n"
    "- [[2026-11-20-2026-11-20-pricing-v3#^blk|pricing]]\n"
    "- [Map](../../Sources/Ideas/robotics/2026-12-08-2026-12-08-robot-exploration-map-what-solves-what.md)\n"
    "- [[2026-12-09-explicit-date]] stays\n"
    "| table | [[2026-12-08-2026-12-08-robot-exploration-map-what-solves-what\\|map]] |\n"
)
LINKS_AFTER = (
    "# Links\n\n"
    "- [[2026-12-08-arms-lab-prd-v2-concepts-flows-requirements]]\n"
    "- [[2026-12-08-arms-lab-prd-v2-concepts-flows-requirements|the PRD]]\n"
    "- [[2026-12-08-arms-lab-prd-v2-concepts-flows-requirements#Flows|flows]]\n"
    "- ![[2026-12-08-arms-lab-prd-v2-concepts-flows-requirements#^req-1]]\n"
    f"- [[{CALIB_NEW[:-3]}#Ideas]]\n"
    "- [[2026-12-02-offsite-agenda.md|Offsite]]\n"
    "- [[2026-11-20-pricing-v3#^blk|pricing]]\n"
    "- [Map](../../Sources/Ideas/robotics/2026-12-08-robot-exploration-map-what-solves-what.md)\n"
    "- [[2026-12-09-explicit-date]] stays\n"
    "| table | [[2026-12-08-robot-exploration-map-what-solves-what\\|map]] |\n"
)


@pytest.fixture
def remote_vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> Path:
    """A Pacific vault cloned from a local bare remote with upstream set."""
    for key, value in {
        "HOME": tmp_path / "home", "XDG_CACHE_HOME": tmp_path / "cache",
        "XDG_CONFIG_HOME": tmp_path / "config",
    }.items():
        value.mkdir()
        monkeypatch.setenv(key, str(value))
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Lexicon Test")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "lexicon-test@example.com")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(bare), str(clone)], check=True,
                   capture_output=True)
    assert main(["init", str(clone), "--vault-id", "test-vault"]) == 0
    _pacific(clone)
    _registry(clone, ["robotics", "personal", "kite", "leaders"])
    assert main(["--root", str(clone), "sync"]) == 0
    _git(clone, "push", "-q", "-u", "origin", "main")
    capsys.readouterr()
    return clone


def _remote_head(vault: Path) -> str:
    return _git(vault, "ls-remote", "origin", "refs/heads/main").split()[0]


@pytest.fixture
def legacy(remote_vault: Path, capsys) -> Path:
    v = remote_vault
    _put(v, ARMS_OLD, _idea(ARMS_TITLE, "2026-12-09", EVENING_PT,
                            "See [[#Flows]].\n\n## Flows\n\nReq ^req-1\n"))
    _put(v, CALIB_OLD, _idea("2026-12-04 Calibration robust policies: what to try",
                             "2026-12-04", "2026-12-04T20:00:00Z"))
    _put(v, MAP_OLD, _idea("2026-12-08 Robot exploration map: what solves what",
                           "2026-12-08", "2026-12-08T17:15:00Z"))
    _put(v, HICCUPS_OLD, _idea("2026-12-09 ARMS lab PRD v2 review hiccups check",
                               "2026-12-09", "2026-12-09T05:10:00Z"))
    _put(v, LEADER_OLD, _idea("Offsite agenda", "2026-12-03", "2026-12-03T03:00:00Z"))
    _put(v, KITE_OLD, _idea("2026-11-20 Pricing v3", "2026-11-20", "2026-11-20T18:00:00Z"))
    _put(v, EXPLICIT, _idea("Explicit date", "2026-12-09", "2026-12-07T18:00:00Z"))
    _put(v, CORRECT, _idea("Already right", "2026-12-08", EVENING_PT))
    _put(v, UNDATED, _idea("No prefix", "2026-12-09", EVENING_PT))
    _put(v, LINKS, LINKS_TEXT)
    assert main(["--root", str(v), "sync"]) == 0
    capsys.readouterr()
    assert _git(v, "status", "--porcelain") == ""
    assert _remote_head(v) == _git(v, "rev-parse", "HEAD").strip()
    return v


def _git(vault: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(vault), *args], check=True, capture_output=True, text=True
    ).stdout


def _migrate(vault: Path, capsys, *extra: str) -> tuple[int, dict]:
    code = main(["--root", str(vault), "--json", "ideas", "migrate-dates", *extra])
    return code, json.loads(capsys.readouterr().out)


def test_dry_run_reports_everything_and_mutates_nothing(legacy, capsys):
    before = _snapshot(legacy)
    code, out = _migrate(legacy, capsys)
    assert code == 0
    assert out["applied"] is False
    assert out["timezone"] == "America/Los_Angeles"
    pairs = {(r["source"], r["target"]) for r in out["renames"]}
    assert pairs == {
        (ARMS_OLD, ARMS_NEW), (CALIB_OLD, CALIB_NEW), (MAP_OLD, MAP_NEW),
        (HICCUPS_OLD, HICCUPS_NEW), (KITE_OLD, KITE_NEW),
    }
    updates = {u["path"]: u for u in out["link_updates"]}
    assert set(updates) == {LINKS}
    assert updates[LINKS]["links"] == 8
    assert any("|the PRD]]" in item for item in updates[LINKS]["rewrites"])
    assert out["collisions"] == []
    # A single UTC-day prefix matches an explicit --date of that day too.
    assert [a["path"] for a in out["ambiguous_dates"]] == [LEADER_OLD]
    assert out["ambiguous_dates"][0]["reason"].startswith("uncertain:")
    assert "--confirm-date " + LEADER_OLD in out["ambiguous_dates"][0]["reason"]
    assert out["summary"]["renamed"] == 5
    assert "rename   " + ARMS_OLD + " -> " + ARMS_NEW in out["text"]
    assert _snapshot(legacy) == before
    assert _git(legacy, "status", "--porcelain") == ""

    # Once the reviewer confirms it, the UTC-dated single prefix is planned.
    code, out = _migrate(legacy, capsys, "--confirm-date", LEADER_OLD)
    assert (LEADER_OLD, LEADER_NEW) in {(r["source"], r["target"]) for r in out["renames"]}
    assert out["ambiguous_dates"] == [] and out["summary"]["links"] == 9
    assert _snapshot(legacy) == before


def test_apply_renames_preserves_content_and_links_then_noop(
    legacy, capsys, monkeypatch
):
    originals = {rel: (legacy / rel).read_text() for rel in
                 (ARMS_OLD, CALIB_OLD, MAP_OLD, HICCUPS_OLD, LEADER_OLD, KITE_OLD)}
    untouched = {rel: (legacy / rel).read_bytes() for rel in (EXPLICIT, CORRECT, UNDATED)}
    head = _git(legacy, "rev-parse", "HEAD").strip()

    # Apply writes files only: no commit, push, or index side effects.
    from lexicon import index as index_hooks
    from lexicon import sync as sync_hooks

    def forbidden(*args, **kwargs):
        raise AssertionError("migration apply must not run sync/index hooks")

    with monkeypatch.context() as m:
        m.setattr(sync_hooks, "post_write", forbidden)
        m.setattr(index_hooks, "post_write", forbidden)
        code, out = _migrate(legacy, capsys, "--apply", "--confirm-date", LEADER_OLD)
    assert code == 0, out
    assert out["applied"] is True
    assert "sync" not in out
    assert _git(legacy, "rev-parse", "HEAD").strip() == head
    assert _remote_head(legacy) == head
    assert _git(legacy, "status", "--porcelain") != ""
    for old, new in [(CALIB_OLD, CALIB_NEW), (MAP_OLD, MAP_NEW), (KITE_OLD, KITE_NEW)]:
        assert not (legacy / old).exists()
        assert (legacy / new).read_text() == originals[old]
    # UTC-dated notes keep their bytes except the corrected created date.
    for old, new, date in [(ARMS_OLD, ARMS_NEW, "2026-12-08"),
                           (HICCUPS_OLD, HICCUPS_NEW, "2026-12-08"),
                           (LEADER_OLD, LEADER_NEW, "2026-12-02")]:
        assert not (legacy / old).exists()
        text = (legacy / new).read_text()
        front = parse_frontmatter(text)
        assert front["created"] == date
        assert text.split("---", 2)[2] == originals[old].split("---", 2)[2]
        assert front["title"] == parse_frontmatter(originals[old])["title"]
        assert front["content_sha256"] == "abc"
    assert "See [[#Flows]]." in (legacy / ARMS_NEW).read_text()
    assert (legacy / LINKS).read_text() == LINKS_AFTER
    for rel, data in untouched.items():
        assert (legacy / rel).read_bytes() == data

    # The normal vault sync then commits and pushes it as a fast-forward
    # of the previous remote head (no force push).
    assert main(["--root", str(legacy), "sync"]) == 0
    capsys.readouterr()
    new_head = _git(legacy, "rev-parse", "HEAD").strip()
    assert new_head != head
    assert _git(legacy, "rev-parse", "HEAD~1").strip() == head
    assert _remote_head(legacy) == new_head
    assert _git(legacy, "status", "--porcelain") == ""
    renamed = _git(legacy, "show", "--name-status", "-M", "--format=", "HEAD")
    assert f"R100\t{CALIB_OLD}\t{CALIB_NEW}" in renamed

    snapshot = _snapshot(legacy)
    code, again = _migrate(legacy, capsys)
    assert again["renames"] == [] and again["link_updates"] == []
    assert again["ambiguous_dates"] == [] and again["collisions"] == []
    assert "Nothing to migrate." in again["text"]
    code, again = _migrate(legacy, capsys, "--apply")
    assert code == 0 and again["applied"] is False
    assert _snapshot(legacy) == snapshot
    assert _git(legacy, "status", "--porcelain") == ""


def test_crlf_note_keeps_line_endings(pacific, capsys):
    rel = f"{IDEAS}/personal/2026-10-05-2026-10-05-crlf.md"
    data = _idea("2026-10-05 crlf", "2026-10-05", "2026-10-05T18:00:00Z").replace("\n", "\r\n")
    (pacific / rel).parent.mkdir(parents=True, exist_ok=True)
    (pacific / rel).write_bytes(data.encode())
    code, out = _migrate(pacific, capsys, "--apply")
    assert code == 0 and out["applied"] is True
    assert (pacific / f"{IDEAS}/personal/2026-10-05-crlf.md").read_bytes() == data.encode()


def test_single_prefix_explicit_utc_day_is_uncertain_and_kept(pacific, capsys):
    # `--date 2026-12-09` given at 6:31 PM PT on Dec 8 leaves exactly the
    # metadata the old default would have written; it must not be changed.
    rel = f"{IDEAS}/robotics/2026-12-09-planned-for-tomorrow.md"
    _put(pacific, rel, _idea("Planned for tomorrow", "2026-12-09", EVENING_PT))
    no_created = f"{IDEAS}/robotics/2026-12-09-hand-named.md"
    _put(pacific, no_created, _idea("Hand named", None, EVENING_PT))
    before = _snapshot(pacific)
    code, out = _migrate(pacific, capsys)
    assert out["renames"] == []
    assert [a["path"] for a in out["ambiguous_dates"]] == [no_created, rel]
    assert all(a["reason"].startswith("uncertain:") for a in out["ambiguous_dates"])
    code = main(["--root", str(pacific), "--json", "ideas", "migrate-dates", "--apply"])
    assert code == 2
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "migration_conflicts"
    code, out = _migrate(pacific, capsys, "--apply", "--skip-review")
    assert code == 0 and out["applied"] is False
    assert _snapshot(pacific) == before


def test_ambiguous_link_blocks_the_moves_it_may_mean(pacific, capsys):
    v = pacific
    a = f"{IDEAS}/robotics/2026-11-10-2026-11-10-same.md"
    b = f"{IDEAS}/personal/2026-11-10-2026-11-10-same.md"
    _put(v, a, _idea("2026-11-10 same", "2026-11-10", "2026-11-10T18:00:00Z"))
    _put(v, b, _idea("2026-11-10 same", "2026-11-10", "2026-11-10T19:00:00Z"))
    _put(v, MAP_OLD, _idea("2026-12-08 map", "2026-12-08", "2026-12-08T17:15:00Z"))
    note = "Synthesis/hub.md"
    hub = (
        "- [[2026-11-10-2026-11-10-same|which one?]]\n"
        "- [[2026-12-08-2026-12-08-robot-exploration-map-what-solves-what]]\n"
    )
    _put(v, note, hub)
    before = _snapshot(v)
    code, out = _migrate(v, capsys)
    assert [r["source"] for r in out["renames"]] == [MAP_OLD]
    assert {c["path"] for c in out["collisions"]} == {a, b}
    assert all("ambiguous link" in c["reason"] for c in out["collisions"])
    assert out["ambiguous_links"] == [{"path": note, "link": "2026-11-10-2026-11-10-same"}]
    assert _snapshot(v) == before
    code = main(["--root", str(v), "--json", "ideas", "migrate-dates", "--apply"])
    assert code == 2
    capsys.readouterr()
    assert _snapshot(v) == before

    code, out = _migrate(v, capsys, "--apply", "--skip-review")
    assert code == 0 and out["applied"] is True
    # The notes the ambiguous link may mean stay, so the link still resolves.
    assert (v / a).exists() and (v / b).exists()
    assert (v / MAP_NEW).exists() and not (v / MAP_OLD).exists()
    assert (v / note).read_text() == (
        "- [[2026-11-10-2026-11-10-same|which one?]]\n"
        "- [[2026-12-08-robot-exploration-map-what-solves-what]]\n"
    )


def test_chain_target_held_by_another_moving_note_is_a_collision(pacific, capsys):
    v = pacific
    # A -> B (doubled prefix), and B itself -> C (confirmed UTC error).
    a = f"{IDEAS}/robotics/2026-12-09-2026-12-08-chain.md"
    b = f"{IDEAS}/robotics/2026-12-08-chain.md"
    c = f"{IDEAS}/robotics/2026-12-07-chain.md"
    a_text = _idea("2026-12-08 chain", "2026-12-09", EVENING_PT, "A body.\n")
    b_text = _idea("chain", "2026-12-08", "2026-12-08T03:00:00Z", "B body.\n")
    _put(v, a, a_text)
    _put(v, b, b_text)

    # Unconfirmed, B is an uncertain date and blocks A as an existing target.
    _, out = _migrate(v, capsys)
    assert [x["path"] for x in out["ambiguous_dates"]] == [b]
    assert [(x["path"], x["target"]) for x in out["collisions"]] == [(a, b)]
    assert out["renames"] == []

    # Confirmed, B moves, but A still may not take B's name in the same run.
    _, out = _migrate(v, capsys, "--confirm-date", b)
    assert [(r["source"], r["target"]) for r in out["renames"]] == [(b, c)]
    assert [(x["path"], x["target"]) for x in out["collisions"]] == [(a, b)]
    assert "itself being renamed" in out["collisions"][0]["reason"]
    code, out = _migrate(v, capsys, "--apply", "--skip-review", "--confirm-date", b)
    assert code == 0 and out["applied"] is True
    assert (v / a).read_text() == a_text
    assert parse_frontmatter((v / c).read_text())["created"] == "2026-12-07"
    assert "B body." in (v / c).read_text()
    assert not (v / b).exists()

    # The next run moves A into the now-free name; then nothing is left.
    code, out = _migrate(v, capsys, "--apply")
    assert code == 0 and out["applied"] is True
    assert "A body." in (v / b).read_text() and not (v / a).exists()
    assert "B body." in (v / c).read_text()
    _, out = _migrate(v, capsys)
    assert out["renames"] == [] and out["collisions"] == [] and out["ambiguous_dates"] == []


def test_collisions_are_reported_and_block_apply(pacific, capsys):
    v = pacific
    _put(v, ARMS_OLD, _idea(ARMS_TITLE, "2026-12-09", EVENING_PT))
    _put(v, ARMS_NEW, _idea("Someone else", "2026-12-08", "2026-12-08T16:00:00Z"))
    # Two notes that would both become .../2026-11-02-dup.md
    _put(v, f"{IDEAS}/personal/2026-11-02-2026-11-02-dup.md",
         _idea("2026-11-02 dup", "2026-11-02", "2026-11-02T18:00:00Z"))
    _put(v, f"{IDEAS}/personal/2026-11-03-dup.md",
         _idea("dup", "2026-11-03", "2026-11-03T02:00:00Z"))
    _put(v, MAP_OLD, _idea("2026-12-08 map", "2026-12-08", "2026-12-08T17:15:00Z"))
    confirm = ("--confirm-date", f"{IDEAS}/personal/2026-11-03-dup.md")
    before = _snapshot(v)
    code, out = _migrate(v, capsys, *confirm)
    paths = {c["path"] for c in out["collisions"]}
    assert paths == {
        ARMS_OLD, f"{IDEAS}/personal/2026-11-02-2026-11-02-dup.md",
        f"{IDEAS}/personal/2026-11-03-dup.md",
    }
    assert [r["source"] for r in out["renames"]] == [MAP_OLD]
    assert "collision " in out["text"]

    code = main(["--root", str(v), "--json", "ideas", "migrate-dates", "--apply", *confirm])
    err = json.loads(capsys.readouterr().out)
    assert code == 2 and err["error"]["code"] == "migration_conflicts"
    assert _snapshot(v) == before

    code, out = _migrate(v, capsys, "--apply", "--skip-review", *confirm)
    assert code == 0 and out["applied"] is True
    assert (v / MAP_NEW).exists() and not (v / MAP_OLD).exists()
    assert (v / ARMS_OLD).exists()
    assert parse_frontmatter((v / ARMS_NEW).read_text())["title"] == "Someone else"


def test_ambiguous_dates_are_reported_not_changed(pacific, capsys):
    v = pacific
    no_meta = f"{IDEAS}/personal/2026-10-01-2026-09-30-handwritten.md"
    _put(v, no_meta, "# Handwritten\n\nNo frontmatter.\n")
    agree = f"{IDEAS}/personal/2026-10-05-2026-10-05-agree.md"
    _put(v, agree, "# Agree\n")
    single_no_meta = f"{IDEAS}/personal/2026-10-02-single.md"
    _put(v, single_no_meta, "# Single\n")
    before = _snapshot(v)
    code, out = _migrate(v, capsys)
    assert [a["path"] for a in out["ambiguous_dates"]] == [no_meta]
    assert "ambiguous " + no_meta in out["text"]
    assert [(r["source"], r["target"]) for r in out["renames"]] == [
        (agree, f"{IDEAS}/personal/2026-10-05-agree.md")]
    code = main(["--root", str(v), "--json", "ideas", "migrate-dates", "--apply"])
    assert code == 2
    capsys.readouterr()
    assert _snapshot(v) == before
    _migrate(v, capsys, "--apply", "--skip-review")
    assert (v / no_meta).exists() and (v / single_no_meta).exists()


def test_explicit_date_wins_for_doubled_prefix(pacific):
    rel = f"{IDEAS}/robotics/2026-11-30-2026-12-01-retro.md"
    _put(pacific, rel, _idea("2026-12-01 retro", "2026-11-30", EVENING_PT))
    result = idea_dates.plan(Vault(pacific))
    assert [(r["source"], r["target"], r["fix_created"]) for r in result["renames"]] == [
        (rel, f"{IDEAS}/robotics/2026-11-30-retro.md", False)]


def test_timezone_override_and_unknown_zone(vault, capsys):
    _put(vault, LEADER_OLD, _idea("Offsite agenda", "2026-12-03", "2026-12-03T03:00:00Z"))
    _, out = _migrate(vault, capsys)
    assert out["timezone"] == "UTC" and out["renames"] == []
    _, out = _migrate(vault, capsys, "--timezone", "America/Los_Angeles")
    assert [a["path"] for a in out["ambiguous_dates"]] == [LEADER_OLD]
    _, out = _migrate(
        vault, capsys, "--timezone", "America/Los_Angeles", "--confirm-date", LEADER_OLD
    )
    assert [r["target"] for r in out["renames"]] == [LEADER_NEW]
    with pytest.raises(LexiconError):
        idea_dates.resolve_zone(Vault(vault), "Mars/Base")


def test_capture_after_migration_dedupes_against_renamed_note(legacy, capsys):
    code, out = _migrate(legacy, capsys, "--apply", "--confirm-date", LEADER_OLD)
    assert code == 0 and out["applied"] is True
    result = capture(
        Vault(legacy), kind="idea", raw="Fresh idea.\n", title=ARMS_TITLE,
        area="robotics", now=EVENING_PT,
    )
    # A new body lands next to the repaired note with the same single prefix.
    assert result["path"] == ARMS_NEW[:-3] + "-2.md"
    _, again = _migrate(legacy, capsys)
    assert again["renames"] == []
