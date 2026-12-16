"""Triage: queue, plan submission, and per-change-type approval policy.

Every test builds a temporary vault, never a real one. Vault content is
generic fixture data; no person is ever named.
"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.errors import LexiconError
from lexicon.triage import apply_record, build_queue, load_records, submit_plan
from lexicon.triage import source_evidence as source_evidence_mod
from lexicon.triage.plan import _check_target_root, _classify_by_path
from lexicon.triage.records import record_rel
from lexicon.vault import Vault
from lexicon.writes import write_session

NOW = datetime(2026, 11, 30, 15, 4)

CHAT = (
    "---\narea: acme\ncreated: 2026-11-01\ntitle: Kickoff chat\n---\n"
    "\n# Kickoff chat\n\nuser: let's pilot the widget.\n"
)
CHAT_PATH = "Sources/Chats/openai/chat1.md"
EVIDENCE_PATH = "Evidence/acme/log.md"
EVIDENCE_LOG = "# Evidence (append-only)\n- 2026-11-10 — kickoff held — Source: [[chat1]]\n"
SYNTHESIS_PATH = "Synthesis/acme.md"
SYNTHESIS_ACME = (
    "---\narea: acme\nsynthesized: 2026-11-20\n---\n"
    "# Acme\n\nCurrent read, backed by [[log]].\n"
)
SYNTHESIS_NEW = (
    "---\narea: acme\nsynthesized: 2026-11-30\n---\n"
    "# Acme\n\nNew read after the pilot decision, backed by [[log]].\n"
)
DIRECTION_ACME = (
    "---\narea: acme\ndirection_updated: 2026-11-01\n---\n"
    "# Direction — Acme\n\n## Purpose\n\nWhy this area exists.\n"
)
OBJECTIVE_FIELDS = (
    "- **Area:** acme\n- **By:** 2099-01-01\n- **Done when:** pilot signed off\n"
    "- **Obstacle:** review slips\n- **Evidence:** Evidence/acme/log.md\n"
    "- **Opened:** 2026-11-01\n"
)
OBJECTIVES = (
    "---\ncycle: 2026-Q4\n---\n\n# Objectives\n\n## Active\n\n"
    "### [WIG] Ship the pilot\n" + OBJECTIVE_FIELDS + "\n"
)
OBJECTIVES_NEW = (
    "---\ncycle: 2026-Q4\n---\n\n# Objectives\n\n## Active\n\n"
    "### [WIG] Ship the pilot, phase two\n" + OBJECTIVE_FIELDS + "\n"
)
IDEA_SEED = (
    "---\narea: acme\ncreated: 2026-11-05\nstatus: seed\ntitle: Widget hunch\n---\n"
    "\n# Widget hunch\n\nThe widget may carry the quarter.\n"
)
IDEA_NEW = (
    "---\narea: acme\ncreated: 2026-11-28\ntitle: Pilot hunch\n---\n"
    "\n# Pilot hunch\n\nThe pilot may expand.\n"
)
BULLET = "- 2026-11-28 — decided to pilot — Source: [[chat1]]"
OBJECTIVES_EVIDENCE_PATH = "Synthesis/Objectives.evidence.md"
OBJECTIVES_EVIDENCE = (
    "# Retired objectives (append-only)\n"
    "\n"
    "*Append-only: retire an objective by appending one line; never edit history.*\n"
    "\n"
    "<!-- - YYYY-MM-DD — <title> — **Outcome:** <outcome> — Area: <area>, opened YYYY-MM-DD -->\n"
    "\n"
    "- 2026-11-01 — Ship the pilot — **Outcome:** shipped to three buyers"
    " — Area: acme, opened 2026-07-01\n"
)
OBJECTIVES_EVIDENCE_NEW = OBJECTIVES_EVIDENCE + (
    "- 2026-11-28 — Expand the pilot — **Outcome:** folded into phase two"
    " — Area: acme, opened 2026-08-01\n"
)


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _build_vault(root: Path) -> None:
    _write(root, CHAT_PATH, CHAT)
    _write(root, EVIDENCE_PATH, EVIDENCE_LOG)
    _write(root, SYNTHESIS_PATH, SYNTHESIS_ACME)
    _write(root, "Synthesis/Direction/acme.md", DIRECTION_ACME)
    _write(root, "Synthesis/Objectives.md", OBJECTIVES)
    _write(root, "Sources/Ideas/acme/seed.md", IDEA_SEED)


def _set_policy(root: Path, approval: dict | None) -> Vault:
    """Rewrite the marker with the given approval table (None = all default)."""
    vault = Vault(root)
    lines = [f'vault_id = "{vault.vault_id}"\n', "schema_version = 1\n"]
    if approval:
        lines.append("\n[triage.approval]\n")
        lines.extend(f'{key} = "{value}"\n' for key, value in approval.items())
    lines.append("\n[sync]\ninterval_minutes = 3\n")
    (root / ".lexicon.toml").write_text("".join(lines), encoding="utf-8")
    return Vault(root)


def _plan(vault: Vault, operations: list[dict], **over: object) -> dict:
    plan: dict = {
        "plan_id": "plan-1",
        "area": "acme",
        "kind": "triage",
        "sources": [{"path": CHAT_PATH, "revision": vault.revision(CHAT_PATH)}],
        "operations": operations,
        "unresolved": [],
    }
    plan.update(over)
    return plan


def _evidence_op(vault: Vault, op_id: str = "op-ev-1", **over: object) -> dict:
    op: dict = {
        "id": op_id,
        "type": "new_evidence",
        "summary": "note the pilot decision",
        "sources": [CHAT_PATH],
        "target": EVIDENCE_PATH,
        "expected_revision": vault.revision(EVIDENCE_PATH),
        "append": [BULLET],
    }
    op.update(over)
    return op


def _synthesis_op(vault: Vault, op_id: str = "op-syn-1", **over: object) -> dict:
    op: dict = {
        "id": op_id,
        "type": "synthesis_edit",
        "summary": "rewrite the acme synthesis",
        "sources": [CHAT_PATH],
        "target": SYNTHESIS_PATH,
        "expected_revision": vault.revision(SYNTHESIS_PATH),
        "content": SYNTHESIS_NEW,
    }
    op.update(over)
    return op


def _idea_op(op_id: str = "op-idea-1", **over: object) -> dict:
    op: dict = {
        "id": op_id,
        "type": "idea_create",
        "summary": "capture the pilot hunch",
        "sources": [CHAT_PATH],
        "target": "Sources/Ideas/acme/pilot-hunch.md",
        "expected_revision": None,
        "content": IDEA_NEW,
    }
    op.update(over)
    return op


def _record(root: Path, op_id: str) -> dict:
    return json.loads((root / record_rel(op_id)).read_text(encoding="utf-8"))


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git/" not in str(path.relative_to(root))
    }


def _error_codes(record: dict) -> list[str]:
    return [entry["code"] for entry in record.get("errors", [])]


# ------------------------------------------------- main submit flow (NOT-697) ---


def test_submit_applies_auto_and_pends_synthesis(open_vault: Vault):
    """DESIGN example policy: evidence appends, idea lands, synthesis waits."""
    root = open_vault.root
    _build_vault(root)
    before_synthesis = (root / SYNTHESIS_PATH).read_bytes()
    plan = _plan(
        open_vault,
        [_evidence_op(open_vault), _synthesis_op(open_vault), _idea_op()],
        unresolved=["confirm pilot scope"],
    )
    result, code = submit_plan(open_vault, plan, now=NOW)
    assert code == 0
    assert result["ok"] is True
    assert [op["id"] for op in result["applied"]] == ["op-ev-1", "op-idea-1"]
    assert [op["id"] for op in result["pending"]] == ["op-syn-1"]

    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == EVIDENCE_LOG + BULLET + "\n"
    assert (root / "Sources/Ideas/acme/pilot-hunch.md").read_text(encoding="utf-8") == IDEA_NEW
    assert (root / SYNTHESIS_PATH).read_bytes() == before_synthesis

    synth_record = _record(root, "op-syn-1")
    assert synth_record["status"] == "pending"
    assert synth_record["proposed_diff"] != ""
    assert "New read after the pilot decision" in synth_record["proposed_diff"]
    assert synth_record["decision"] is None
    assert synth_record["result"] is None
    assert synth_record["change_type"] == "synthesis_edit"

    recap = root / "Metadata/recap/acme/2026-11.md"
    assert result["log_path"] == "Metadata/recap/acme/2026-11.md"
    text = recap.read_text(encoding="utf-8")
    assert text.startswith("## 2026-11-30 15:04 triage plan-1")
    assert "op-syn-1" in text
    assert "op-ev-1" in text and "op-idea-1" in text
    assert CHAT_PATH in text
    assert "confirm pilot scope" in text


def test_submit_makes_exactly_one_commit(open_vault: Vault, monkeypatch):
    """One submit = one write session = one git commit when vault is a repo."""
    git = shutil.which("git")
    if git is None:  # pragma: no cover - CI always has git
        pytest.skip("git is not installed")
    root = open_vault.root
    _build_vault(root)
    subprocess.run([git, "init", "-q"], cwd=root, check=True)
    subprocess.run([git, "add", "-A"], cwd=root, check=True)
    subprocess.run(
        [git, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "baseline"],
        cwd=root,
        check=True,
    )
    baseline = subprocess.run(
        [git, "rev-list", "--count", "HEAD"], cwd=root, check=True, text=True, capture_output=True
    ).stdout.strip()

    from lexicon import sync as sync_hooks

    def committing_post_write(vault, changed, message):
        status = subprocess.run(
            [git, "status", "--porcelain"], cwd=root, check=True, text=True, capture_output=True
        ).stdout.strip()
        if not status:
            return {"status": "skipped", "reason": "no_changes"}
        subprocess.run([git, "add", "-A"], cwd=root, check=True)
        subprocess.run(
            [git, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", message],
            cwd=root,
            check=True,
        )
        return {"status": "committed", "message": message}

    monkeypatch.setattr(sync_hooks, "post_write", committing_post_write)
    plan = _plan(open_vault, [_evidence_op(open_vault), _synthesis_op(open_vault)])
    result, code = submit_plan(open_vault, plan, now=NOW)
    assert code == 0
    assert result["sync"] == {"status": "committed", "message": "triage submit plan-1"}
    count = subprocess.run(
        [git, "rev-list", "--count", "HEAD"], cwd=root, check=True, text=True, capture_output=True
    ).stdout.strip()
    assert int(count) == int(baseline) + 1
    files = subprocess.run(
        [git, "show", "--name-only", "--format=", "HEAD"],
        cwd=root,
        check=True,
        text=True,
        capture_output=True,
    ).stdout.split()
    for rel in ("Evidence/acme/log.md", record_rel("op-ev-1"), "Metadata/recap/acme/2026-11.md"):
        assert rel in files


def test_resubmit_identical_plan_changes_nothing(open_vault: Vault):
    """Resubmitting the same plan leaves every file and record byte-identical."""
    root = open_vault.root
    _build_vault(root)
    plan = _plan(
        open_vault,
        [_evidence_op(open_vault), _synthesis_op(open_vault), _idea_op()],
    )
    first, code = submit_plan(open_vault, plan, now=NOW)
    assert code == 0
    before = _snapshot(root)
    second, code2 = submit_plan(open_vault, plan, now=datetime(2026, 11, 30, 18, 0))
    assert code2 == 0
    assert _snapshot(root) == before
    assert second["changed_paths"] == []
    assert second["log_path"] is None
    assert second["sync"] == {"status": "skipped", "reason": "no_changes"}
    assert [op["id"] for op in second["applied"]] == ["op-ev-1", "op-idea-1"]
    assert [op["id"] for op in second["pending"]] == ["op-syn-1"]
    assert first["applied"] == second["applied"]


# ------------------------------------------------- classification (NOT-697) ---


def test_synthesis_edit_on_objectives_is_type_mismatch(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    op = _synthesis_op(
        open_vault,
        target="Synthesis/Objectives.md",
        expected_revision=open_vault.revision("Synthesis/Objectives.md"),
        content=OBJECTIVES_NEW,
    )
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 1
    assert result["ok"] is False
    assert [entry["id"] for entry in result["invalid"]] == ["op-syn-1"]
    assert "type_mismatch" in _error_codes(_record(root, "op-syn-1"))
    assert "op-syn-1" in (root / "Metadata/recap/acme/2026-11.md").read_text(encoding="utf-8")


def test_objectives_edit_pending_under_default_policy(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    vault = _set_policy(root, None)  # omitted types require approval
    op = {
        "id": "op-obj-1",
        "type": "objectives_edit",
        "summary": "retune the pilot objective",
        "sources": [CHAT_PATH],
        "target": "Synthesis/Objectives.md",
        "expected_revision": vault.revision("Synthesis/Objectives.md"),
        "content": OBJECTIVES_NEW,
    }
    result, code = submit_plan(vault, _plan(vault, [op]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-obj-1"]
    assert (root / "Synthesis/Objectives.md").read_text(encoding="utf-8") == OBJECTIVES
    assert _record(root, "op-obj-1")["status"] == "pending"


def test_objectives_evidence_log_edit_pending_under_default_policy(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, OBJECTIVES_EVIDENCE_PATH, OBJECTIVES_EVIDENCE)
    vault = _set_policy(root, None)  # omitted types require approval
    op = {
        "id": "op-objev-1",
        "type": "objectives_edit",
        "summary": "retire the pilot objective",
        "sources": [CHAT_PATH],
        "target": OBJECTIVES_EVIDENCE_PATH,
        "expected_revision": vault.revision(OBJECTIVES_EVIDENCE_PATH),
        "content": OBJECTIVES_EVIDENCE_NEW,
    }
    result, code = submit_plan(vault, _plan(vault, [op]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-objev-1"]
    assert (root / OBJECTIVES_EVIDENCE_PATH).read_text(encoding="utf-8") == OBJECTIVES_EVIDENCE
    assert _record(root, "op-objev-1")["status"] == "pending"


def test_synthesis_edit_on_objectives_evidence_log_is_type_mismatch(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, OBJECTIVES_EVIDENCE_PATH, OBJECTIVES_EVIDENCE)
    op = _synthesis_op(
        open_vault,
        target=OBJECTIVES_EVIDENCE_PATH,
        expected_revision=open_vault.revision(OBJECTIVES_EVIDENCE_PATH),
        content=SYNTHESIS_NEW,
    )
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 1
    assert result["ok"] is False
    assert [entry["id"] for entry in result["invalid"]] == ["op-syn-1"]
    assert "type_mismatch" in _error_codes(_record(root, "op-syn-1"))


def test_objectives_evidence_log_path_classification():
    assert _classify_by_path("Synthesis/Objectives.evidence.md") == "objectives_edit"
    assert _check_target_root("acme", "objectives_edit", "Synthesis/Objectives.evidence.md") is None
    assert (
        _check_target_root("acme", "synthesis_edit", "Synthesis/Objectives.evidence.md")
        is not None
    )
    # Other evidence logs keep their current classification.
    assert _classify_by_path("Synthesis/Direction/kite.evidence.md") == "direction_edit"
    assert _classify_by_path("Synthesis/kite/Notes.evidence.md") == "synthesis_edit"


def test_direction_edit_classified_by_path(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    vault = _set_policy(root, {"direction_edit": "auto_approve"})
    content = DIRECTION_ACME + "\n## Principles\n\n- P1 — pilot first (adopted 2026-11-28)\n"
    op = {
        "id": "op-dir-1",
        "type": "direction_edit",
        "summary": "add the pilot principle",
        "sources": [CHAT_PATH],
        "target": "Synthesis/Direction/acme.md",
        "expected_revision": vault.revision("Synthesis/Direction/acme.md"),
        "content": content,
    }
    result, code = submit_plan(vault, _plan(vault, [op]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["applied"]] == ["op-dir-1"]
    assert (root / "Synthesis/Direction/acme.md").read_text(encoding="utf-8") == content


def test_evidence_target_outside_area_is_type_mismatch(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    op = _evidence_op(open_vault, target="Evidence/other/log.md", expected_revision=None)
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 1
    assert "type_mismatch" in _error_codes(_record(root, "op-ev-1"))


# ------------------------------------------------- validation gates (NOT-697) ---


def test_wrong_expected_revision_is_stale(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    op = _evidence_op(open_vault, expected_revision="sha256:deadbeef")
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 1
    assert result["ok"] is False
    assert [entry["id"] for entry in result["stale"]] == ["op-ev-1"]
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == EVIDENCE_LOG
    record = _record(root, "op-ev-1")
    assert record["status"] == "stale"
    assert "stale" in _error_codes(record)


def test_evidence_line_without_source_is_invalid(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    op = _evidence_op(open_vault, append=["- 2026-11-28 — decided to pilot"])
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 1
    assert [entry["id"] for entry in result["invalid"]] == ["op-ev-1"]
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == EVIDENCE_LOG
    assert "lint_failed" in _error_codes(_record(root, "op-ev-1"))
    assert result["lint"] and result["lint"][0]["id"] == "op-ev-1"


def test_operation_without_sources_is_missing_provenance(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    op = _evidence_op(open_vault, sources=["Sources/Chats/openai/missing.md"])
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 1
    assert "missing_provenance" in _error_codes(_record(root, "op-ev-1"))
    op2 = _evidence_op(open_vault, op_id="op-ev-2", sources=[])
    result2, code2 = submit_plan(open_vault, _plan(open_vault, [op2]), now=NOW)
    assert code2 == 1
    assert "missing_provenance" in _error_codes(_record(root, "op-ev-2"))


def test_auto_op_waiting_on_pending_prerequisite(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    ops = [
        _synthesis_op(open_vault),  # require_approval under the example policy
        _evidence_op(open_vault, depends_on=["op-syn-1"]),
    ]
    result, code = submit_plan(open_vault, _plan(open_vault, ops), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-syn-1"]
    assert [entry["id"] for entry in result["waiting"]] == ["op-ev-1"]
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == EVIDENCE_LOG
    assert _record(root, "op-ev-1")["status"] == "waiting"
    assert _record(root, "op-ev-1")["proposed_diff"] != ""


def test_auto_op_cancelled_on_invalid_prerequisite(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    bad = _evidence_op(open_vault, op_id="op-bad-1", append=["- 2026-11-28 — no source link"])
    op = _idea_op("op-idea-2", depends_on=["op-bad-1"])
    result, code = submit_plan(open_vault, _plan(open_vault, [bad, op]), now=NOW)
    assert code == 1
    assert [entry["id"] for entry in result["invalid"]] == ["op-bad-1"]
    assert [entry["id"] for entry in result["cancelled"]] == ["op-idea-2"]
    assert not (root / "Sources/Ideas/acme/pilot-hunch.md").exists()
    assert "cancelled" in _error_codes(_record(root, "op-idea-2"))


def test_same_id_with_different_payload_is_op_id_conflict(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    first, code = submit_plan(open_vault, _plan(open_vault, [_evidence_op(open_vault)]), now=NOW)
    assert code == 0
    kept = (root / record_rel("op-ev-1")).read_bytes()
    changed = _evidence_op(
        open_vault,
        expected_revision=open_vault.revision(EVIDENCE_PATH),
        append=["- 2026-11-29 — piloted again — Source: [[chat1]]"],
    )
    result, code2 = submit_plan(
        open_vault, _plan(open_vault, [changed], plan_id="plan-2"), now=NOW
    )
    assert code2 == 1
    assert [entry["id"] for entry in result["invalid"]] == ["op-ev-1"]
    assert (root / record_rel("op-ev-1")).read_bytes() == kept
    assert _record(root, "op-ev-1")["status"] == "applied"
    assert "- 2026-11-29 — piloted again" not in (root / EVIDENCE_PATH).read_text(encoding="utf-8")


def test_target_escape_is_rejected(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    op = _evidence_op(open_vault, target="../x.md")
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 1
    assert [entry["id"] for entry in result["invalid"]] == ["op-ev-1"]
    assert "path_outside_vault" in _error_codes(_record(root, "op-ev-1"))
    assert not (root.parent / "x.md").exists()


def test_decline_is_always_declined(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    op = {
        "id": "op-dec-1",
        "type": "decline",
        "summary": "nothing worth promoting",
        "sources": [],
        "reason": "chat restates known facts",
    }
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["declined"]] == ["op-dec-1"]
    record = _record(root, "op-dec-1")
    assert record["status"] == "declined"
    assert record["target"] is None
    assert record["payload"] == {"reason": "chat restates known facts"}


def test_duplicate_evidence_line_is_not_appended(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, EVIDENCE_PATH, EVIDENCE_LOG + BULLET + "\n")
    vault = Vault(root)
    result, code = submit_plan(vault, _plan(vault, [_evidence_op(vault)]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["duplicate"]] == ["op-ev-1"]
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == EVIDENCE_LOG + BULLET + "\n"
    assert _record(root, "op-ev-1")["status"] == "duplicate"


def test_idea_status_sets_frontmatter(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    vault = _set_policy(root, {"idea_status": "auto_approve"})
    target = "Sources/Ideas/acme/seed.md"
    op = {
        "id": "op-status-1",
        "type": "idea_status",
        "summary": "plant the seed",
        "sources": [CHAT_PATH],
        "target": target,
        "expected_revision": vault.revision(target),
        "status": "planted",
    }
    result, code = submit_plan(vault, _plan(vault, [op]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["applied"]] == ["op-status-1"]
    updated = (root / target).read_text(encoding="utf-8")
    assert "\nstatus: planted\n" in updated
    assert "title: Widget hunch" in updated


def test_unknown_dependency_and_cycle_are_invalid(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    op = _idea_op("op-idea-9", depends_on=["op-nope-1"])
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 1
    assert "unknown_dependency" in _error_codes(_record(root, "op-idea-9"))
    first = _idea_op("op-cyc-1", depends_on=["op-cyc-2"])
    second = _idea_op(
        "op-cyc-2",
        depends_on=["op-cyc-1"],
        target="Sources/Ideas/acme/other.md",
    )
    result2, code2 = submit_plan(open_vault, _plan(open_vault, [first, second]), now=NOW)
    assert code2 == 1
    codes = _error_codes(_record(root, "op-cyc-1")) + _error_codes(_record(root, "op-cyc-2"))
    assert "dependency_cycle" in codes


def test_malformed_plans_raise_invalid_plan(open_vault: Vault):
    with pytest.raises(LexiconError) as excinfo:
        submit_plan(open_vault, {"area": "acme", "kind": "triage"})
    assert excinfo.value.code == "invalid_plan"
    with pytest.raises(LexiconError) as excinfo:
        submit_plan(open_vault, {"plan_id": "plan-1", "area": "acme", "kind": "nap"})
    assert excinfo.value.code == "invalid_plan"
    bad_op = _evidence_op(open_vault, id="xx")
    result, code = submit_plan(open_vault, _plan(open_vault, [bad_op]), now=NOW)
    assert code == 1
    assert result["invalid"] and result["invalid"][0]["id"] == "xx"


# ------------------------------------------------- queue behavior (NOT-697) ---


def test_queue_lists_captured_chat_as_new(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    queue = build_queue(Vault(root))
    chats = [item for item in queue["queue"] if item["path"] == CHAT_PATH]
    assert len(chats) == 1
    assert chats[0]["status"] == "new"
    assert chats[0]["kind"] == "Chats"
    assert chats[0]["title"] == "Kickoff chat"
    assert chats[0]["date"] == "2026-11-01"
    assert chats[0]["revision"] == open_vault.revision(CHAT_PATH)
    assert queue["pending_count"] == 0
    assert queue["synthesis"] is None


def test_queue_marks_source_in_progress_while_pending(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    result, code = submit_plan(open_vault, _plan(open_vault, [_synthesis_op(open_vault)]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-syn-1"]
    queue = build_queue(Vault(root))
    chats = [item for item in queue["queue"] if item["path"] == CHAT_PATH]
    assert [item["status"] for item in chats] == ["in_progress"]
    assert queue["pending_count"] == 1
    area_queue = build_queue(Vault(root), area="acme")
    assert area_queue["synthesis"]["synthesis_file"] == SYNTHESIS_PATH
    assert area_queue["synthesis"]["synthesized"] == "2026-11-20"
    assert area_queue["synthesis"]["newest_evidence"] == "2026-11-10"
    assert area_queue["synthesis"]["stale"] is False
    assert area_queue["pending_count"] == 1


def test_queue_drops_source_once_all_records_terminal(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    applied = _evidence_op(open_vault)
    declined = {
        "id": "op-dec-1",
        "type": "decline",
        "summary": "rest is noise",
        "sources": [CHAT_PATH],
        "reason": "no further claims",
    }
    result, code = submit_plan(open_vault, _plan(open_vault, [applied, declined]), now=NOW)
    assert code == 0
    queue = build_queue(Vault(root))
    assert [item for item in queue["queue"] if item["path"] == CHAT_PATH] == []


def test_engine_created_idea_is_not_queued(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    result, code = submit_plan(open_vault, _plan(open_vault, [_idea_op()]), now=NOW)
    assert code == 0
    queue = build_queue(Vault(root))
    assert "Sources/Ideas/acme/pilot-hunch.md" not in [item["path"] for item in queue["queue"]]
    # The hand-written seed was never triaged, so it stays queued as new.
    seeds = [item for item in queue["queue"] if item["path"] == "Sources/Ideas/acme/seed.md"]
    assert [item["status"] for item in seeds] == ["new"]


def test_review_submit_writes_weekly_log(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    op = {
        "id": "op-obj-1",
        "type": "objectives_edit",
        "summary": "weekly objectives review",
        "sources": [CHAT_PATH],
        "target": "Synthesis/Objectives.md",
        "expected_revision": open_vault.revision("Synthesis/Objectives.md"),
        "content": OBJECTIVES_NEW,
    }
    plan = _plan(open_vault, [op], kind="review", plan_id="review-1")
    result, code = submit_plan(open_vault, plan, now=NOW)
    assert code == 0
    assert result["log_path"] == "Metadata/review/2026-W49.md"
    text = (root / "Metadata/review/2026-W49.md").read_text(encoding="utf-8")
    assert text.startswith("## 2026-11-30 15:04 review review-1")
    assert "op-obj-1" in text


# ------------------------------------------------- records, apply, CLI (NOT-697) ---


def test_load_records_and_apply_record(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    result, code = submit_plan(open_vault, _plan(open_vault, [_synthesis_op(open_vault)]), now=NOW)
    assert code == 0
    records = load_records(Vault(root))
    assert [record["id"] for record in records] == ["op-syn-1"]
    vault = Vault(root)
    with write_session(vault, "approve op-syn-1") as session:
        applied = apply_record(vault, session, records[0])
    assert applied["applied_paths"] == [SYNTHESIS_PATH]
    assert applied["result_revision"] == vault.revision(SYNTHESIS_PATH)
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_NEW


def test_cli_queue_and_submit(open_vault: Vault, capsys, monkeypatch):
    root = open_vault.root
    _build_vault(root)
    assert main(["--root", str(root), "triage", "queue"]) == 0
    out = capsys.readouterr().out
    assert CHAT_PATH in out
    plan_path = root / "plan.json"
    plan_path.write_text(
        json.dumps(_plan(open_vault, [_synthesis_op(open_vault)])), encoding="utf-8"
    )
    assert main(["--root", str(root), "triage", "submit", str(plan_path)]) == 0
    out = capsys.readouterr().out
    assert "op-syn-1" in out
    bad_path = root / "bad.json"
    bad_path.write_text(json.dumps(_plan(open_vault, [_evidence_op(open_vault, sources=[])])), encoding="utf-8")
    assert main(["--root", str(root), "triage", "submit", str(bad_path)]) == 1
    monkeypatch.setattr(sys, "stdin", io.StringIO(bad_path.read_text(encoding="utf-8")))
    assert main(["--root", str(root), "triage", "submit", "-"]) == 1
    capsys.readouterr()
    assert main(["--root", str(root), "--json", "triage", "queue", "--area", "acme"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["area"] == "acme"
    assert payload["synthesis"]["synthesis_file"] == SYNTHESIS_PATH


# ------------------------------------------------- serialization (repair round 2) ---


def test_submit_evaluates_under_write_lock(open_vault: Vault, monkeypatch):
    """Expected-revision checks run while the write lock is held.

    A second thread must fail to acquire the lock from inside evaluation;
    without the outer lock it would acquire immediately.
    """
    import threading

    from lexicon.triage import submit as submit_mod
    from lexicon.writes import vault_lock

    root = open_vault.root
    _build_vault(root)
    original = submit_mod.evaluate_plan
    observed: dict[str, bool] = {}

    def spy(vault: Vault, normalized: dict, existing: dict):
        outcome: dict[str, bool] = {}

        def try_lock() -> None:
            try:
                with vault_lock(vault, timeout=0.2):
                    outcome["acquired"] = True
            except LexiconError as exc:
                assert exc.code == "lock_timeout"
                outcome["acquired"] = False

        worker = threading.Thread(target=try_lock)
        worker.start()
        worker.join(timeout=30)
        assert not worker.is_alive()
        observed["locked"] = not outcome["acquired"]
        return original(vault, normalized, existing)

    monkeypatch.setattr(submit_mod, "evaluate_plan", spy)
    result, code = submit_plan(
        open_vault, _plan(open_vault, [_evidence_op(open_vault)]), now=NOW
    )
    assert code == 0
    assert [entry["id"] for entry in result["applied"]] == ["op-ev-1"]
    assert observed["locked"] is True


def test_concurrent_submits_do_not_lose_evidence(open_vault: Vault, monkeypatch):
    """Two submits racing on one Evidence log: one applies, one goes stale."""
    import threading
    import time

    from lexicon.triage import submit as submit_mod

    root = open_vault.root
    _build_vault(root)
    revision = open_vault.revision(EVIDENCE_PATH)
    bullet_a = "- 2026-11-28 — pilot decision A — Source: [[chat1]]"
    bullet_b = "- 2026-11-28 — pilot decision B — Source: [[chat1]]"
    plan_a = _plan(
        open_vault,
        [_evidence_op(open_vault, op_id="op-ev-a", append=[bullet_a],
                      expected_revision=revision)],
        plan_id="plan-a",
    )
    plan_b = _plan(
        open_vault,
        [_evidence_op(open_vault, op_id="op-ev-b", append=[bullet_b],
                      expected_revision=revision)],
        plan_id="plan-b",
    )

    # Widen the race window: without the outer lock both threads would read
    # the same old revision before either writes.
    original = submit_mod.evaluate_plan

    def slow_evaluate(vault: Vault, normalized: dict, existing: dict):
        time.sleep(0.2)
        return original(vault, normalized, existing)

    monkeypatch.setattr(submit_mod, "evaluate_plan", slow_evaluate)

    results: dict[str, tuple[dict, int]] = {}
    errors: dict[str, BaseException] = {}
    barrier = threading.Barrier(2)

    def run(name: str, plan: dict) -> None:
        try:
            barrier.wait(timeout=30)
            results[name] = submit_plan(Vault(root), plan, now=NOW)
        except BaseException as exc:  # propagate to the main thread
            errors[name] = exc

    threads = [
        threading.Thread(target=run, args=("a", plan_a)),
        threading.Thread(target=run, args=("b", plan_b)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    assert not errors, errors
    assert set(results) == {"a", "b"}

    applied = [name for name, (res, _) in results.items() if res["applied"]]
    stale = [name for name, (res, _) in results.items() if res["stale"]]
    assert sorted(applied + stale) == ["a", "b"]
    assert len(applied) == 1 and len(stale) == 1

    winner = applied[0]
    winner_bullet = bullet_a if winner == "a" else bullet_b
    loser_bullet = bullet_b if winner == "a" else bullet_a
    text = (root / EVIDENCE_PATH).read_text(encoding="utf-8")
    assert winner_bullet in text
    assert loser_bullet not in text
    assert text == EVIDENCE_LOG + winner_bullet + "\n"
    assert _record(root, f"op-ev-{winner}")["status"] == "applied"


# --------------------------------------- mid-turn queued owner source ---
# An owner message sent while the leader is mid-turn is stored by Claude
# Code as a queued_command attachment entry, not a user-role entry
# (NOT-1121). Sanitized fixture shapes only; never a real transcript.

QUEUED_QUOTE = "Approve this exact revision. Ship it."
QUEUED_PROMPT = f"yes — {QUEUED_QUOTE}"
QUEUED_QUEUE_UUID = "44444444-4444-4444-8444-444444444444"
QUEUED_ATTACHMENT_UUID = "55555555-5555-4555-8555-555555555555"
QUEUED_TOOL_UUID = "66666666-6666-4666-8666-666666666666"


def _pending_synthesis(root: Path, vault: Vault) -> None:
    _build_vault(root)
    _result, code = submit_plan(vault, _plan(vault, [_synthesis_op(vault)]), now=NOW)
    assert code == 0
    assert _record(root, "op-syn-1")["status"] == "pending"


def _trust_transcripts(monkeypatch, transcripts: Path) -> None:
    config = source_evidence_mod.SourceTrustConfig(
        claude_transcript_root=transcripts,
        huddo_api_url=None,
        huddo_api_token=None,
    )
    monkeypatch.setattr(source_evidence_mod, "_trusted_source_config", lambda: config)


def _write_transcript(transcripts: Path, entries: list[dict]) -> Path:
    transcript = transcripts / "project" / "session.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(
        "".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8"
    )
    return transcript


def _queue_operation_entry() -> dict:
    return {
        "type": "queue-operation",
        "operation": "enqueue",
        "reason": "absorbed_mid_turn",
        "uuid": QUEUED_QUEUE_UUID,
        "content": QUEUED_PROMPT,
    }


def _attachment_entry(attachment: dict) -> dict:
    return {
        "uuid": QUEUED_ATTACHMENT_UUID,
        "type": "attachment",
        "timestamp": "2026-12-16T10:44:00.000Z",
        "attachment": attachment,
    }


def _human_queued_attachment(**over: object) -> dict:
    attachment: dict = {
        "type": "queued_command",
        "prompt": QUEUED_PROMPT,
        "commandMode": "prompt",
        "origin": {"kind": "human"},
        "humanTurn": True,
        "source_uuid": "77777777-7777-4777-8777-777777777777",
    }
    attachment.update(over)
    return attachment


def test_claude_source_accepts_human_mid_turn_queued_message(
    open_vault: Vault, tmp_path: Path, monkeypatch
):
    from lexicon import sync as sync_hooks

    root = open_vault.root
    _pending_synthesis(root, open_vault)
    transcripts = tmp_path / "claude-projects"
    transcript = _write_transcript(
        transcripts,
        [_queue_operation_entry(), _attachment_entry(_human_queued_attachment())],
    )
    _trust_transcripts(monkeypatch, transcripts)
    source = (
        f"claude-transcript:{transcript.relative_to(transcripts)}"
        f"#{QUEUED_ATTACHMENT_UUID}"
    )
    messages = []
    monkeypatch.setattr(
        sync_hooks, "post_write",
        lambda vault, changed, message: messages.append(message) or {"status": "test"},
    )

    assert main([
        "--root", str(root), "triage", "approve", "op-syn-1",
        "--owner-quote", QUEUED_QUOTE, "--source", source,
    ]) == 0
    evidence = _record(root, "op-syn-1")["decision"]["attestation"]
    assert evidence["source_ref"] == source
    assert evidence["owner_quote"] == QUEUED_QUOTE
    assert evidence["channel"] == "claude-transcript"
    assert _record(root, "op-syn-1")["status"] == "applied"
    recap_text = "".join(
        path.read_text(encoding="utf-8")
        for path in sorted((root / "Metadata/recap/acme").glob("*.md"))
    )
    assert source in recap_text and QUEUED_QUOTE in recap_text
    assert source in messages[0] and QUEUED_QUOTE in messages[0]


@pytest.mark.parametrize(
    "case",
    [
        "non_human_origin",
        "missing_origin",
        "non_prompt_mode",
        "other_attachment_type",
        "queue_operation_content",
        "tool_result_wrapper",
    ],
)
def test_claude_source_rejects_queued_lookalikes(
    open_vault: Vault, tmp_path: Path, monkeypatch, case: str
):
    root = open_vault.root
    _pending_synthesis(root, open_vault)
    transcripts = tmp_path / "claude-projects"
    if case == "non_human_origin":
        entries = [
            _queue_operation_entry(),
            _attachment_entry(_human_queued_attachment(origin={"kind": "system"})),
        ]
        referenced_uuid = QUEUED_ATTACHMENT_UUID
    elif case == "missing_origin":
        attachment = _human_queued_attachment()
        del attachment["origin"]
        entries = [_queue_operation_entry(), _attachment_entry(attachment)]
        referenced_uuid = QUEUED_ATTACHMENT_UUID
    elif case == "non_prompt_mode":
        entries = [
            _queue_operation_entry(),
            _attachment_entry(_human_queued_attachment(commandMode="bash")),
        ]
        referenced_uuid = QUEUED_ATTACHMENT_UUID
    elif case == "other_attachment_type":
        entries = [
            _queue_operation_entry(),
            _attachment_entry({
                "type": "task_notification",
                "prompt": QUEUED_PROMPT,
                "content": QUEUED_PROMPT,
            }),
        ]
        referenced_uuid = QUEUED_ATTACHMENT_UUID
    elif case == "queue_operation_content":
        entries = [_queue_operation_entry()]
        referenced_uuid = QUEUED_QUEUE_UUID
    else:  # tool_result_wrapper
        entries = [{
            "uuid": QUEUED_TOOL_UUID,
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "content": QUEUED_QUOTE}],
            },
        }]
        referenced_uuid = QUEUED_TOOL_UUID
    transcript = _write_transcript(transcripts, entries)
    _trust_transcripts(monkeypatch, transcripts)
    source = f"claude-transcript:{transcript.relative_to(transcripts)}#{referenced_uuid}"

    assert main([
        "--root", str(root), "triage", "approve", "op-syn-1",
        "--owner-quote", QUEUED_QUOTE, "--source", source,
    ]) == 2
    assert _record(root, "op-syn-1")["status"] == "pending"


# --------------------------------------- one owner reply, many proposals ---
# One verified owner message approves every distinct proposal in a saved
# ask: successive approve calls reuse the same source, quote, and note.
# Replay detection scopes to (source message, proposal ID), so reusing
# that pair fails even when the note changes.

MULTI_QUOTE = "I approve knowledge proposal"
MULTI_NOTE = "ask:personal/2026-12-11-synthesis-triage"
MULTI_UUID = "11111111-1111-4111-8111-111111111111"


def test_owner_attestation_multi_id(open_vault: Vault, tmp_path: Path, monkeypatch, capsys):
    root = open_vault.root
    _build_vault(root)
    vault = _set_policy(root, None)  # omitted types require approval
    ops = [
        _idea_op(
            f"op-multi-{suffix}",
            target=f"Sources/Ideas/acme/pilot-hunch-{suffix}.md",
            summary=f"capture hunch {suffix}",
            content=IDEA_NEW.replace("Pilot hunch", f"Pilot hunch {suffix}"),
        )
        for suffix in ("a", "b", "c")
    ]
    result, code = submit_plan(vault, _plan(vault, ops), now=NOW)
    assert code == 0
    assert [op["id"] for op in result["pending"]] == [op["id"] for op in ops]

    transcripts = tmp_path / "claude-projects"
    transcript = _write_transcript(
        transcripts,
        [{
            "uuid": MULTI_UUID,
            "type": "user",
            "message": {"role": "user", "content": f"{MULTI_QUOTE} in the saved ask."},
        }],
    )
    _trust_transcripts(monkeypatch, transcripts)
    source = f"claude-transcript:{transcript.relative_to(transcripts)}#{MULTI_UUID}"

    def approve(op_id: str, note: str) -> int:
        return main([
            "--root", str(root), "triage", "approve", op_id,
            "--note", note, "--owner-quote", MULTI_QUOTE, "--source", source,
        ])

    for op in ops:
        assert approve(op["id"], MULTI_NOTE) == 0
        record = _record(root, op["id"])
        assert record["status"] == "applied"
        assert record["decision"]["note"] == MULTI_NOTE
        evidence = record["decision"]["attestation"]
        assert evidence["source_ref"] == source
        assert evidence["owner_quote"] == MULTI_QUOTE
        assert evidence["channel"] == "claude-transcript"

    before = _snapshot(root)
    assert approve("op-multi-b", "ask:a-different-note") == 2
    captured = capsys.readouterr()
    assert "owner_attestation_replayed" in (captured.out + captured.err)
    assert _snapshot(root) == before
    assert _record(root, "op-multi-b")["decision"]["note"] == MULTI_NOTE


# Signed evidence stays one-time globally, even when a signed evidence_id
# happens to carry a source prefix. Signed payloads permit any nonblank
# evidence_id, so classification must use the explicit source schema
# (mode/source_ref), never the evidence_id prefix: two concurrent signed
# approvals that both pass the pre-lock check must still fail the
# lock-protected recheck on the second, distinct proposal.


@pytest.mark.parametrize(
    "evidence_id",
    [
        "claude-transcript:project/session.jsonl#22222222-2222-4222-8222-222222222222",
        "huddo:room-1/message-1",
    ],
)
def test_owner_attestation_signed_prefix_global_replay(
    open_vault: Vault, evidence_id: str
):
    from lexicon.triage.approval import approve as approve_record

    root = open_vault.root
    _build_vault(root)
    vault = _set_policy(root, None)
    ops = [
        _idea_op(
            f"op-signed-{suffix}",
            target=f"Sources/Ideas/acme/signed-hunch-{suffix}.md",
            summary=f"capture signed hunch {suffix}",
            content=IDEA_NEW.replace("Pilot hunch", f"Signed hunch {suffix}"),
        )
        for suffix in ("a", "b")
    ]
    result, code = submit_plan(vault, _plan(vault, ops), now=NOW)
    assert code == 0
    assert [op["id"] for op in result["pending"]] == [op["id"] for op in ops]

    signed = {
        "evidence_id": evidence_id,
        "approver": "verified-owner",
        "channel": "leader-chat",
        "owner_quote": MULTI_QUOTE,
        "owner_time": "2026-12-11T10:00:00+00:00",
        "key_id": "leader-key-1",
    }
    _result, code = approve_record(
        vault, "op-signed-a", "verified-owner", attestation=dict(signed)
    )
    assert code == 0
    assert _record(root, "op-signed-a")["status"] == "applied"

    before = _snapshot(root)
    with pytest.raises(LexiconError) as excinfo:
        approve_record(vault, "op-signed-b", "verified-owner", attestation=dict(signed))
    assert excinfo.value.code == "owner_attestation_replayed"
    assert _snapshot(root) == before
    assert _record(root, "op-signed-b")["status"] == "pending"
    assert _record(root, "op-signed-b")["decision"] is None


# Equivalent references to one source message share one replay identity:
# verification resolves relative, absolute, dot-segment, and symlink paths
# to the same transcript file, so retrying an approved proposal through
# any alias is still (source message, proposal ID) reuse. The original
# spelling stays in source_ref; the canonical identity persists beside it.


def test_owner_attestation_multi_id_alias_retry(
    open_vault: Vault, tmp_path: Path, monkeypatch, capsys
):
    root = open_vault.root
    _build_vault(root)
    vault = _set_policy(root, None)
    ops = [
        _idea_op(
            f"op-alias-{suffix}",
            target=f"Sources/Ideas/acme/alias-hunch-{suffix}.md",
            summary=f"capture alias hunch {suffix}",
            content=IDEA_NEW.replace("Pilot hunch", f"Alias hunch {suffix}"),
        )
        for suffix in ("a", "b", "c", "d")
    ]
    result, code = submit_plan(vault, _plan(vault, ops), now=NOW)
    assert code == 0
    assert [op["id"] for op in result["pending"]] == [op["id"] for op in ops]

    transcripts = tmp_path / "claude-projects"
    transcript = _write_transcript(
        transcripts,
        [{
            "uuid": MULTI_UUID,
            "type": "user",
            "message": {"role": "user", "content": f"{MULTI_QUOTE} in the saved ask."},
        }],
    )
    _trust_transcripts(monkeypatch, transcripts)
    relative_source = (
        f"claude-transcript:{transcript.relative_to(transcripts)}#{MULTI_UUID}"
    )
    absolute_source = f"claude-transcript:{transcript}#{MULTI_UUID}"
    dotted_source = f"claude-transcript:project/../project/./session.jsonl#{MULTI_UUID}"
    alias_link = transcripts / "alias-session.jsonl"
    alias_link.symlink_to(transcript)
    symlink_source = f"claude-transcript:{alias_link.name}#{MULTI_UUID}"
    canonical_key = f"claude-transcript:{transcript.resolve()}#{MULTI_UUID}"

    def approve(op_id: str, source: str, note: str = MULTI_NOTE) -> int:
        return main([
            "--root", str(root), "triage", "approve", op_id,
            "--note", note, "--owner-quote", MULTI_QUOTE, "--source", source,
        ])

    # One message, three spellings, three distinct proposals: each applies
    # and keeps the spelling its own call used.
    for op, source in zip(ops[:3], (relative_source, absolute_source, dotted_source)):
        assert approve(op["id"], source) == 0
        record = _record(root, op["id"])
        assert record["status"] == "applied"
        evidence = record["decision"]["attestation"]
        assert evidence["source_ref"] == source
        assert evidence["source_key"] == canonical_key
        assert evidence["owner_quote"] == MULTI_QUOTE

    # Retrying an approved proposal through an alias spelling is reuse of
    # the same (source message, proposal ID) pair: rejected, no write,
    # even with a different note.
    for op_id, source in (
        ("op-alias-a", absolute_source),
        ("op-alias-a", dotted_source),
        ("op-alias-b", relative_source),
        ("op-alias-b", symlink_source),
        ("op-alias-c", symlink_source),
    ):
        before = _snapshot(root)
        assert approve(op_id, source, note="ask:a-different-note") == 2
        captured = capsys.readouterr()
        assert "owner_attestation_replayed" in (captured.out + captured.err)
        assert _snapshot(root) == before
        assert _record(root, op_id)["decision"]["note"] == MULTI_NOTE
        assert _record(root, op_id)["status"] == "applied"

    # Records written before source_key existed carry only the original
    # spelling: the replay check derives the canonical identity from the
    # stored relative reference, so an alias retry still fails.
    from lexicon.triage.approval import approve as approve_record

    legacy = {
        "mode": "source",
        "evidence_id": relative_source,
        "source_ref": relative_source,
        "approver": "owner",
        "channel": "claude-transcript",
        "owner_quote": MULTI_QUOTE,
    }
    _result, code = approve_record(vault, "op-alias-d", "owner", attestation=dict(legacy))
    assert code == 0
    assert "source_key" not in _record(root, "op-alias-d")["decision"]["attestation"]

    before = _snapshot(root)
    assert approve("op-alias-d", symlink_source, note="ask:a-different-note") == 2
    captured = capsys.readouterr()
    assert "owner_attestation_replayed" in (captured.out + captured.err)
    assert _snapshot(root) == before
    assert _record(root, "op-alias-d")["status"] == "applied"
