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
from datetime import datetime, timezone
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.errors import LexiconError
from lexicon.lint import lint_paths
from lexicon.capture import capture as capture_note
from lexicon.capture.store import parse_frontmatter
from lexicon.triage import (
    apply_record,
    approve,
    build_queue,
    dedupe_pending,
    list_pending,
    load_records,
    reject,
    submit_plan,
    supersede,
    withdraw,
)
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


# ------------------------------------------- retired ideas (NOT-1148) ---

IDEA_TARGET = "Sources/Ideas/acme/seed.md"
LINKING_PATH = "Sources/Ideas/acme/related.md"
LINKING = (
    "---\narea: acme\ncreated: 2026-11-06\nstatus: seed\ntitle: Related hunch\n---\n"
    "\n# Related hunch\n\n"
    "Path [[Sources/Ideas/acme/seed]] and bare [[seed]] and alias "
    "[[seed|the widget hunch]] and headed [[seed#Why it matters|alias]].\n"
    "Unrelated [[log]] stays.\n"
    "`[[seed]]` in code stays.\n"
)
LINKING_REWRITTEN = (
    "---\narea: acme\ncreated: 2026-11-06\nstatus: seed\ntitle: Related hunch\n---\n"
    "\n# Related hunch\n\n"
    "Path Widget hunch and bare Widget hunch and alias "
    "Widget hunch and headed Widget hunch.\n"
    "Unrelated [[log]] stays.\n"
    "`[[seed]]` in code stays.\n"
)
UNTOUCHED_PATH = "Sources/Ideas/acme/other.md"
UNTOUCHED = (
    "---\narea: acme\ncreated: 2026-11-07\nstatus: planted\ntitle: Other hunch\n---\n"
    "\n# Other hunch\n\nThe other widget may carry half the quarter.\n"
)


def _idea_status_op(vault: Vault, op_id: str, status: str) -> dict:
    return {
        "id": op_id,
        "type": "idea_status",
        "summary": f"set the seed idea {status}",
        "sources": [CHAT_PATH],
        "target": IDEA_TARGET,
        "expected_revision": vault.revision(IDEA_TARGET),
        "status": status,
    }


def _submit_retired_pending(root: Path, vault: Vault, op_id: str = "op-retire-1") -> None:
    result, code = submit_plan(
        vault, _plan(vault, [_idea_status_op(vault, op_id, "retired")]), now=NOW
    )
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == [op_id]
    # Submission alone never deletes: the target is untouched while pending.
    assert "\nstatus: seed\n" in (root / IDEA_TARGET).read_text(encoding="utf-8")


def _unresolved_links(root: Path) -> set[tuple]:
    report = lint_paths(Vault(root))
    return {
        (issue["path"], issue["line"], issue["code"], issue["message"])
        for issue in report["errors"] + report["warnings"]
        if issue["code"] == "unresolved_link"
    }


def test_approve_retired_idea_deletes_rewrites_links_and_skips_frozen(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, LINKING_PATH, LINKING)
    _write(root, UNTOUCHED_PATH, UNTOUCHED)
    untouched_before = (root / UNTOUCHED_PATH).read_bytes()
    _write(
        root,
        CHAT_PATH,
        CHAT + "\nLater chat mentions [[seed]] and [[Sources/Ideas/acme/seed|alias]].\n",
    )
    chat_before = (root / CHAT_PATH).read_bytes()
    _submit_retired_pending(root, open_vault)
    _write(
        root,
        "Metadata/pending/op-other-1.json",
        '{"id": "op-other-1", "status": "pending", "note": "[[seed]]"}\n',
    )
    other_before = (root / "Metadata/pending/op-other-1.json").read_bytes()
    before = _unresolved_links(root)

    result, code = approve(open_vault, "op-retire-1", "owner", note="retired", now=NOW)

    assert code == 0
    assert result["ok"] is True
    assert result["applied_paths"][0] == IDEA_TARGET
    assert LINKING_PATH in result["applied_paths"]
    assert not (root / IDEA_TARGET).exists()
    assert (root / LINKING_PATH).read_text(encoding="utf-8") == LINKING_REWRITTEN
    # A separate idea with another status stays byte-for-byte unchanged.
    assert (root / UNTOUCHED_PATH).read_bytes() == untouched_before
    # Frozen audit trail: chat transcripts and pending JSON keep their
    # embedded references byte for byte.
    assert (root / CHAT_PATH).read_bytes() == chat_before
    assert (root / "Metadata/pending/op-other-1.json").read_bytes() == other_before
    # The proposal itself stays in Metadata/pending as the audit trail,
    # with its original payload and the normal applied decision.
    record = _record(root, "op-retire-1")
    assert record["id"] == "op-retire-1"
    assert record["payload"] == {"status": "retired"}
    assert record["status"] == "applied"
    assert record["decision"]["decision"] == "approved"
    assert record["result"]["applied_paths"][0] == IDEA_TARGET
    assert record["result"]["result_revision"] is None
    assert "+status: retired" in record["proposed_diff"]
    assert _unresolved_links(root) - before == set()


def test_approve_retired_idea_leaves_sibling_idea_with_other_status_untouched(
    open_vault: Vault,
):
    root = open_vault.root
    _build_vault(root)
    _write(root, LINKING_PATH, LINKING)
    _write(root, UNTOUCHED_PATH, UNTOUCHED)
    untouched_before = (root / UNTOUCHED_PATH).read_bytes()
    _submit_retired_pending(root, open_vault)

    result, code = approve(open_vault, "op-retire-1", "owner", now=NOW)

    assert code == 0 and result["ok"] is True
    assert not (root / IDEA_TARGET).exists()
    assert (root / LINKING_PATH).read_text(encoding="utf-8") == LINKING_REWRITTEN
    assert (root / UNTOUCHED_PATH).read_bytes() == untouched_before
    assert "\nstatus: planted\n" in (root / UNTOUCHED_PATH).read_text(encoding="utf-8")


def test_approve_retired_idea_single_git_commit(open_vault: Vault, monkeypatch):
    git = shutil.which("git")
    if git is None:  # pragma: no cover - CI always has git
        pytest.skip("git is not installed")
    root = open_vault.root
    _build_vault(root)
    _write(root, LINKING_PATH, LINKING)
    subprocess.run([git, "init", "-q"], cwd=root, check=True)
    subprocess.run([git, "add", "-A"], cwd=root, check=True)
    subprocess.run(
        [git, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "baseline"],
        cwd=root,
        check=True,
    )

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

    def _count() -> int:
        return int(
            subprocess.run(
                [git, "rev-list", "--count", "HEAD"],
                cwd=root,
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()
        )

    _submit_retired_pending(root, open_vault)
    before_count = _count()
    result, code = approve(open_vault, "op-retire-1", "owner", now=NOW)
    assert code == 0 and result["ok"] is True
    assert _count() == before_count + 1
    diff = subprocess.run(
        [git, "diff", "--name-status", "HEAD^", "HEAD"],
        cwd=root,
        check=True,
        text=True,
        capture_output=True,
    ).stdout.splitlines()
    assert f"D\t{IDEA_TARGET}" in diff
    assert f"M\t{record_rel('op-retire-1')}" in diff
    assert f"M\t{LINKING_PATH}" in diff
    committed = json.loads(
        subprocess.run(
            [git, "show", f"HEAD:{record_rel('op-retire-1')}"],
            cwd=root,
            check=True,
            text=True,
            capture_output=True,
        ).stdout
    )
    assert committed["id"] == "op-retire-1"
    assert committed["payload"] == {"status": "retired"}
    assert committed["status"] == "applied"
    assert committed["decision"]["decision"] == "approved"


def test_approve_retired_idea_ambiguous_bare_link_stays(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    # A second file with the same basename makes bare [[seed]] ambiguous;
    # lint semantics resolve it to nothing, so it must not be rewritten.
    _write(root, "Evidence/acme/seed.md", "# Other seed\n")
    _write(
        root,
        LINKING_PATH,
        "---\narea: acme\ncreated: 2026-11-06\nstatus: seed\ntitle: Related hunch\n---\n"
        "\n# Related hunch\n\n"
        "Path [[Sources/Ideas/acme/seed]] rewrites, bare [[seed]] stays, "
        "alias [[seed|alias]] stays.\n",
    )
    _submit_retired_pending(root, open_vault)
    result, code = approve(open_vault, "op-retire-1", "owner", now=NOW)
    assert code == 0
    assert not (root / IDEA_TARGET).exists()
    assert (root / "Evidence/acme/seed.md").read_text(encoding="utf-8") == "# Other seed\n"
    assert (root / LINKING_PATH).read_text(encoding="utf-8") == (
        "---\narea: acme\ncreated: 2026-11-06\nstatus: seed\ntitle: Related hunch\n---\n"
        "\n# Related hunch\n\n"
        "Path Widget hunch rewrites, bare [[seed]] stays, alias [[seed|alias]] stays.\n"
    )


def test_approve_retired_idea_title_falls_back_to_heading(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(
        root,
        IDEA_TARGET,
        "---\narea: acme\ncreated: 2026-11-05\nstatus: seed\n---\n"
        "\n# Heading-only hunch\n\nBody.\n",
    )
    _write(
        root,
        LINKING_PATH,
        "---\narea: acme\ncreated: 2026-11-06\nstatus: seed\ntitle: Related hunch\n---\n"
        "\n# Related hunch\n\nSee [[seed]].\n",
    )
    vault = Vault(root)
    _submit_retired_pending(root, vault)
    result, code = approve(vault, "op-retire-1", "owner", now=NOW)
    assert code == 0
    assert not (root / IDEA_TARGET).exists()
    assert (root / LINKING_PATH).read_text(encoding="utf-8").endswith("See Heading-only hunch.\n")


def test_approve_retired_idea_rewrites_link_after_commented_fence(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    # Lint masks HTML comments before fence and inline-code detection, so a
    # fence marker (or backtick) inside a comment is inert: the link below
    # the commented fence is live and must be rewritten, while the link in
    # inline code after a commented backtick stays inert.
    _write(
        root,
        LINKING_PATH,
        "---\narea: acme\ncreated: 2026-11-06\nstatus: seed\ntitle: Related hunch\n---\n"
        "\n# Related hunch\n\n"
        "`<!-- ` --> [[seed]] in code after a commented backtick stays.`\n"
        "<!--\n```\n-->\n"
        "See [[seed]].\n"
        "<!-- [[seed]] in a comment stays. -->\n"
        "```\n[[seed]] in a fence stays.\n```\n",
    )
    _submit_retired_pending(root, open_vault)
    before = _unresolved_links(root)

    result, code = approve(open_vault, "op-retire-1", "owner", now=NOW)

    assert code == 0 and result["ok"] is True
    assert LINKING_PATH in result["applied_paths"]
    assert not (root / IDEA_TARGET).exists()
    assert (root / LINKING_PATH).read_text(encoding="utf-8") == (
        "---\narea: acme\ncreated: 2026-11-06\nstatus: seed\ntitle: Related hunch\n---\n"
        "\n# Related hunch\n\n"
        "`<!-- ` --> [[seed]] in code after a commented backtick stays.`\n"
        "<!--\n```\n-->\n"
        "See Widget hunch.\n"
        "<!-- [[seed]] in a comment stays. -->\n"
        "```\n[[seed]] in a fence stays.\n```\n"
    )
    assert _unresolved_links(root) - before == set()


def test_approve_nonretired_idea_status_still_edits_frontmatter(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, LINKING_PATH, LINKING)
    linking_before = (root / LINKING_PATH).read_bytes()
    op = _idea_status_op(open_vault, "op-plant-1", "planted")
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-plant-1"]

    result, code = approve(open_vault, "op-plant-1", "owner", now=NOW)

    assert code == 0 and result["ok"] is True
    assert result["applied_paths"] == [IDEA_TARGET]
    updated = (root / IDEA_TARGET).read_text(encoding="utf-8")
    assert "\nstatus: planted\n" in updated
    assert "title: Widget hunch" in updated
    assert (root / LINKING_PATH).read_bytes() == linking_before
    record = _record(root, "op-plant-1")
    assert record["payload"] == {"status": "planted"}
    assert record["status"] == "applied"
    assert record["result"]["result_revision"] is not None


def test_reject_retired_idea_deletes_nothing(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, LINKING_PATH, LINKING)
    linking_before = (root / LINKING_PATH).read_bytes()
    _submit_retired_pending(root, open_vault)

    result, code = reject(open_vault, "op-retire-1", "owner", now=NOW)

    assert code == 0 and result["ok"] is True
    assert (root / IDEA_TARGET).read_text(encoding="utf-8") == IDEA_SEED
    assert (root / LINKING_PATH).read_bytes() == linking_before
    record = _record(root, "op-retire-1")
    assert record["status"] == "rejected"
    assert record["payload"] == {"status": "retired"}


def test_waiting_retirement_released_under_auto_approve_waits_for_own_approval(
    open_vault: Vault, monkeypatch
):
    git = shutil.which("git")
    if git is None:  # pragma: no cover - CI always has git
        pytest.skip("git is not installed")
    root = open_vault.root
    _build_vault(root)
    _write(root, LINKING_PATH, LINKING)
    vault = _set_policy(root, {"idea_status": "auto_approve"})
    subprocess.run([git, "init", "-q"], cwd=root, check=True)
    subprocess.run([git, "add", "-A"], cwd=root, check=True)
    subprocess.run(
        [git, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "baseline"],
        cwd=root,
        check=True,
    )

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

    def _count() -> int:
        return int(
            subprocess.run(
                [git, "rev-list", "--count", "HEAD"],
                cwd=root,
                check=True,
                text=True,
                capture_output=True,
            ).stdout.strip()
        )

    prereq = _synthesis_op(vault)
    retire = _idea_status_op(vault, "op-retire-1", "retired")
    retire["depends_on"] = ["op-syn-1"]
    result, code = submit_plan(vault, _plan(vault, [prereq, retire]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-syn-1"]
    assert [entry["id"] for entry in result["waiting"]] == ["op-retire-1"]
    before_links = _unresolved_links(root)

    # Approving the prerequisite releases the retirement under auto_approve,
    # but release alone never deletes: it waits for its own owner approval.
    result, code = approve(vault, "op-syn-1", "owner", now=NOW)
    assert code == 0 and result["ok"] is True
    assert "op-retire-1" in result["released"]
    assert _record(root, "op-retire-1")["status"] == "pending"
    assert (root / IDEA_TARGET).exists()

    before_count = _count()
    result, code = approve(vault, "op-retire-1", "owner", now=NOW)
    assert code == 0 and result["ok"] is True
    assert _count() == before_count + 1
    assert not (root / IDEA_TARGET).exists()
    assert (root / LINKING_PATH).read_text(encoding="utf-8") == LINKING_REWRITTEN
    record = _record(root, "op-retire-1")
    assert record["status"] == "applied"
    assert record["decision"]["decision"] == "approved"
    assert record["payload"] == {"status": "retired"}
    diff = subprocess.run(
        [git, "diff", "--name-status", "HEAD^", "HEAD"],
        cwd=root,
        check=True,
        text=True,
        capture_output=True,
    ).stdout.splitlines()
    assert f"D\t{IDEA_TARGET}" in diff
    assert f"M\t{record_rel('op-retire-1')}" in diff
    assert _unresolved_links(root) - before_links == set()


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

    def spy(vault: Vault, normalized: dict, existing: dict, **kwargs):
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
        return original(vault, normalized, existing, **kwargs)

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

    def slow_evaluate(vault: Vault, normalized: dict, existing: dict, **kwargs):
        time.sleep(0.2)
        return original(vault, normalized, existing, **kwargs)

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
    _ask(
        open_vault,
        ["op-syn-1"],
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
    _ask(vault, [op["id"] for op in ops])

    transcripts = tmp_path / "claude-projects"
    transcript = _write_transcript(
        transcripts,
        [{
            "uuid": MULTI_UUID,
            "type": "user",
            "timestamp": "2026-12-16T11:00:00Z",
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
    _ask(vault, [op["id"] for op in ops])

    transcripts = tmp_path / "claude-projects"
    transcript = _write_transcript(
        transcripts,
        [{
            "uuid": MULTI_UUID,
            "type": "user",
            "timestamp": "2026-12-16T11:00:00Z",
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
        "owner_time": "2026-12-16T11:00:00Z",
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


# ------------------------------------------- owner ask binds the reply ---
# Recording an ask on the pending record proves the verified owner reply
# answers that ask: approve/reject with --owner-quote/--source is refused
# when the record has no ask, or when the verified message is not later
# than the ask (equal counts as not later).

ASK_QUOTE = "Yes, decide this proposal."
ASK_UUID = "88888888-8888-4888-8888-888888888888"
ASK_AT = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)


def _ask(vault: Vault, ids: list[str], recommend: str = "approve") -> dict:
    from lexicon.triage.approval import record_ask

    result, code = record_ask(
        vault, ids, recommend, actor="leader-1", now=ASK_AT
    )
    assert code == 0
    return result


def _ask_transcript(tmp_path: Path, monkeypatch, owner_ts: str) -> str:
    transcripts = tmp_path / "claude-projects"
    transcript = _write_transcript(
        transcripts,
        [{
            "uuid": ASK_UUID,
            "type": "user",
            "timestamp": owner_ts,
            "message": {"role": "user", "content": ASK_QUOTE},
        }],
    )
    _trust_transcripts(monkeypatch, transcripts)
    return f"claude-transcript:{transcript.relative_to(transcripts)}#{ASK_UUID}"


def test_triage_ask_records_time_recommendation_actor_and_queue_shows_it(
    open_vault: Vault, capsys
):
    root = open_vault.root
    _pending_synthesis(root, open_vault)
    result = _ask(open_vault, ["op-syn-1"])
    assert result["asked"][0]["ask"] == {
        "at": ASK_AT.isoformat(),
        "recommend": "approve",
        "by": "leader-1",
    }
    expected = {"at": ASK_AT.isoformat(), "recommend": "approve", "by": "leader-1"}
    assert _record(root, "op-syn-1")["ask"] == expected
    item = [i for i in list_pending(open_vault)["items"] if i["id"] == "op-syn-1"][0]
    assert item["ask"] == expected
    queued = build_queue(open_vault)
    pending_item = [i for i in queued["pending_items"] if i["id"] == "op-syn-1"][0]
    assert pending_item["ask"] == expected

    assert main(["--root", str(root), "triage", "queue"]) == 0
    out = capsys.readouterr().out
    assert "op-syn-1" in out
    assert "recommend approve" in out
    assert "leader-1" in out

    # The CLI records the same shape with Lexicon's own clock and actor.
    assert main([
        "--root", str(root), "triage", "ask", "op-syn-1",
        "--recommend", "reject", "--actor", "leader-2",
    ]) == 0
    ask = _record(root, "op-syn-1")["ask"]
    assert ask["recommend"] == "reject"
    assert ask["by"] == "leader-2"
    assert ask["at"]  # stamped from the real clock


@pytest.mark.parametrize("verb", ["approve", "reject"])
def test_source_decision_without_ask_refused(
    open_vault: Vault, tmp_path: Path, monkeypatch, capsys, verb: str
):
    root = open_vault.root
    _pending_synthesis(root, open_vault)
    source = _ask_transcript(tmp_path, monkeypatch, "2026-12-16T11:00:00Z")

    assert main([
        "--root", str(root), "triage", verb, "op-syn-1",
        "--owner-quote", ASK_QUOTE, "--source", source,
    ]) == 2
    captured = capsys.readouterr()
    assert "owner_ask_missing" in (captured.out + captured.err)
    record = _record(root, "op-syn-1")
    assert record["status"] == "pending"
    assert record["decision"] is None


@pytest.mark.parametrize(
    "owner_ts", ["2026-12-16T09:59:59Z", "2026-12-16T10:00:00Z"]
)
def test_source_reply_not_later_than_ask_refused(
    open_vault: Vault, tmp_path: Path, monkeypatch, capsys, owner_ts: str
):
    root = open_vault.root
    _pending_synthesis(root, open_vault)
    _ask(open_vault, ["op-syn-1"])
    source = _ask_transcript(tmp_path, monkeypatch, owner_ts)

    assert main([
        "--root", str(root), "triage", "approve", "op-syn-1",
        "--owner-quote", ASK_QUOTE, "--source", source,
    ]) == 2
    captured = capsys.readouterr()
    assert "owner_reply_before_ask" in (captured.out + captured.err)
    record = _record(root, "op-syn-1")
    assert record["status"] == "pending"
    assert record["decision"] is None


@pytest.mark.parametrize(
    ("verb", "final_status"),
    [("approve", "applied"), ("reject", "rejected")],
)
def test_source_reply_after_ask_decides(
    open_vault: Vault, tmp_path: Path, monkeypatch, verb: str, final_status: str
):
    root = open_vault.root
    _pending_synthesis(root, open_vault)
    _ask(open_vault, ["op-syn-1"], recommend=verb)
    source = _ask_transcript(tmp_path, monkeypatch, "2026-12-16T10:00:01Z")

    assert main([
        "--root", str(root), "triage", verb, "op-syn-1",
        "--owner-quote", ASK_QUOTE, "--source", source,
    ]) == 0
    record = _record(root, "op-syn-1")
    assert record["status"] == final_status
    attestation = record["decision"]["attestation"]
    assert attestation["owner_time"] == "2026-12-16T10:00:01+00:00"


def test_new_revision_clears_ask(open_vault: Vault, tmp_path: Path, monkeypatch, capsys):
    root = open_vault.root
    _pending_synthesis(root, open_vault)
    _ask(open_vault, ["op-syn-1"])
    revised = _synthesis_op(
        open_vault,
        op_id="op-syn-2",
        content=SYNTHESIS_NEW.replace("pilot decision", "revised decision"),
    )
    result, code = submit_plan(open_vault, _plan(open_vault, [revised]), now=NOW)
    assert code == 0
    assert [op["id"] for op in result["pending"]] == ["op-syn-2"]
    assert _record(root, "op-syn-1")["status"] == "superseded"
    assert _record(root, "op-syn-2").get("ask") is None

    source = _ask_transcript(tmp_path, monkeypatch, "2026-12-16T11:00:00Z")
    assert main([
        "--root", str(root), "triage", "approve", "op-syn-2",
        "--owner-quote", ASK_QUOTE, "--source", source,
    ]) == 2
    captured = capsys.readouterr()
    assert "owner_ask_missing" in (captured.out + captured.err)
    assert _record(root, "op-syn-2")["status"] == "pending"


# ------------------------------------------- supersession and dedupe (NOT-1128) ---

SYNTHESIS_NEW_2 = (
    "---\narea: acme\nsynthesized: 2026-11-30\n---\n"
    "# Acme\n\nSecond read after the pilot decision, backed by [[log]].\n"
)
SUB_SYNTHESIS_PATH = "Synthesis/sub/acme.md"
SUB_SYNTHESIS = (
    "---\narea: acme\nsynthesized: 2026-11-20\n---\n"
    "# Sub\n\nCurrent sub read, backed by [[log]].\n"
)


def _craft_record(root: Path, op_id: str, **over: object) -> dict:
    """Write a synthetic record file directly (pre-existing queue state)."""
    record: dict = {
        "id": op_id,
        "plan_id": "plan-x",
        "area": "acme",
        "kind": "triage",
        "change_type": "synthesis_edit",
        "target": SYNTHESIS_PATH,
        "summary": f"proposal {op_id}",
        "sources": [CHAT_PATH],
        "plan_sources": [{"path": CHAT_PATH, "revision": None}],
        "expected_revision": None,
        "payload": {"content": SYNTHESIS_NEW},
        "proposed_diff": "diff",
        "prerequisites": [],
        "status": "pending",
        "decision": None,
        "result": None,
        "errors": [],
        "created_at": "2026-11-01T10:00:00+00:00",
        "updated_at": "2026-11-01T10:00:00+00:00",
    }
    record.update(over)
    _write(root, record_rel(op_id), json.dumps(record, indent=2) + "\n")
    return record


def _pending_ids(vault: Vault) -> list[str]:
    return [
        item["id"]
        for item in list_pending(vault)["items"]
        if item["status"] == "pending"
    ]


def test_new_pending_supersedes_older_pending_same_target(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    plan_a = _plan(open_vault, [_synthesis_op(open_vault, op_id="op-syn-a")])
    result_a, code_a = submit_plan(open_vault, plan_a, now=NOW)
    assert code_a == 0
    assert [op["id"] for op in result_a["pending"]] == ["op-syn-a"]

    plan_b = _plan(
        open_vault,
        [_synthesis_op(open_vault, op_id="op-syn-b", content=SYNTHESIS_NEW_2)],
        plan_id="plan-2",
    )
    result_b, code_b = submit_plan(open_vault, plan_b, now=NOW)
    assert code_b == 0
    assert [op["id"] for op in result_b["pending"]] == ["op-syn-b"]
    assert [(op["id"], op["superseded_by"]) for op in result_b["superseded"]] == [
        ("op-syn-a", "op-syn-b")
    ]

    record_a = _record(root, "op-syn-a")
    assert record_a["status"] == "superseded"
    assert record_a["superseded_by"] == "op-syn-b"
    assert record_a["superseded_at"]
    assert record_a["decision"] is None
    assert _record(root, "op-syn-b")["status"] == "pending"
    assert _pending_ids(open_vault) == ["op-syn-b"]

    listed_all = {item["id"]: item for item in list_pending(open_vault, include_all=True)["items"]}
    assert listed_all["op-syn-a"]["status"] == "superseded"
    assert listed_all["op-syn-a"]["superseded_by"] == "op-syn-b"

    recap = (root / "Metadata/recap/acme/2026-11.md").read_text(encoding="utf-8")
    assert "Superseded:" in recap
    assert "op-syn-a" in recap and "op-syn-b" in recap

    # Neither decision can apply either diff through a stale ID.
    decided, code = approve(open_vault, "op-syn-a", decided_by="owner")
    assert code == 1
    assert decided["status"] == "superseded"
    assert decided["error"]["code"] == "not_pending"
    decided, code = reject(open_vault, "op-syn-a", decided_by="owner")
    assert code == 1
    assert decided["error"]["code"] == "not_pending"
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_ACME
    assert _record(root, "op-syn-a")["status"] == "superseded"

    decided, code = approve(open_vault, "op-syn-b", decided_by="owner")
    assert code == 0
    assert decided["status"] == "applied"
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_NEW_2


def test_supersession_leaves_other_target_and_decided_records(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, SUB_SYNTHESIS_PATH, SUB_SYNTHESIS)
    applied = _craft_record(
        root,
        "op-applied",
        status="applied",
        decision={"decision": "approved", "by": "owner", "at": "2026-11-01T11:00:00+00:00", "note": None},
        result={"applied_paths": [SYNTHESIS_PATH], "result_revision": "sha256:x"},
    )
    plan_sub = _plan(
        open_vault,
        [_synthesis_op(
            open_vault, op_id="op-sub-1", target=SUB_SYNTHESIS_PATH,
            expected_revision=open_vault.revision(SUB_SYNTHESIS_PATH),
            content=SYNTHESIS_NEW,
        )],
        plan_id="plan-sub",
    )
    _result, code = submit_plan(open_vault, plan_sub, now=NOW)
    assert code == 0
    result_a, _ = submit_plan(
        open_vault, _plan(open_vault, [_synthesis_op(open_vault, op_id="op-syn-a")], plan_id="plan-a"), now=NOW
    )
    assert [op["id"] for op in result_a["pending"]] == ["op-syn-a"]
    result_b, code_b = submit_plan(
        open_vault,
        _plan(
            open_vault,
            [_synthesis_op(open_vault, op_id="op-syn-b", content=SYNTHESIS_NEW_2)],
            plan_id="plan-b",
        ),
        now=NOW,
    )
    assert code_b == 0
    assert [op["id"] for op in result_b["superseded"]] == ["op-syn-a"]
    # Same basename in a different directory stays pending; the applied
    # record sharing the superseded target is byte-identical.
    assert _record(root, "op-sub-1")["status"] == "pending"
    assert "superseded_by" not in _record(root, "op-sub-1")
    assert _record(root, "op-applied") == applied


def test_submit_supersedes_multiple_older_and_preserves_waiting(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _craft_record(root, "op-old-1", created_at="2026-11-01T10:00:00+00:00")
    _craft_record(root, "op-old-2", created_at="2026-11-02T10:00:00+00:00")
    waiting = _craft_record(
        root, "op-wait", status="waiting", prerequisites=["op-old-1"],
        created_at="2026-11-03T10:00:00+00:00",
    )
    rejected = _craft_record(
        root,
        "op-rej",
        status="rejected",
        decision={"decision": "rejected", "by": "owner", "at": "2026-11-03T11:00:00+00:00", "note": None},
    )
    result, code = submit_plan(
        open_vault,
        _plan(open_vault, [_synthesis_op(open_vault, op_id="op-syn-b", content=SYNTHESIS_NEW_2)]),
        now=NOW,
    )
    assert code == 0
    assert {op["id"] for op in result["superseded"]} == {"op-old-1", "op-old-2"}
    assert {op["superseded_by"] for op in result["superseded"]} == {"op-syn-b"}
    assert _record(root, "op-old-1")["status"] == "superseded"
    assert _record(root, "op-old-2")["superseded_by"] == "op-syn-b"
    assert _record(root, "op-wait") == waiting
    assert _record(root, "op-rej") == rejected
    assert _pending_ids(open_vault) == ["op-syn-b"]


def test_same_plan_collision_keeps_last_pending(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    plan = _plan(
        open_vault,
        [
            _synthesis_op(open_vault, op_id="op-syn-a"),
            _synthesis_op(open_vault, op_id="op-syn-b", content=SYNTHESIS_NEW_2),
        ],
    )
    result, code = submit_plan(open_vault, plan, now=NOW)
    assert code == 0
    assert [op["id"] for op in result["pending"]] == ["op-syn-b"]
    assert [(op["id"], op["superseded_by"]) for op in result["superseded"]] == [
        ("op-syn-a", "op-syn-b")
    ]
    assert _record(root, "op-syn-a")["status"] == "superseded"
    assert _record(root, "op-syn-b")["status"] == "pending"
    assert _pending_ids(open_vault) == ["op-syn-b"]


def test_replay_of_superseded_does_not_revive(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    plan_a = _plan(open_vault, [_synthesis_op(open_vault, op_id="op-syn-a")])
    plan_b = _plan(
        open_vault,
        [_synthesis_op(open_vault, op_id="op-syn-b", content=SYNTHESIS_NEW_2)],
        plan_id="plan-2",
    )
    submit_plan(open_vault, plan_a, now=NOW)
    submit_plan(open_vault, plan_b, now=NOW)
    before = _snapshot(root)

    replay_a, code_a = submit_plan(open_vault, plan_a, now=datetime(2026, 12, 1, 9, 0))
    assert code_a == 0
    assert [op["id"] for op in replay_a["superseded"]] == ["op-syn-a"]
    assert _snapshot(root) == before
    assert _record(root, "op-syn-a")["status"] == "superseded"
    assert _pending_ids(open_vault) == ["op-syn-b"]

    replay_b, code_b = submit_plan(open_vault, plan_b, now=datetime(2026, 12, 1, 9, 5))
    assert code_b == 0
    assert _snapshot(root) == before
    assert _pending_ids(open_vault) == ["op-syn-b"]


def test_stale_or_invalid_replacement_does_not_supersede(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    submit_plan(
        open_vault, _plan(open_vault, [_synthesis_op(open_vault, op_id="op-syn-a")]), now=NOW
    )
    stale_plan = _plan(
        open_vault,
        [_synthesis_op(
            open_vault, op_id="op-syn-stale", content=SYNTHESIS_NEW_2,
            expected_revision="sha256:" + "0" * 64,
        )],
        plan_id="plan-stale",
    )
    result, code = submit_plan(open_vault, stale_plan, now=NOW)
    assert code == 1
    assert [op["id"] for op in result["stale"]] == ["op-syn-stale"]
    assert _record(root, "op-syn-a")["status"] == "pending"

    invalid_plan = _plan(
        open_vault,
        [_synthesis_op(open_vault, op_id="op-syn-inv", content=SYNTHESIS_NEW_2, sources=[])],
        plan_id="plan-invalid",
    )
    result, code = submit_plan(open_vault, invalid_plan, now=NOW)
    assert code == 1
    assert [op["id"] for op in result["invalid"]] == ["op-syn-inv"]
    assert _record(root, "op-syn-a")["status"] == "pending"
    assert _pending_ids(open_vault) == ["op-syn-a"]


def test_failed_write_preserves_prior_pending_set(open_vault: Vault, monkeypatch):
    from lexicon.writes import WriteSession

    root = open_vault.root
    _build_vault(root)
    submit_plan(
        open_vault, _plan(open_vault, [_synthesis_op(open_vault, op_id="op-syn-a")]), now=NOW
    )
    original = WriteSession.write_text

    def failing_write(self, rel, text):
        if str(rel) == record_rel("op-syn-a"):
            raise OSError("simulated write failure")
        return original(self, rel, text)

    monkeypatch.setattr(WriteSession, "write_text", failing_write)
    plan_b = _plan(
        open_vault,
        [_synthesis_op(open_vault, op_id="op-syn-b", content=SYNTHESIS_NEW_2)],
        plan_id="plan-2",
    )
    with pytest.raises(OSError, match="simulated write failure"):
        submit_plan(open_vault, plan_b, now=NOW)
    assert _record(root, "op-syn-a")["status"] == "pending"
    assert not (root / record_rel("op-syn-b")).exists()
    assert _pending_ids(open_vault) == ["op-syn-a"]


def test_dedupe_preview_apply_and_second_apply_noop(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _craft_record(root, "op-d1", created_at="2026-11-01T10:00:00+00:00")
    _craft_record(root, "op-d2", created_at="2026-11-02T10:00:00+00:00")
    _craft_record(root, "op-d3", created_at="2026-11-03T10:00:00+00:00")
    direction = "Synthesis/Direction/acme.md"
    _craft_record(
        root, "op-e0", target="./Synthesis/Direction/acme.md",
        change_type="direction_edit", created_at="2026-10-01T10:00:00+00:00",
    )
    _craft_record(
        root, "op-e1", target=direction, change_type="direction_edit",
        created_at="2026-11-01T12:00:00+02:00",
    )
    _craft_record(
        root, "op-e2", target=direction, change_type="direction_edit",
        created_at="2026-11-01T10:00:00+00:00",
    )
    _craft_record(
        root, "op-single", target="Synthesis/Objectives.md",
        change_type="objectives_edit",
    )
    waiting = _craft_record(
        root, "op-w1", status="waiting", prerequisites=["op-d1"],
        created_at="2026-12-01T10:00:00+00:00",
    )
    review = _craft_record(
        root, "op-r1", kind="review", created_at="2026-12-02T10:00:00+00:00"
    )
    applied = _craft_record(
        root,
        "op-applied",
        status="applied",
        decision={"decision": "approved", "by": "owner", "at": "2026-11-01T11:00:00+00:00", "note": None},
        result={"applied_paths": [SYNTHESIS_PATH], "result_revision": "sha256:x"},
    )

    before = _snapshot(root)
    preview, code = dedupe_pending(open_vault, now=NOW)
    assert code == 0
    assert preview["dry_run"] is True
    assert preview["pending_before"] == 7
    assert preview["pending_after"] == 3
    assert preview["superseded_count"] == 4
    assert preview["duplicate_groups_before"] == 2
    assert preview["superseded_ids"] == ["op-d1", "op-d2", "op-e0", "op-e1"]
    groups = {group["target"]: group for group in preview["groups"]}
    assert groups[SYNTHESIS_PATH]["keep"] == "op-d3"
    assert groups[SYNTHESIS_PATH]["supersede"] == ["op-d1", "op-d2"]
    # Canonical targets group together; the equal-instant tie keeps op-e2.
    assert groups[direction]["keep"] == "op-e2"
    assert groups[direction]["supersede"] == ["op-e0", "op-e1"]
    assert _snapshot(root) == before

    applied_result, code = dedupe_pending(open_vault, apply=True, now=NOW)
    assert code == 0
    assert applied_result["dry_run"] is False
    assert applied_result["pending_after"] == 3
    assert applied_result["superseded_ids"] == preview["superseded_ids"]
    for op_id, keeper in (
        ("op-d1", "op-d3"), ("op-d2", "op-d3"),
        ("op-e0", "op-e2"), ("op-e1", "op-e2"),
    ):
        record = _record(root, op_id)
        assert record["status"] == "superseded"
        assert record["superseded_by"] == keeper
        assert record["superseded_at"]
    assert _record(root, "op-d3")["status"] == "pending"
    assert _record(root, "op-e2")["status"] == "pending"
    assert _record(root, "op-single")["status"] == "pending"
    assert _record(root, "op-w1") == waiting
    assert _record(root, "op-r1") == review
    assert _record(root, "op-applied") == applied

    after = _snapshot(root)
    for rel, data in after.items():
        if not rel.startswith("Metadata/"):
            assert before[rel] == data

    preview2, _ = dedupe_pending(open_vault, now=NOW)
    assert preview2["superseded_count"] == 0
    assert preview2["groups"] == []
    assert preview2["pending_before"] == 3
    second, code = dedupe_pending(open_vault, apply=True, now=NOW)
    assert code == 0
    assert second["superseded_count"] == 0
    assert second["changed_paths"] == []
    assert _snapshot(root) == after


def test_cli_dedupe_dry_run_then_apply(open_vault: Vault, capsys):
    root = open_vault.root
    _build_vault(root)
    _craft_record(root, "op-d1", created_at="2026-11-01T10:00:00+00:00")
    _craft_record(root, "op-d2", created_at="2026-11-02T10:00:00+00:00")

    assert main(["--root", str(root), "--json", "triage", "dedupe"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert payload["superseded_count"] == 1
    assert payload["pending_before"] == 2
    assert _record(root, "op-d1")["status"] == "pending"

    assert main(["--root", str(root), "triage", "dedupe", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "triage dedupe (applied)" in out
    assert "op-d1" in out and "op-d2" in out
    assert _record(root, "op-d1")["status"] == "superseded"
    assert _record(root, "op-d1")["superseded_by"] == "op-d2"
    assert _pending_ids(open_vault) == ["op-d2"]


def test_submit_via_symlink_alias_supersedes_real_target(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    submit_plan(
        open_vault, _plan(open_vault, [_synthesis_op(open_vault, op_id="op-syn-a")]), now=NOW
    )

    # An in-vault symlink alias for the same file: proposals recorded
    # against either spelling target one physical file.
    (root / "Synthesis/alias.md").symlink_to("acme.md")
    assert open_vault.canonical_rel("Synthesis/alias.md") == SYNTHESIS_PATH

    plan_b = _plan(
        open_vault,
        [_synthesis_op(
            open_vault, op_id="op-syn-b", target="Synthesis/alias.md",
            expected_revision=open_vault.revision("Synthesis/alias.md"),
            content=SYNTHESIS_NEW_2,
        )],
        plan_id="plan-2",
    )
    result_b, code_b = submit_plan(open_vault, plan_b, now=NOW)
    assert code_b == 0
    assert [op["id"] for op in result_b["pending"]] == ["op-syn-b"]
    assert [(op["id"], op["superseded_by"]) for op in result_b["superseded"]] == [
        ("op-syn-a", "op-syn-b")
    ]
    # Audit output and records keep each proposal's original target.
    assert result_b["superseded"][0]["target"] == SYNTHESIS_PATH
    record_a = _record(root, "op-syn-a")
    assert record_a["status"] == "superseded"
    assert record_a["superseded_by"] == "op-syn-b"
    assert record_a["target"] == SYNTHESIS_PATH
    assert _record(root, "op-syn-b")["target"] == "Synthesis/alias.md"
    assert _pending_ids(open_vault) == ["op-syn-b"]

    recap = (root / "Metadata/recap/acme/2026-11.md").read_text(encoding="utf-8")
    assert f"`{SYNTHESIS_PATH}`" in recap
    assert "`Synthesis/alias.md`" in recap

    decided, code = approve(open_vault, "op-syn-a", decided_by="owner")
    assert code == 1
    assert decided["error"]["code"] == "not_pending"
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_ACME

    decided, code = approve(open_vault, "op-syn-b", decided_by="owner")
    assert code == 0
    assert decided["status"] == "applied"
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_NEW_2
    assert (root / "Synthesis/alias.md").is_symlink()


def test_dedupe_groups_in_vault_symlink_alias(open_vault: Vault, capsys):
    from lexicon.triage.dedupe import canonical_target

    root = open_vault.root
    _build_vault(root)
    _write(root, SUB_SYNTHESIS_PATH, SUB_SYNTHESIS)
    # ``Alias/`` is a symlink to ``Synthesis/`` inside the vault, so
    # ``Alias/acme.md`` and ``Synthesis/acme.md`` are the same file.
    (root / "Alias").symlink_to(root / "Synthesis", target_is_directory=True)
    assert canonical_target({"target": "Alias/acme.md"}, open_vault) == SYNTHESIS_PATH
    assert canonical_target({"target": "Alias/acme.md"}) == "Alias/acme.md"

    _craft_record(
        root, "op-alias-old", target="Alias/acme.md",
        created_at="2026-11-01T10:00:00+00:00",
    )
    _craft_record(root, "op-real-new", created_at="2026-11-02T10:00:00+00:00")
    sub = _craft_record(
        root, "op-sub-1", target=SUB_SYNTHESIS_PATH,
        created_at="2026-11-03T10:00:00+00:00",
    )

    before = _snapshot(root)
    preview, code = dedupe_pending(open_vault, now=NOW)
    assert code == 0
    assert preview["pending_before"] == 3
    assert preview["superseded_count"] == 1
    assert preview["duplicate_groups_before"] == 1
    group = preview["groups"][0]
    assert group["target"] == SYNTHESIS_PATH
    assert group["targets"] == ["Alias/acme.md", SYNTHESIS_PATH]
    assert group["keep"] == "op-real-new"
    assert group["supersede"] == ["op-alias-old"]
    assert _snapshot(root) == before

    assert main(["--root", str(root), "triage", "dedupe"]) == 0
    out = capsys.readouterr().out
    assert "(also as Alias/acme.md)" in out
    assert _snapshot(root) == before

    applied_result, code = dedupe_pending(open_vault, apply=True, now=NOW)
    assert code == 0
    assert applied_result["superseded_ids"] == ["op-alias-old"]
    record_old = _record(root, "op-alias-old")
    assert record_old["status"] == "superseded"
    assert record_old["superseded_by"] == "op-real-new"
    assert record_old["target"] == "Alias/acme.md"
    assert _record(root, "op-real-new")["status"] == "pending"
    assert _record(root, "op-sub-1") == sub
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_ACME
    assert set(_pending_ids(open_vault)) == {"op-real-new", "op-sub-1"}

    after = _snapshot(root)
    second, code = dedupe_pending(open_vault, apply=True, now=NOW)
    assert code == 0
    assert second["superseded_count"] == 0
    assert _snapshot(root) == after


def test_explicit_supersede_by_applied_replacement_different_target(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    direction = "Synthesis/Direction/acme.md"
    _craft_record(
        root,
        "op-applied",
        target=direction,
        change_type="direction_edit",
        status="applied",
        decision={"decision": "approved", "by": "owner", "at": "2026-11-25T11:00:00+00:00", "note": None},
        result={"applied_paths": [direction], "result_revision": "sha256:x"},
    )
    _craft_record(root, "op-dup", created_at="2026-11-01T10:00:00+00:00")
    assert _pending_ids(open_vault) == ["op-dup"]
    # Mechanical dedupe cannot see this pair: the targets differ.
    preview, _ = dedupe_pending(open_vault, now=NOW)
    assert preview["superseded_count"] == 0
    listed_before = {
        item["id"]: item for item in list_pending(open_vault, include_all=True)["items"]
    }
    assert listed_before["op-dup"]["status"] == "pending"
    assert listed_before["op-dup"]["superseded_by"] is None
    assert listed_before["op-applied"]["status"] == "applied"
    assert listed_before["op-applied"]["target"] == direction

    result, code = supersede(
        open_vault, "op-dup", "owner", "op-applied",
        note="covered by the applied replacement", now=NOW,
    )
    assert code == 0
    assert result["ok"] is True
    assert result["status"] == "superseded"
    assert result["superseded_by"] == "op-applied"

    record = _record(root, "op-dup")
    assert record["status"] == "superseded"
    assert record["superseded_by"] == "op-applied"
    assert record["superseded_at"]
    assert record["superseded_reason"] == "covered by the applied replacement"
    assert record["target"] == SYNTHESIS_PATH
    assert record["decision"]["decision"] == "superseded"
    assert record["decision"]["by"] == "owner"
    assert record["decision"]["note"] == "covered by the applied replacement"

    assert _pending_ids(open_vault) == []
    listed_all = {
        item["id"]: item for item in list_pending(open_vault, include_all=True)["items"]
    }
    assert listed_all["op-dup"]["status"] == "superseded"
    assert listed_all["op-dup"]["superseded_by"] == "op-applied"
    assert listed_all["op-dup"]["superseded_reason"] == "covered by the applied replacement"
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_ACME
    recap = (root / "Metadata/recap/acme/2026-11.md").read_text(encoding="utf-8")
    assert "superseded op-dup by op-applied by owner" in recap
    assert "covered by the applied replacement" in recap

    # The duplicate can no longer be applied through either decision.
    decided, code = approve(open_vault, "op-dup", decided_by="owner")
    assert code == 1
    assert decided["error"]["code"] == "not_pending"
    decided, code = reject(open_vault, "op-dup", decided_by="owner")
    assert code == 1
    assert decided["error"]["code"] == "not_pending"
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_ACME

    # A retry is harmless; a different replacement never rewrites history.
    after = _snapshot(root)
    retry, code = supersede(
        open_vault, "op-dup", "owner", "op-applied",
        note="covered by the applied replacement", now=NOW,
    )
    assert code == 0
    assert retry["status"] == "superseded"
    assert retry["log_path"] is None
    assert _snapshot(root) == after
    _craft_record(
        root,
        "op-other-applied",
        target=direction,
        change_type="direction_edit",
        status="applied",
        decision={"decision": "approved", "by": "owner", "at": "2026-11-26T11:00:00+00:00", "note": None},
        result={"applied_paths": [direction], "result_revision": "sha256:y"},
    )
    with pytest.raises(LexiconError) as raised:
        supersede(open_vault, "op-dup", "owner", "op-other-applied", now=NOW)
    assert raised.value.code == "already_superseded"
    assert _record(root, "op-dup")["superseded_by"] == "op-applied"


def test_explicit_supersede_unverified_replacement_changes_nothing(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    direction = "Synthesis/Direction/acme.md"
    _craft_record(root, "op-dup", created_at="2026-11-01T10:00:00+00:00")
    _craft_record(
        root, "op-unapplied", target=direction, change_type="direction_edit",
        created_at="2026-11-02T10:00:00+00:00",
    )
    waiting = _craft_record(
        root, "op-wait", status="waiting", prerequisites=["op-dup"],
        created_at="2026-11-03T10:00:00+00:00",
    )
    before = _snapshot(root)

    with pytest.raises(LexiconError) as raised:
        supersede(open_vault, "op-dup", "owner", "op-missing", now=NOW)
    assert raised.value.code == "replacement_not_found"
    assert _snapshot(root) == before

    with pytest.raises(LexiconError) as raised:
        supersede(open_vault, "op-dup", "owner", "op-unapplied", now=NOW)
    assert raised.value.code == "replacement_not_applied"
    assert _snapshot(root) == before

    with pytest.raises(LexiconError) as raised:
        supersede(open_vault, "op-dup", "owner", "op-dup", now=NOW)
    assert raised.value.code == "invalid_replacement"
    assert _snapshot(root) == before
    assert _record(root, "op-dup")["status"] == "pending"

    # A waiting record is never superseded explicitly, and its dependency
    # on the still-pending duplicate is untouched.
    applied = _craft_record(
        root,
        "op-applied",
        target=direction,
        change_type="direction_edit",
        status="applied",
        decision={"decision": "approved", "by": "owner", "at": "2026-11-25T11:00:00+00:00", "note": None},
        result={"applied_paths": [direction], "result_revision": "sha256:x"},
    )
    result, code = supersede(open_vault, "op-wait", "owner", "op-applied", now=NOW)
    assert code == 1
    assert result["error"]["code"] == "not_pending"
    assert _record(root, "op-wait") == waiting
    assert _record(root, "op-applied") == applied
    assert _record(root, "op-dup")["status"] == "pending"


def test_explicit_supersede_unrelated_applied_replacement_while_pending(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    direction = "Synthesis/Direction/acme.md"
    decision = {
        "decision": "approved",
        "by": "owner",
        "at": "2026-11-25T11:00:00+00:00",
        "note": None,
    }
    applied_result = {"applied_paths": [direction], "result_revision": "sha256:x"}
    _craft_record(
        root, "op-applied", target=direction, change_type="direction_edit",
        status="applied", decision=decision, result=applied_result,
    )
    _craft_record(root, "op-dup", created_at="2026-11-01T10:00:00+00:00")
    # Applied but unrelated: each shares the duplicate's defaults except
    # one link — area, kind, or any shared source/plan.
    _craft_record(
        root, "op-other-area", area="other", target=direction,
        change_type="direction_edit", status="applied",
        decision=decision, result=applied_result,
    )
    _craft_record(
        root, "op-other-kind", kind="review", target=direction,
        change_type="direction_edit", status="applied",
        decision=decision, result=applied_result,
    )
    _craft_record(
        root, "op-no-link", plan_id="plan-other",
        sources=["Sources/Chats/openai/other-chat.md"], target=direction,
        change_type="direction_edit", status="applied",
        decision=decision, result=applied_result,
    )

    # Pre-change views: the duplicate is the only pending item, and the
    # all-record view shows every candidate replacement already applied.
    assert _pending_ids(open_vault) == ["op-dup"]
    listed_before = {
        item["id"]: item for item in list_pending(open_vault, include_all=True)["items"]
    }
    assert listed_before["op-dup"]["status"] == "pending"
    assert listed_before["op-dup"]["superseded_by"] is None
    for replacement_id in ("op-applied", "op-other-area", "op-other-kind", "op-no-link"):
        assert listed_before[replacement_id]["status"] == "applied"

    before = _snapshot(root)
    for replacement_id in ("op-other-area", "op-other-kind", "op-no-link"):
        with pytest.raises(LexiconError) as raised:
            supersede(open_vault, "op-dup", "owner", replacement_id, now=NOW)
        assert raised.value.code == "unrelated_replacement"
        assert _snapshot(root) == before
        assert _pending_ids(open_vault) == ["op-dup"]
        listed = {
            item["id"]: item for item in list_pending(open_vault, include_all=True)["items"]
        }
        assert listed["op-dup"]["status"] == "pending"
        assert listed["op-dup"]["superseded_by"] is None
        assert _record(root, "op-dup")["status"] == "pending"

    # The related applied replacement still supersedes the duplicate.
    result, code = supersede(
        open_vault, "op-dup", "owner", "op-applied",
        note="covered by the applied replacement", now=NOW,
    )
    assert code == 0
    assert result["status"] == "superseded"
    assert _pending_ids(open_vault) == []
    listed_after = {
        item["id"]: item for item in list_pending(open_vault, include_all=True)["items"]
    }
    assert listed_after["op-dup"]["status"] == "superseded"
    assert listed_after["op-dup"]["superseded_by"] == "op-applied"
    assert listed_after["op-dup"]["superseded_reason"] == "covered by the applied replacement"


def test_explicit_supersede_attestation_binds_replacement(open_vault: Vault):
    # Both applied records are related to the duplicate, so only the
    # attestation binding distinguishes evidence issued for one from a
    # supersession naming the other.
    root = open_vault.root
    _build_vault(root)
    direction = "Synthesis/Direction/acme.md"
    decision = {
        "decision": "approved",
        "by": "owner",
        "at": "2026-11-25T11:00:00+00:00",
        "note": None,
    }
    applied_result = {"applied_paths": [direction], "result_revision": "sha256:x"}
    _craft_record(
        root, "op-applied", target=direction, change_type="direction_edit",
        status="applied", decision=decision, result=applied_result,
    )
    _craft_record(
        root, "op-other-applied", target=direction, change_type="direction_edit",
        status="applied", decision=decision, result=applied_result,
    )
    _craft_record(root, "op-dup", created_at="2026-11-01T10:00:00+00:00")
    before = _snapshot(root)
    bound_for_applied = {
        "evidence_id": "ev-for-applied",
        "approver": "owner",
        "channel": "leader-chat",
        "owner_quote": "supersede by the applied replacement",
        "owner_time": "2026-11-30T15:04:00+00:00",
        "replacement_id": "op-applied",
    }

    with pytest.raises(LexiconError) as raised:
        supersede(
            open_vault, "op-dup", "owner", "op-other-applied", now=NOW,
            attestation=dict(bound_for_applied),
        )
    assert raised.value.code == "invalid_owner_attestation"
    assert _snapshot(root) == before
    assert _record(root, "op-dup")["status"] == "pending"

    unbound = dict(bound_for_applied, evidence_id="ev-unbound")
    del unbound["replacement_id"]
    with pytest.raises(LexiconError) as raised:
        supersede(
            open_vault, "op-dup", "owner", "op-applied", now=NOW,
            attestation=unbound,
        )
    assert raised.value.code == "invalid_owner_attestation"
    assert _snapshot(root) == before
    assert _record(root, "op-dup")["status"] == "pending"

    result, code = supersede(
        open_vault, "op-dup", "owner", "op-applied", now=NOW,
        attestation=dict(bound_for_applied, evidence_id="ev-for-applied-ok"),
    )
    assert code == 0
    assert result["superseded_by"] == "op-applied"
    record = _record(root, "op-dup")
    assert record["status"] == "superseded"
    assert record["decision"]["attestation"]["replacement_id"] == "op-applied"


# ------------------------------------------- note retirement (NOT-1153) ---
# One owner approval retires an exact reviewed set of Markdown notes
# anywhere in the vault: a single note or a batch, under one pending ID
# and one attestation. Protected trees, escaping paths, and stale
# members leave every note intact.


def _retire_op(vault: Vault, op_id: str, targets: list[str], **over: object) -> dict:
    """A note_retire op: single form for one target, batch form for many."""
    op: dict = {
        "id": op_id,
        "type": "note_retire",
        "summary": "retire obsolete notes",
        "sources": [CHAT_PATH],
    }
    if len(targets) == 1:
        op["target"] = targets[0]
        op["expected_revision"] = vault.revision(targets[0])
    else:
        op["targets"] = list(targets)
        op["expected_revisions"] = [vault.revision(t) for t in targets]
    op.update(over)
    return op


def _submit_retire_pending(
    root: Path, vault: Vault, op_id: str, targets: list[str]
) -> dict:
    result, code = submit_plan(
        vault, _plan(vault, [_retire_op(vault, op_id, targets)]), now=NOW
    )
    assert code == 0, result
    assert [entry["id"] for entry in result["pending"]] == [op_id]
    record = _record(root, op_id)
    assert record["change_type"] == "note_retire"
    assert record["payload"]["targets"] == targets
    assert record["targets"] == targets
    assert record["target_count"] == len(targets)
    return record


RETIRE_NOTE = (
    "---\narea: acme\ncreated: 2026-11-01\ntitle: Old note\n---\n"
    "\n# Old note\n\nObsolete body.\n"
)


@pytest.mark.parametrize(
    "rel",
    [
        "root-note.md",
        "deep/nested/note.md",
        "Sources/Chats/openai/extra-chat.md",
        "Archive/old.md",
        "Clippings/clip.md",
        "Sources/Clippings/acme/clip.md",
        "Sources/Reference/ref.md",
        "Evidence/acme/extra.md",
        "Sources/Ideas/acme/extra-idea.md",
    ],
)
def test_retire_parameterized_paths_become_pending(open_vault: Vault, rel: str):
    root = open_vault.root
    _build_vault(root)
    _write(root, rel, RETIRE_NOTE)
    before = (root / rel).read_bytes()

    result, code = submit_plan(
        open_vault, _plan(open_vault, [_retire_op(open_vault, "op-ret-1", [rel])]), now=NOW
    )

    assert code == 0
    entry = result["pending"][0]
    assert entry["id"] == "op-ret-1"
    assert entry["targets"] == [rel]
    assert entry["target_count"] == 1
    # Pending never moves or modifies the note.
    assert (root / rel).read_bytes() == before
    record = _record(root, "op-ret-1")
    assert record["status"] == "pending"
    assert record["payload"] == {
        "targets": [rel],
        "expected_revisions": [open_vault.revision(rel)],
    }
    assert record["proposed_diff"]  # deletion diff for owner review
    pending = list_pending(open_vault)
    item = [i for i in pending["items"] if i["id"] == "op-ret-1"][0]
    assert item["targets"] == [rel]
    assert item["target_count"] == 1


def test_retire_nonmarkdown_target_fails(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, "notes.txt", "plain text\n")
    op = _retire_op(open_vault, "op-ret-txt", ["notes.txt"])
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 1
    assert [entry["id"] for entry in result["invalid"]] == ["op-ret-txt"]
    assert "bad_target" in _error_codes(_record(root, "op-ret-txt"))
    assert (root / "notes.txt").read_text(encoding="utf-8") == "plain text\n"


def test_retire_rejects_escapes_and_symlink_swap(open_vault: Vault, tmp_path: Path):
    root = open_vault.root
    _build_vault(root)
    outside = tmp_path / "outside.md"
    outside.write_text("outside sentinel\n", encoding="utf-8")
    outside_before = outside.read_bytes()

    def submit(op_id: str, target: str) -> dict:
        op = {
            "id": op_id,
            "type": "note_retire",
            "summary": "retire an escaping path",
            "sources": [CHAT_PATH],
            "target": target,
            "expected_revision": "sha256:unused",
        }
        result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
        assert code == 1, result
        return _record(root, op_id)

    # Traversal and absolute outside paths never become pending.
    for op_id, target in (
        ("op-ret-trav", "../outside.md"),
        ("op-ret-abs", str(outside)),
    ):
        record = submit(op_id, target)
        assert record["status"] == "invalid"
        assert "path_outside_vault" in _error_codes(record)

    # A file symlink pointing outside the vault is refused at submit.
    (root / "link-out.md").symlink_to(outside)
    record = submit("op-ret-links", "link-out.md")
    assert "path_outside_vault" in _error_codes(record)
    assert (root / "link-out.md").is_symlink()

    # A directory symlink escape is refused the same way.
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "note.md").write_text("outside dir note\n", encoding="utf-8")
    (root / "escape-dir").symlink_to(outside_dir, target_is_directory=True)
    record = submit("op-ret-dirlink", "escape-dir/note.md")
    assert "path_outside_vault" in _error_codes(record)

    # Swap after submission: one member of a pending batch is replaced
    # by an escaping symlink. Approval revalidates under the lock, so
    # the whole set stays put — no partial deletion, no outside write.
    _write(root, "Archive/keep-a.md", RETIRE_NOTE)
    _write(root, "Archive/keep-b.md", RETIRE_NOTE)
    keep_b_before = (root / "Archive/keep-b.md").read_bytes()
    _submit_retire_pending(
        root, open_vault, "op-ret-swap", ["Archive/keep-a.md", "Archive/keep-b.md"]
    )
    (root / "Archive/keep-a.md").unlink()
    (root / "Archive/keep-a.md").symlink_to(outside)

    result, code = approve(open_vault, "op-ret-swap", "owner", now=NOW)

    assert code == 1 and result["ok"] is False
    assert result["status"] == "stale"
    assert (root / "Archive/keep-b.md").read_bytes() == keep_b_before
    assert (root / "Archive/keep-a.md").is_symlink()
    assert outside.read_bytes() == outside_before


@pytest.mark.parametrize(
    "rel",
    [
        "Sources/Transcripts/openai/call.md",
        "Sources/Meetings/acme/kickoff.md",
        "leader-goals.md",
        "Synthesis/leader-goals.md",
        "Templates/tpl.md",
        "Metadata/recap/acme/note.md",
    ],
)
def test_retire_protected_paths_rejected(open_vault: Vault, rel: str):
    root = open_vault.root
    _build_vault(root)
    _write(root, rel, RETIRE_NOTE)
    before = (root / rel).read_bytes()

    result, code = submit_plan(
        open_vault, _plan(open_vault, [_retire_op(open_vault, "op-ret-prot", [rel])]), now=NOW
    )

    assert code == 1
    assert [entry["id"] for entry in result["invalid"]] == ["op-ret-prot"]
    assert "protected_target" in _error_codes(_record(root, "op-ret-prot"))
    assert (root / rel).read_bytes() == before


def test_retire_protected_alias_mixed_batch_and_approval_rechecks(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, "Sources/Meetings/acme/kickoff.md", RETIRE_NOTE)
    _write(root, "Archive/good.md", RETIRE_NOTE)
    good_before = (root / "Archive/good.md").read_bytes()

    # An in-vault symlink alias of a protected note is protected too.
    (root / "Alias").mkdir()
    (root / "Alias" / "kickoff.md").symlink_to(root / "Sources/Meetings/acme/kickoff.md")
    result, code = submit_plan(
        open_vault,
        _plan(open_vault, [_retire_op(open_vault, "op-ret-alias", ["Alias/kickoff.md"])]),
        now=NOW,
    )
    assert code == 1
    assert "protected_target" in _error_codes(_record(root, "op-ret-alias"))

    # A mixed batch is invalid as a whole: the good member stays put.
    result, code = submit_plan(
        open_vault,
        _plan(
            open_vault,
            [
                _retire_op(
                    open_vault,
                    "op-ret-mixed",
                    ["Archive/good.md", "Sources/Meetings/acme/kickoff.md"],
                )
            ],
        ),
        now=NOW,
    )
    assert code == 1
    assert "protected_target" in _error_codes(_record(root, "op-ret-mixed"))
    assert (root / "Archive/good.md").read_bytes() == good_before

    # Approval rechecks revisions: a stale member blocks the whole set.
    _write(root, "Archive/good-b.md", RETIRE_NOTE)
    _submit_retire_pending(
        root, open_vault, "op-ret-stale", ["Archive/good.md", "Archive/good-b.md"]
    )
    _write(root, "Archive/good.md", RETIRE_NOTE + "Edited after submission.\n")
    edited = (root / "Archive/good.md").read_bytes()
    good_b_before = (root / "Archive/good-b.md").read_bytes()
    result, code = approve(open_vault, "op-ret-stale", "owner", now=NOW)
    assert code == 1 and result["status"] == "stale"
    assert (root / "Archive/good.md").read_bytes() == edited
    assert (root / "Archive/good-b.md").read_bytes() == good_b_before

    # Approval rechecks protections: swapping a member for a symlink to
    # a protected note after submission deletes nothing.
    _write(root, "Synthesis/leader-goals.md", RETIRE_NOTE)
    protected_before = (root / "Synthesis/leader-goals.md").read_bytes()
    _write(root, "Archive/swap-me.md", RETIRE_NOTE)
    _submit_retire_pending(root, open_vault, "op-ret-protswap", ["Archive/swap-me.md"])
    (root / "Archive/swap-me.md").unlink()
    (root / "Archive/swap-me.md").symlink_to(root / "Synthesis/leader-goals.md")
    result, code = approve(open_vault, "op-ret-protswap", "owner", now=NOW)
    assert code == 1 and result["status"] == "stale"
    assert (root / "Synthesis/leader-goals.md").read_bytes() == protected_before
    assert (root / "Archive/swap-me.md").is_symlink()


RETIRE_TARGET = "Archive/old-note.md"
RETIRE_LINKING_PATH = "Sources/Ideas/acme/related.md"
RETIRE_LINKING = (
    "---\narea: acme\ncreated: 2026-11-06\nstatus: seed\ntitle: Related hunch\n---\n"
    "\n# Related hunch\n\n"
    "Path [[Archive/old-note]] and bare [[old-note]] and alias "
    "[[old-note|the old note]] and headed [[old-note#Why it matters|alias]].\n"
    "Unrelated [[log]] stays.\n"
    "`[[old-note]]` in code stays.\n"
)
RETIRE_LINKING_REWRITTEN = (
    "---\narea: acme\ncreated: 2026-11-06\nstatus: seed\ntitle: Related hunch\n---\n"
    "\n# Related hunch\n\n"
    "Path Old note and bare [[old-note]] and alias "
    "[[old-note|the old note]] and headed [[old-note#Why it matters|alias]].\n"
    "Unrelated [[log]] stays.\n"
    "`[[old-note]]` in code stays.\n"
)


def _lint_tuples(report: dict) -> dict[str, list[tuple]]:
    def tuples(issues: list[dict]) -> list[tuple]:
        return sorted(
            (i["level"], i["path"], i["line"], i["code"], i["message"]) for i in issues
        )

    return {"errors": tuples(report["errors"]), "warnings": tuples(report["warnings"])}


def test_retire_valid_approval_deletes_rewrites_and_preserves_lint(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, RETIRE_TARGET, RETIRE_NOTE)
    _write(root, RETIRE_LINKING_PATH, RETIRE_LINKING)
    _write(root, UNTOUCHED_PATH, UNTOUCHED)
    untouched_before = (root / UNTOUCHED_PATH).read_bytes()
    # Two surviving basenames keep bare [[old-note]] ambiguous before
    # and after: lint resolves it to nothing, so the rewrite leaves it
    # (and its warning) alone and lint findings stay identical.
    _write(root, "Evidence/acme/old-note.md", "# Other old note\n")
    _write(root, "Sources/Reference/old-note.md", RETIRE_NOTE)
    chat_before = (root / CHAT_PATH).read_bytes()
    _write(root, CHAT_PATH, CHAT + "\nLater chat mentions [[old-note]].\n")
    frozen_chat_before = (root / CHAT_PATH).read_bytes()
    assert chat_before != frozen_chat_before  # fixture sanity
    before_lint = _lint_tuples(lint_paths(Vault(root)))

    _submit_retire_pending(root, open_vault, "op-ret-ok", [RETIRE_TARGET])
    # Pending changed nothing on disk.
    assert (root / RETIRE_TARGET).exists()
    assert (root / RETIRE_LINKING_PATH).read_text(encoding="utf-8") == RETIRE_LINKING

    result, code = approve(open_vault, "op-ret-ok", "owner", note="retired", now=NOW)

    assert code == 0 and result["ok"] is True
    assert result["applied_paths"][0] == RETIRE_TARGET
    assert RETIRE_LINKING_PATH in result["applied_paths"]
    assert not (root / RETIRE_TARGET).exists()
    # Only the path link resolves uniquely to the target; ambiguous bare
    # and alias links, code spans, and unrelated links stay as written.
    assert (root / RETIRE_LINKING_PATH).read_text(encoding="utf-8") == RETIRE_LINKING_REWRITTEN
    # Sibling idea and frozen chat transcript are byte-identical.
    assert (root / UNTOUCHED_PATH).read_bytes() == untouched_before
    assert (root / CHAT_PATH).read_bytes() == frozen_chat_before
    record = _record(root, "op-ret-ok")
    assert record["status"] == "applied"
    assert record["decision"]["decision"] == "approved"
    assert record["payload"]["targets"] == [RETIRE_TARGET]
    assert record["result"]["applied_paths"][0] == RETIRE_TARGET
    assert record["result"]["result_revision"] is None
    # Lint findings are identical before and after: the rewrite resolves
    # links to text without relaxing, adding, or removing any finding.
    assert _lint_tuples(lint_paths(Vault(root))) == before_lint

    # Ordinary idea_status is unchanged: a planted status still edits
    # frontmatter instead of deleting the idea.
    op = _idea_status_op(open_vault, "op-plant-after", "planted")
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW)
    assert code == 0 and [e["id"] for e in result["pending"]] == ["op-plant-after"]
    result, code = approve(open_vault, "op-plant-after", "owner", now=NOW)
    assert code == 0 and result["ok"] is True
    assert result["applied_paths"] == [IDEA_TARGET]
    assert "\nstatus: planted\n" in (root / IDEA_TARGET).read_text(encoding="utf-8")


def test_retire_reject_and_attestation_guards_leave_bytes(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, RETIRE_TARGET, RETIRE_NOTE)
    _write(root, RETIRE_LINKING_PATH, RETIRE_LINKING)
    target_before = (root / RETIRE_TARGET).read_bytes()
    linking_before = (root / RETIRE_LINKING_PATH).read_bytes()

    # Rejection deletes nothing and rewrites nothing.
    _submit_retire_pending(root, open_vault, "op-ret-reject", [RETIRE_TARGET])
    result, code = reject(open_vault, "op-ret-reject", "owner", now=NOW)
    assert code == 0 and result["ok"] is True
    assert (root / RETIRE_TARGET).read_bytes() == target_before
    assert (root / RETIRE_LINKING_PATH).read_bytes() == linking_before
    assert _record(root, "op-ret-reject")["status"] == "rejected"

    # Applying a retire record without direct owner approval is refused
    # before anything is written (the missing-attestation engine guard).
    _write(root, "Archive/second.md", RETIRE_NOTE)
    _submit_retire_pending(root, open_vault, "op-ret-no-own", ["Archive/second.md"])
    record = _record(root, "op-ret-no-own")
    with pytest.raises(LexiconError) as raised:
        with write_session(open_vault, "probe") as session:
            apply_record(open_vault, session, record)
    assert raised.value.code == "owner_approval_required"
    assert (root / "Archive/second.md").exists()

    # A missing/invalid CLI attestation never reaches approval: an
    # owner quote without --channel or --source exits 2 untouched.
    before = _snapshot(root)
    assert (
        main([
            "--root", str(root), "triage", "approve", "op-ret-no-own",
            "--owner-quote", "delete it",
        ])
        == 2
    )
    assert _snapshot(root) == before

    # One attestation approves one retire record; replaying its signed
    # evidence against a different record fails and changes nothing.
    attestation = {
        "evidence_id": "ev-retire-once",
        "approver": "owner",
        "channel": "leader-chat",
        "owner_quote": "delete the old note",
        "owner_time": "2026-11-30T15:04:00+00:00",
    }
    result, code = approve(
        open_vault, "op-ret-no-own", "owner", now=NOW, attestation=dict(attestation)
    )
    assert code == 0 and result["ok"] is True
    assert not (root / "Archive/second.md").exists()
    assert (root / RETIRE_TARGET).read_bytes() == target_before

    _write(root, "Archive/third.md", RETIRE_NOTE)
    _submit_retire_pending(root, open_vault, "op-ret-replay", ["Archive/third.md"])
    third_before = (root / "Archive/third.md").read_bytes()
    linking_now = (root / RETIRE_LINKING_PATH).read_bytes()
    with pytest.raises(LexiconError) as raised:
        approve(
            open_vault, "op-ret-replay", "owner", now=NOW, attestation=dict(attestation)
        )
    assert raised.value.code == "owner_attestation_replayed"
    assert (root / "Archive/third.md").read_bytes() == third_before
    assert (root / RETIRE_LINKING_PATH).read_bytes() == linking_now
    assert _record(root, "op-ret-replay")["status"] == "pending"


def test_retire_never_auto_applies_under_auto_policy(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, "Archive/auto.md", RETIRE_NOTE)
    vault = _set_policy(root, {"note_retire": "auto_approve"})
    result, code = submit_plan(
        vault, _plan(vault, [_retire_op(vault, "op-ret-auto", ["Archive/auto.md"])]), now=NOW
    )
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-ret-auto"]
    assert result["applied"] == []
    assert (root / "Archive/auto.md").exists()


def test_retire_batch_649_single_attestation(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    targets = [f"Sources/Chats/openai/batch-note-{i:03d}.md" for i in range(649)]
    for i, rel in enumerate(targets):
        _write(
            root,
            rel,
            "---\narea: acme\ncreated: 2026-11-01\n"
            f"title: Batch note {i}\n---\n\n# Batch note {i}\n\nSynthetic capture {i}.\n",
        )
    sentinel = "Sources/Chats/openai/sentinel.md"
    _write(root, sentinel, RETIRE_NOTE)
    sentinel_before = (root / sentinel).read_bytes()
    linker = "Sources/Reference/linker.md"
    _write(
        root,
        linker,
        "---\narea: acme\ncreated: 2026-11-02\ntitle: Linker\n---\n\n# Linker\n\n"
        "First [[Sources/Chats/openai/batch-note-000]] then [[batch-note-001]] "
        "and sentinel [[sentinel]] stays.\n",
    )

    record = _submit_retire_pending(root, open_vault, "op-ret-batch", targets)
    assert all((root / rel).exists() for rel in targets)

    # The owner reviews exact membership under the one pending ID.
    pending = list_pending(open_vault)
    item = [i for i in pending["items"] if i["id"] == "op-ret-batch"][0]
    assert item["target_count"] == 649
    assert item["targets"] == targets
    assert set(record["payload"]["targets"]) == set(targets)

    attestation = {
        "evidence_id": "ev-batch-649",
        "approver": "owner",
        "channel": "leader-chat",
        "owner_quote": "delete all 649 distilled captures",
        "owner_time": "2026-11-30T15:04:00+00:00",
    }
    result, code = approve(
        open_vault, "op-ret-batch", "owner", now=NOW, attestation=dict(attestation)
    )

    assert code == 0 and result["ok"] is True
    assert all(not (root / rel).exists() for rel in targets)
    assert (root / sentinel).read_bytes() == sentinel_before
    rewritten = (root / linker).read_text(encoding="utf-8")
    assert "First Batch note 0 then Batch note 1 and sentinel [[sentinel]] stays." in rewritten
    assert set(targets) <= set(result["applied_paths"])
    assert linker in result["applied_paths"]
    # The one decision is recorded on the one record, attestation bound.
    record = _record(root, "op-ret-batch")
    assert record["status"] == "applied"
    assert record["decision"]["decision"] == "approved"
    assert record["decision"]["attestation"]["evidence_id"] == "ev-batch-649"
    assert record["target_count"] == 649

    # No per-note attestation reuse: the same evidence cannot retire the
    # sentinel under a second proposal either.
    _submit_retire_pending(root, open_vault, "op-ret-sentinel", [sentinel])
    with pytest.raises(LexiconError) as raised:
        approve(
            open_vault, "op-ret-sentinel", "owner", now=NOW, attestation=dict(attestation)
        )
    assert raised.value.code == "owner_attestation_replayed"
    assert (root / sentinel).read_bytes() == sentinel_before


def test_retire_cli_and_mcp_submit_paths(open_vault: Vault, tmp_path: Path, capsys):
    root = open_vault.root
    _build_vault(root)
    _write(root, "Archive/cli-a.md", RETIRE_NOTE)
    _write(root, "Archive/cli-b.md", RETIRE_NOTE)
    plan = _plan(
        open_vault,
        [_retire_op(open_vault, "op-ret-cli", ["Archive/cli-a.md", "Archive/cli-b.md"])],
    )
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(plan), encoding="utf-8")

    assert main(["--root", str(root), "triage", "submit", str(plan_file)]) == 0
    submitted = capsys.readouterr().out
    assert "op-ret-cli" in submitted and "note_retire" in submitted
    assert (root / "Archive/cli-a.md").exists()

    assert main(["--root", str(root), "triage", "pending"]) == 0
    pending_out = capsys.readouterr().out
    assert "targets (2):" in pending_out
    assert "Archive/cli-a.md" in pending_out and "Archive/cli-b.md" in pending_out

    # The MCP pending tool returns the same exact set.
    from lexicon.mcp_server import TOOL_HANDLERS

    listing = TOOL_HANDLERS["lexicon_triage_pending"](open_vault, {})
    item = [i for i in listing["items"] if i["id"] == "op-ret-cli"][0]
    assert item["targets"] == ["Archive/cli-a.md", "Archive/cli-b.md"]
    assert item["target_count"] == 2

    # Dict-form batch targets normalize to the same stored payload.
    _write(root, "Archive/cli-c.md", RETIRE_NOTE)
    dict_op = {
        "id": "op-ret-dict",
        "type": "note_retire",
        "summary": "retire via dict form",
        "sources": [CHAT_PATH],
        "targets": [
            {"path": "Archive/cli-c.md", "revision": open_vault.revision("Archive/cli-c.md")}
        ],
    }
    result, code = submit_plan(open_vault, _plan(open_vault, [dict_op]), now=NOW)
    assert code == 0 and [e["id"] for e in result["pending"]] == ["op-ret-dict"]
    assert _record(root, "op-ret-dict")["payload"]["targets"] == ["Archive/cli-c.md"]


def test_retire_symlink_swap_identical_content_preserves_unlisted(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, "Archive/reviewed.md", RETIRE_NOTE)
    _write(root, "Archive/other.md", RETIRE_NOTE)
    # An unlisted eligible note with byte-identical content: a content
    # hash alone cannot tell it apart from the reviewed member.
    _write(root, "Archive/unlisted.md", RETIRE_NOTE)
    _write(root, RETIRE_LINKING_PATH, RETIRE_LINKING)
    other_before = (root / "Archive/other.md").read_bytes()
    unlisted_before = (root / "Archive/unlisted.md").read_bytes()
    linking_before = (root / RETIRE_LINKING_PATH).read_bytes()

    record = _submit_retire_pending(
        root, open_vault, "op-ret-cswap", ["Archive/reviewed.md", "Archive/other.md"]
    )
    # The reviewed canonical identity is bound to the pending record.
    assert record["canonical_targets"] == ["Archive/reviewed.md", "Archive/other.md"]

    # Swap the reviewed path for a symlink to the unlisted note. The
    # expected revision still matches, so only the canonical binding
    # can stop approval from deleting the unlisted file instead.
    (root / "Archive/reviewed.md").unlink()
    (root / "Archive/reviewed.md").symlink_to(root / "Archive/unlisted.md")

    result, code = approve(open_vault, "op-ret-cswap", "owner", now=NOW)

    assert code == 1 and result["ok"] is False
    assert result["status"] == "stale"
    assert _error_codes(_record(root, "op-ret-cswap")) or result["errors"]
    # No partial deletion: the other member, the unlisted symlink
    # target, and every backlink stay exactly as they were.
    assert (root / "Archive/other.md").read_bytes() == other_before
    assert (root / "Archive/unlisted.md").read_bytes() == unlisted_before
    assert (root / "Archive/reviewed.md").is_symlink()
    assert (root / RETIRE_LINKING_PATH).read_bytes() == linking_before


def test_retire_legacy_record_without_canonical_binding_fails_closed(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, "Archive/reviewed.md", RETIRE_NOTE)
    _write(root, "Archive/unlisted.md", RETIRE_NOTE)
    unlisted_before = (root / "Archive/unlisted.md").read_bytes()
    _submit_retire_pending(root, open_vault, "op-ret-legacy", ["Archive/reviewed.md"])
    # Simulate a record written before canonical binding existed.
    record_path = root / record_rel("op-ret-legacy")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record.pop("canonical_targets", None)
    record_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    (root / "Archive/reviewed.md").unlink()
    (root / "Archive/reviewed.md").symlink_to(root / "Archive/unlisted.md")

    result, code = approve(open_vault, "op-ret-legacy", "owner", now=NOW)

    assert code == 1 and result["status"] == "stale"
    assert (root / "Archive/unlisted.md").read_bytes() == unlisted_before
    assert (root / "Archive/reviewed.md").is_symlink()


def test_retire_via_stable_alias_deletes_reviewed_canonical(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, "Archive/real.md", RETIRE_NOTE)
    _write(
        root,
        RETIRE_LINKING_PATH,
        RETIRE_LINKING.replace("Archive/old-note", "Archive/real"),
    )
    (root / "Alias").mkdir()
    (root / "Alias" / "real.md").symlink_to(root / "Archive/real.md")

    record = _submit_retire_pending(root, open_vault, "op-ret-alias-ok", ["Alias/real.md"])
    assert record["canonical_targets"] == ["Archive/real.md"]

    result, code = approve(open_vault, "op-ret-alias-ok", "owner", now=NOW)

    assert code == 0 and result["ok"] is True
    assert not (root / "Archive/real.md").exists()
    assert (root / "Alias/real.md").is_symlink()
    assert "Path Old note" in (root / RETIRE_LINKING_PATH).read_text(encoding="utf-8")


def test_retire_backlink_alias_to_frozen_chat_not_rewritten(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, RETIRE_TARGET, RETIRE_NOTE)
    _write(root, RETIRE_LINKING_PATH, RETIRE_LINKING)
    # The frozen chat links to the retired note in its own bytes;
    # reaching it through an alias must not make it writable.
    _write(root, CHAT_PATH, CHAT + "\nLater chat mentions [[Archive/old-note]].\n")
    # Duplicate basenames keep bare [[old-note]] ambiguous, matching
    # RETIRE_LINKING_REWRITTEN (only the path link resolves).
    _write(root, "Evidence/acme/old-note.md", "# Other old note\n")
    _write(root, "Sources/Reference/old-note.md", RETIRE_NOTE)
    frozen_before = (root / CHAT_PATH).read_bytes()
    (root / "Alias").mkdir()
    (root / "Alias" / "chat.md").symlink_to(root / CHAT_PATH)
    assert (root / "Alias" / "chat.md").read_bytes() == frozen_before

    _submit_retire_pending(root, open_vault, "op-ret-frozen-alias", [RETIRE_TARGET])
    result, code = approve(open_vault, "op-ret-frozen-alias", "owner", now=NOW)

    assert code == 0 and result["ok"] is True
    assert not (root / RETIRE_TARGET).exists()
    # Eligible linking file rewritten; frozen chat byte-identical
    # through both its real path and the alias.
    assert (root / RETIRE_LINKING_PATH).read_text(encoding="utf-8") == RETIRE_LINKING_REWRITTEN
    assert (root / CHAT_PATH).read_bytes() == frozen_before
    assert (root / "Alias" / "chat.md").read_bytes() == frozen_before


def test_retire_backlink_alias_to_metadata_pending_not_rewritten(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, RETIRE_TARGET, RETIRE_NOTE)
    _write(root, RETIRE_LINKING_PATH, RETIRE_LINKING)
    _write(root, "Evidence/acme/old-note.md", "# Other old note\n")
    _write(root, "Sources/Reference/old-note.md", RETIRE_NOTE)
    # A pending audit record whose text carries a resolving wikilink,
    # reached through a Markdown alias outside Metadata/.
    pending_rel = "Metadata/pending/frozen-fixture.json"
    _write(
        root,
        pending_rel,
        json.dumps(
            {"id": "frozen-fixture", "note": "see [[Archive/old-note]]", "status": "pending"}
        )
        + "\n",
    )
    frozen_before = (root / pending_rel).read_bytes()
    (root / "Alias").mkdir()
    (root / "Alias" / "audit.md").symlink_to(root / pending_rel)

    _submit_retire_pending(root, open_vault, "op-ret-meta-alias", [RETIRE_TARGET])
    result, code = approve(open_vault, "op-ret-meta-alias", "owner", now=NOW)

    assert code == 0 and result["ok"] is True
    assert not (root / RETIRE_TARGET).exists()
    assert (root / RETIRE_LINKING_PATH).read_text(encoding="utf-8") == RETIRE_LINKING_REWRITTEN
    assert (root / pending_rel).read_bytes() == frozen_before


def test_retire_backlink_hardlink_to_frozen_chat_not_rewritten(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, RETIRE_TARGET, RETIRE_NOTE)
    _write(root, "Evidence/acme/old-note.md", "# Other old note\n")
    _write(root, "Sources/Reference/old-note.md", RETIRE_NOTE)
    _write(root, CHAT_PATH, CHAT + "\nLater chat mentions [[Archive/old-note]].\n")
    frozen_before = (root / CHAT_PATH).read_bytes()
    # A hardlink shares the frozen file's inode under a writable name:
    # path checks alone see an ordinary eligible linking file.
    (root / "Alias").mkdir()
    (root / "Alias" / "chat-hard.md").hardlink_to(root / CHAT_PATH)

    _submit_retire_pending(root, open_vault, "op-ret-hardlink", [RETIRE_TARGET])
    result, code = approve(open_vault, "op-ret-hardlink", "owner", now=NOW)

    assert code == 0 and result["ok"] is True
    assert not (root / RETIRE_TARGET).exists()
    assert (root / CHAT_PATH).read_bytes() == frozen_before
    assert (root / "Alias" / "chat-hard.md").read_bytes() == frozen_before


# --------------------------------------- own-capture retire (NOT-1169) ---
# An agent may auto-apply a note_retire for a fresh note it captured
# itself under [triage.self_retire]; every other retire still waits for
# the owner. Agents withdraw their own records without attestation.


def _register_acme(root: Path) -> None:
    _write(root, "Metadata/area_registry.md", "# Area registry\n\n- acme\n")


def _set_self_retire(root: Path, enabled: bool = True, window: int = 24) -> Vault:
    vault_id = Vault(root).vault_id
    (root / ".lexicon.toml").write_text(
        f'vault_id = "{vault_id}"\nschema_version = 1\n'
        "\n[triage.self_retire]\n"
        f"enabled = {str(enabled).lower()}\nwindow_hours = {window}\n"
        "\n[sync]\ninterval_minutes = 3\n",
        encoding="utf-8",
    )
    return Vault(root)


def _captured_note(
    root: Path,
    rel: str,
    captured: str | None = "2026-11-30T14:04:00Z",
    captured_by: str | None = "w1",
    title: str = "Fresh idea",
) -> str:
    lines = [
        "---",
        "kind: idea",
        "area: acme",
        "created: 2026-11-30",
        f"title: {title}",
        'content_sha256: "captured-fixture"',
    ]
    if captured is not None:
        lines.append(f'captured: "{captured}"')
    if captured_by is not None:
        lines.append(f'captured_by: "{captured_by}"')
    lines.extend(["---", "", f"# {title}", "", "Fresh captured body.", ""])
    _write(root, rel, "\n".join(lines))
    return rel


def _recap_text(root: Path, area: str = "acme") -> str:
    return (root / f"Metadata/recap/{area}/2026-11.md").read_text(encoding="utf-8")


def test_self_retire_capture_then_submit_auto_applies(open_vault: Vault, monkeypatch):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    _register_acme(root)
    captured = capture_note(
        open_vault, kind="idea", raw="Duplicate capture.\n", area="acme",
        title="Fresh idea", actor="w1", now="2026-11-30T14:04:00Z",
    )
    assert captured["created"] is True and captured["captured_by"] == "w1"
    rel = captured["path"]
    front = parse_frontmatter((root / rel).read_text(encoding="utf-8"))
    assert front["captured_by"] == "w1" and front["captured"] == "2026-11-30T14:04:00Z"
    _write(
        root, "Sources/Ideas/acme/linker.md",
        "---\narea: acme\ncreated: 2026-11-29\ntitle: Linker note\n---\n"
        f"\n# Linker note\n\nSee [[{rel[:-3]}]].\n",
    )

    result, code = submit_plan(
        open_vault, _plan(open_vault, [_retire_op(open_vault, "op-self-1", [rel])]),
        now=NOW, actor="w1",
    )

    assert code == 0, result
    assert [entry["id"] for entry in result["applied"]] == ["op-self-1"]
    assert result["pending"] == []
    assert not (root / rel).exists()
    assert (root / "Sources/Ideas/acme/linker.md").read_text(encoding="utf-8") == (
        "---\narea: acme\ncreated: 2026-11-29\ntitle: Linker note\n---\n"
        "\n# Linker note\n\nSee Fresh idea.\n"
    )
    record = _record(root, "op-self-1")
    assert record["status"] == "applied"
    assert record["submitted_by"] == "w1"
    assert record["decision"]["by"] == "policy:self_retire"
    assert record["decision"]["action"] == "auto_applied"
    assert record["decision"]["actor"] == "w1"
    assert "attestation" not in record["decision"]
    assert set(result["applied"][0]["targets"]) == {rel}
    assert rel in record["result"]["applied_paths"]
    assert "Sources/Ideas/acme/linker.md" in record["result"]["applied_paths"]
    recap = _recap_text(root)
    assert "Applied:" in recap
    assert "op-self-1" in recap and "(own capture, auto)" in recap and rel in recap
    assert "Pending approval:" not in recap


def test_self_retire_batch_both_eligible(open_vault: Vault, monkeypatch):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    _register_acme(root)
    first = capture_note(
        open_vault, kind="idea", raw="First fresh body.\n", area="acme",
        title="First fresh", actor="w1", now="2026-11-30T14:04:00Z",
    )
    second = capture_note(
        open_vault, kind="idea", raw="Second fresh body.\n", area="acme",
        title="Second fresh", actor="w1", now="2026-11-30T14:04:00Z",
    )
    targets = [first["path"], second["path"]]
    result, code = submit_plan(
        open_vault, _plan(open_vault, [_retire_op(open_vault, "op-self-batch", targets)]),
        now=NOW, actor="w1",
    )
    assert code == 0, result
    assert [entry["id"] for entry in result["applied"]] == ["op-self-batch"]
    assert all(not (root / rel).exists() for rel in targets)
    record = _record(root, "op-self-batch")
    assert record["status"] == "applied"
    assert record["decision"]["by"] == "policy:self_retire"
    assert set(record["result"]["applied_paths"]) == set(targets)
    assert "(own capture, auto)" in _recap_text(root)


def test_self_retire_cli_capture_actor_flows_to_submit(
    open_vault: Vault, tmp_path: Path, capsys, monkeypatch
):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    _register_acme(root)
    body = tmp_path / "idea.md"
    body.write_text("CLI captured duplicate.\n", encoding="utf-8")
    assert main([
        "--root", str(root), "--json", "capture", "--kind", "idea",
        "--input", str(body), "--title", "CLI fresh", "--area", "acme",
        "--actor", "w1",
    ]) == 0
    captured_payload = json.loads(capsys.readouterr().out)
    rel = captured_payload["path"]
    assert captured_payload["captured_by"] == "w1"
    plan = _plan(open_vault, [_retire_op(open_vault, "op-self-cli", [rel])])
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    assert main([
        "--root", str(root), "--json", "triage", "submit", str(plan_file),
        "--actor", "w1",
    ]) == 0
    submitted = json.loads(capsys.readouterr().out)
    assert [entry["id"] for entry in submitted["applied"]] == ["op-self-cli"]
    assert not (root / rel).exists()
    record = _record(root, "op-self-cli")
    assert record["status"] == "applied" and record["submitted_by"] == "w1"


def test_self_retire_actor_from_environment(open_vault: Vault, monkeypatch):
    root = open_vault.root
    _build_vault(root)
    rel = _captured_note(root, "Sources/Ideas/acme/fresh.md")
    monkeypatch.setenv("LEXICON_ACTOR", "w1")
    result, code = submit_plan(
        open_vault, _plan(open_vault, [_retire_op(open_vault, "op-self-env", [rel])]),
        now=NOW,
    )
    assert code == 0, result
    assert [entry["id"] for entry in result["applied"]] == ["op-self-env"]
    assert _record(root, "op-self-env")["submitted_by"] == "w1"
    assert not (root / rel).exists()


SELF_INELIGIBLE_CASES = [
    ("outside_sources", "outside_sources"),
    ("actor_mismatch", "actor_mismatch"),
    ("missing_captured_by", "missing_captured_by"),
    ("missing_submitted_by", "missing_submitted_by"),
    ("missing_captured", "missing_captured"),
    ("linked_from_synthesis", "linked_from_synthesis"),
    ("linked_from_direction", "linked_from_synthesis"),
    ("linked_from_objectives", "linked_from_synthesis"),
    ("linked_from_evidence", "linked_from_evidence"),
    ("prior_decided_record", "prior_decided_record"),
    ("capture_outside_window", "capture_outside_window"),
    ("future_captured", "future_captured"),
    ("unparsable_captured", "unparsable_captured"),
]


@pytest.mark.parametrize(
    "case,check", SELF_INELIGIBLE_CASES, ids=[c[0] for c in SELF_INELIGIBLE_CASES]
)
def test_self_retire_each_failing_check_stays_pending(
    open_vault: Vault, monkeypatch, case: str, check: str
):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    rel = "Sources/Ideas/acme/fresh.md"
    actor: str | None = "w1"
    if case == "outside_sources":
        rel = _captured_note(root, "Archive/fresh.md")
    elif case == "actor_mismatch":
        _captured_note(root, rel, captured_by="w2")
    elif case == "missing_captured_by":
        _captured_note(root, rel, captured_by=None)
    elif case == "missing_submitted_by":
        _captured_note(root, rel)
        actor = None
    elif case == "missing_captured":
        _captured_note(root, rel, captured=None)
    elif case == "linked_from_synthesis":
        _captured_note(root, rel)
        _write(root, SYNTHESIS_PATH, SYNTHESIS_ACME + "\nSee [[Sources/Ideas/acme/fresh]].\n")
    elif case == "linked_from_direction":
        _captured_note(root, rel)
        _write(
            root, "Synthesis/Direction/acme.md",
            DIRECTION_ACME + "\nSee [fresh](Sources/Ideas/acme/fresh.md).\n",
        )
    elif case == "linked_from_objectives":
        _captured_note(root, rel)
        _write(root, "Synthesis/Objectives.md", OBJECTIVES + "\nSee [[Sources/Ideas/acme/fresh]].\n")
    elif case == "linked_from_evidence":
        _captured_note(root, rel)
        _write(
            root, EVIDENCE_PATH,
            EVIDENCE_LOG + "- 2026-11-29 — fresh claim — Source: [fresh](Sources/Ideas/acme/fresh.md)\n",
        )
    elif case == "prior_decided_record":
        _captured_note(root, rel)
        _write(
            root, record_rel("op-prior-decided"),
            json.dumps({
                "id": "op-prior-decided", "change_type": "note_retire",
                "target": rel, "targets": [rel], "sources": [CHAT_PATH],
                "summary": "earlier retire", "status": "rejected",
                "decision": {"decision": "rejected", "by": "owner"},
            }) + "\n",
        )
    elif case == "capture_outside_window":
        _captured_note(root, rel, captured="2026-11-29T14:04:00Z")
    elif case == "future_captured":
        _captured_note(root, rel, captured="2026-11-30T16:04:00Z")
    elif case == "unparsable_captured":
        _captured_note(root, rel, captured="not-a-timestamp")
    else:  # pragma: no cover - parametrize guards this
        raise AssertionError(case)
    if case not in ("outside_sources",) and not (root / rel).exists():
        _captured_note(root, rel)
    vault = Vault(root)
    before = (root / rel).read_bytes()
    expected = f"self_retire_ineligible: {rel}: {check}"

    result, code = submit_plan(
        vault, _plan(vault, [_retire_op(vault, "op-self-no", [rel])]),
        now=NOW, actor=actor,
    )

    assert code == 0, result
    assert [entry["id"] for entry in result["pending"]] == ["op-self-no"]
    assert result["applied"] == []
    assert result["pending"][0]["self_retire_ineligible"] == expected
    assert (root / rel).read_bytes() == before
    record = _record(root, "op-self-no")
    assert record["status"] == "pending"
    assert record["self_retire_ineligible"] == expected
    if actor is None:
        assert "submitted_by" not in record
    else:
        assert record["submitted_by"] == actor
    recap = (root / result["log_path"]).read_text(encoding="utf-8")
    assert "Pending approval:" in recap and "op-self-no" in recap
    assert "(own capture, auto)" not in recap


def test_self_retire_mixed_batch_deletes_nothing(open_vault: Vault, monkeypatch):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    good = _captured_note(root, "Sources/Ideas/acme/good.md", title="Good fresh")
    bad = _captured_note(root, "Archive/bad.md", title="Bad fresh")
    good_before = (root / good).read_bytes()
    bad_before = (root / bad).read_bytes()

    result, code = submit_plan(
        open_vault,
        _plan(open_vault, [_retire_op(open_vault, "op-self-mixed", [good, bad])]),
        now=NOW, actor="w1",
    )

    assert code == 0, result
    assert [entry["id"] for entry in result["pending"]] == ["op-self-mixed"]
    assert (root / good).read_bytes() == good_before
    assert (root / bad).read_bytes() == bad_before
    record = _record(root, "op-self-mixed")
    assert record["status"] == "pending"
    assert record["self_retire_ineligible"] == (
        f"self_retire_ineligible: {bad}: outside_sources"
    )


def test_self_retire_window_48_admits_25_hour_capture(open_vault: Vault, monkeypatch):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    vault = _set_self_retire(root, enabled=True, window=48)
    rel = _captured_note(root, "Sources/Ideas/acme/fresh.md", captured="2026-11-29T14:04:00Z")

    result, code = submit_plan(
        vault, _plan(vault, [_retire_op(vault, "op-self-win48", [rel])]),
        now=NOW, actor="w1",
    )

    assert code == 0, result
    assert [entry["id"] for entry in result["applied"]] == ["op-self-win48"]
    assert not (root / rel).exists()


def test_self_retire_disabled_stays_pending(open_vault: Vault, monkeypatch):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    vault = _set_self_retire(root, enabled=False, window=24)
    rel = _captured_note(root, "Sources/Ideas/acme/fresh.md")
    before = (root / rel).read_bytes()

    result, code = submit_plan(
        vault, _plan(vault, [_retire_op(vault, "op-self-off", [rel])]),
        now=NOW, actor="w1",
    )

    assert code == 0, result
    assert [entry["id"] for entry in result["pending"]] == ["op-self-off"]
    assert (root / rel).read_bytes() == before
    assert _record(root, "op-self-off")["status"] == "pending"


def test_self_retire_ineligible_still_needs_owner_approval(
    open_vault: Vault, monkeypatch
):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    rel = _captured_note(root, "Sources/Ideas/acme/fresh.md", captured_by="w2")

    result, code = submit_plan(
        open_vault, _plan(open_vault, [_retire_op(open_vault, "op-self-owner", [rel])]),
        now=NOW, actor="w1",
    )
    assert code == 0 and [e["id"] for e in result["pending"]] == ["op-self-owner"]
    assert (root / rel).exists()

    approved, code = approve(open_vault, "op-self-owner", "owner", now=NOW)
    assert code == 0 and approved["ok"] is True
    assert not (root / rel).exists()
    assert _record(root, "op-self-owner")["status"] == "applied"


def _write_record_file(root: Path, record: dict) -> None:
    _write(root, record_rel(str(record["id"])), json.dumps(record, indent=2) + "\n")


def _legacy_retire_record(op_id: str, status: str) -> dict:
    """An orchard-shaped legacy retire record with no submitted_by."""
    return {
        "id": op_id,
        "plan_id": "plan-legacy",
        "area": "acme",
        "kind": "triage",
        "change_type": "note_retire",
        "target": "Sources/Ideas/acme/dup.md",
        "targets": ["Sources/Ideas/acme/dup.md"],
        "target_count": 1,
        "summary": "retire the duplicate capture",
        "sources": [],
        "plan_sources": [],
        "expected_revision": "sha256:legacy",
        "payload": {"targets": ["Sources/Ideas/acme/dup.md"],
                    "expected_revisions": ["sha256:legacy"]},
        "proposed_diff": "",
        "prerequisites": [],
        "status": status,
        "decision": None,
        "result": None,
        "errors": [{"code": "missing_provenance",
                    "message": "at least one source path must exist in the vault"}],
        "created_at": "2026-12-17T00:00:00+00:00",
        "updated_at": "2026-12-17T00:00:00+00:00",
    }


def test_withdraw_legacy_invalid_by_any_actor(open_vault: Vault, monkeypatch):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    dup = "Sources/Ideas/acme/dup.md"
    _write(root, dup, "duplicate body\n")
    dup_before = (root / dup).read_bytes()
    _write_record_file(root, _legacy_retire_record("retire-orchard-scan-dup", "invalid"))

    result, code = withdraw(open_vault, "retire-orchard-scan-dup", actor="w1", now=NOW)

    assert code == 0 and result["ok"] is True
    assert result["status"] == "cancelled"
    record = _record(root, "retire-orchard-scan-dup")
    assert record["status"] == "cancelled"
    assert "withdrawn" in _error_codes(record)
    assert record["decision"]["action"] == "withdrawn"
    assert record["decision"]["by"] == "w1"
    assert (root / dup).read_bytes() == dup_before
    assert "withdrawn retire-orchard-scan-dup" in _recap_text(root)


def test_withdraw_legacy_invalid_via_cli(open_vault: Vault, capsys, monkeypatch):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    _write_record_file(root, _legacy_retire_record("retire-legacy-cli", "invalid"))

    code = main(["--root", str(root), "--json", "triage", "withdraw",
                 "retire-legacy-cli", "--actor", "w1"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True and payload["status"] == "cancelled"
    assert _record(root, "retire-legacy-cli")["status"] == "cancelled"


def test_withdraw_legacy_stale_by_any_actor(open_vault: Vault, monkeypatch):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    _write_record_file(root, _legacy_retire_record("retire-legacy-stale", "stale"))

    result, code = withdraw(open_vault, "retire-legacy-stale", actor="w9", now=NOW)

    assert code == 0 and result["ok"] is True
    record = _record(root, "retire-legacy-stale")
    assert record["status"] == "cancelled"
    assert record["decision"]["by"] == "w9"


def test_withdraw_own_pending_cancels_waiting_dependent(
    open_vault: Vault, monkeypatch
):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    dependent = _evidence_op(open_vault, "op-wd-2")
    dependent["depends_on"] = ["op-wd-1"]
    result, code = submit_plan(
        open_vault,
        _plan(open_vault, [_synthesis_op(open_vault, "op-wd-1"), dependent]),
        now=NOW, actor="w1",
    )
    assert code == 0, result
    assert [e["id"] for e in result["pending"]] == ["op-wd-1"]
    assert [e["id"] for e in result["waiting"]] == ["op-wd-2"]

    result, code = withdraw(open_vault, "op-wd-1", actor="w1", now=NOW)

    assert code == 0 and result["ok"] is True
    assert result["cancelled"] == ["op-wd-2"]
    assert _record(root, "op-wd-1")["status"] == "cancelled"
    assert _record(root, "op-wd-2")["status"] == "cancelled"
    assert "cancelled" in _error_codes(_record(root, "op-wd-2"))
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_ACME
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == EVIDENCE_LOG
    assert "withdrawn op-wd-1" in _recap_text(root)


def test_withdraw_own_invalid_retire(open_vault: Vault, monkeypatch):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    rel = "Sources/Ideas/acme/fresh.md"
    _captured_note(root, rel)
    op = _retire_op(open_vault, "op-wd-inv", [rel])
    op["sources"] = []
    result, code = submit_plan(open_vault, _plan(open_vault, [op]), now=NOW, actor="w1")
    assert code == 1 and [e["id"] for e in result["invalid"]] == ["op-wd-inv"]

    result, code = withdraw(open_vault, "op-wd-inv", actor="w1", now=NOW)

    assert code == 0 and result["ok"] is True
    record = _record(root, "op-wd-inv")
    assert record["status"] == "cancelled" and record["submitted_by"] == "w1"
    assert (root / rel).exists()


@pytest.mark.parametrize(
    "case", ["wrong_actor", "legacy_pending", "applied_terminal"],
    ids=["wrong_actor", "legacy_pending", "applied_terminal"],
)
def test_withdraw_refusals_change_nothing(open_vault: Vault, monkeypatch, case: str):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    if case == "legacy_pending":
        record = _legacy_retire_record("op-wd-legacy-pending", "pending")
        record["errors"] = []
        _write_record_file(root, record)
        op_id, caller = "op-wd-legacy-pending", "w1"
    elif case == "applied_terminal":
        result, code = submit_plan(
            open_vault, _plan(open_vault, [_evidence_op(open_vault, "op-wd-applied")]),
            now=NOW, actor="w1",
        )
        assert code == 0 and [e["id"] for e in result["applied"]] == ["op-wd-applied"]
        op_id, caller = "op-wd-applied", "w1"
    else:
        result, code = submit_plan(
            open_vault, _plan(open_vault, [_synthesis_op(open_vault, "op-wd-own")]),
            now=NOW, actor="w1",
        )
        assert code == 0 and [e["id"] for e in result["pending"]] == ["op-wd-own"]
        op_id, caller = "op-wd-own", "w2"
    before = (root / record_rel(op_id)).read_bytes()
    evidence_before = (root / EVIDENCE_PATH).read_bytes()

    result, code = withdraw(open_vault, op_id, actor=caller, now=NOW)

    assert code == 1 and result["ok"] is False
    assert result["reason"] == "not_withdrawable"
    assert result["error"]["code"] == "not_withdrawable"
    assert (root / record_rel(op_id)).read_bytes() == before
    assert (root / EVIDENCE_PATH).read_bytes() == evidence_before


def test_withdraw_already_withdrawn_is_noop(open_vault: Vault, monkeypatch):
    monkeypatch.delenv("LEXICON_ACTOR", raising=False)
    root = open_vault.root
    _build_vault(root)
    _write_record_file(root, _legacy_retire_record("retire-wd-twice", "invalid"))
    first, code = withdraw(open_vault, "retire-wd-twice", actor="w1", now=NOW)
    assert code == 0 and first["ok"] is True
    after_first = (root / record_rel("retire-wd-twice")).read_bytes()

    second, code = withdraw(open_vault, "retire-wd-twice", actor="w2", now=NOW)

    assert code == 0 and second["ok"] is True
    assert (root / record_rel("retire-wd-twice")).read_bytes() == after_first


# --------------------------------------- evidence source repair (NOT-1744) ---
# A narrowly scoped repair adds only the missing ``— Source: [[...]]`` suffix
# to one uniquely matched, currently uncited Evidence bullet, in place. The
# claim, date, order, and bullet count never change; submission only records
# a pending proposal with a diff, and approval applies exactly that diff.

UNCITED_LINE = "- 2026-11-12 — held the follow-up review"
REPAIRED_LINE = UNCITED_LINE + " — Source: [[chat1]]"
REPAIR_LOG = (
    "# Evidence (append-only)\n"
    "- 2026-11-10 — kickoff held — Source: [[chat1]]\n"
    f"{UNCITED_LINE}\n"
    "- 2026-11-14 — named the next owner — Source: [[chat1]]\n"
)


def _repair_op(
    vault: Vault,
    op_id: str = "op-repair-1",
    repairs: list[dict] | None = None,
    **over: object,
) -> dict:
    op: dict = {
        "id": op_id,
        "type": "evidence_source_repair",
        "summary": "cite the follow-up review source",
        "sources": [CHAT_PATH],
        "target": EVIDENCE_PATH,
        "expected_revision": vault.revision(EVIDENCE_PATH),
        "repairs": repairs
        if repairs is not None
        else [{"match": UNCITED_LINE, "source_link": "[[chat1]]"}],
    }
    op.update(over)
    return op


def _missing_source_count(vault: Vault) -> int:
    report = lint_paths(vault)
    return sum(1 for issue in report["errors"] if issue["code"] == "missing_source")


def test_evidence_source_repair_submission_pending_diff_and_approval(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, EVIDENCE_PATH, REPAIR_LOG)
    vault = Vault(root)
    assert _missing_source_count(vault) == 1

    plan = _plan(vault, [_repair_op(vault)])
    result, code = submit_plan(vault, plan, now=NOW)

    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-repair-1"]
    # Submission alone writes no knowledge change.
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == REPAIR_LOG
    record = _record(root, "op-repair-1")
    assert record["status"] == "pending"
    assert record["change_type"] == "evidence_source_repair"
    assert record["payload"] == {
        "repairs": [{"match": UNCITED_LINE, "source_link": "[[chat1]]"}]
    }
    # The reviewed diff is exactly the one-line in-place suffix change.
    assert f"-{UNCITED_LINE}" in record["proposed_diff"]
    assert f"+{REPAIRED_LINE}" in record["proposed_diff"]
    # No other bullet is a removed/added line in the diff (context only).
    assert "\n- - 2026-11-10" not in record["proposed_diff"]
    assert "\n- - 2026-11-14" not in record["proposed_diff"]

    result, code = approve(vault, "op-repair-1", "owner", now=NOW)

    assert code == 0 and result["ok"] is True
    assert result["applied_paths"] == [EVIDENCE_PATH]
    text = (root / EVIDENCE_PATH).read_text(encoding="utf-8")
    expected = REPAIR_LOG.replace(UNCITED_LINE + "\n", REPAIRED_LINE + "\n")
    assert text == expected
    # Claim, date, order, and bullet count are preserved; nothing appended.
    bullets = [line for line in text.splitlines() if line.startswith("- ")]
    assert len(bullets) == 3
    assert bullets[1].startswith("- 2026-11-12 — held the follow-up review")
    assert _missing_source_count(Vault(root)) == 0
    record = _record(root, "op-repair-1")
    assert record["status"] == "applied"
    assert record["decision"]["decision"] == "approved"

    # Replay is a no-op: re-approving and resubmitting the same operation
    # add no second Source suffix and append no duplicate bullet.
    result, code = approve(vault, "op-repair-1", "owner", now=NOW)
    assert code == 0 and result["status"] == "applied"
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == expected
    resubmitted, code = submit_plan(Vault(root), plan, now=NOW)
    assert code == 0
    assert [entry["id"] for entry in resubmitted["applied"]] == ["op-repair-1"]
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == expected

    # A fresh operation repeating the same repair finds no uncited match
    # anymore and writes nothing (no duplicate on replay under a new ID).
    replay = _repair_op(Vault(root), op_id="op-repair-2")
    replay_result, replay_code = submit_plan(
        Vault(root), _plan(Vault(root), [replay], plan_id="plan-replay"), now=NOW
    )
    assert replay_code == 1
    assert [entry["id"] for entry in replay_result["invalid"]] == ["op-repair-2"]
    assert "repair_not_found" in _error_codes(_record(root, "op-repair-2"))
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == expected


def test_evidence_source_repair_ambiguous_match_rejected_without_write(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    log = f"# Evidence (append-only)\n{UNCITED_LINE}\n{UNCITED_LINE}\n"
    _write(root, EVIDENCE_PATH, log)
    vault = Vault(root)

    result, code = submit_plan(vault, _plan(vault, [_repair_op(vault)]), now=NOW)

    assert code == 1
    assert [entry["id"] for entry in result["invalid"]] == ["op-repair-1"]
    assert "ambiguous_repair" in _error_codes(_record(root, "op-repair-1"))
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == log


@pytest.mark.parametrize(
    "log",
    [
        # The dated line sits inside YAML frontmatter: lint skips the
        # frontmatter block, so it never reported missing_source for it.
        "---\ntitle: Acme log\n"
        + UNCITED_LINE
        + "\n---\n# Evidence (append-only)\n"
        "- 2026-11-10 — kickoff held — Source: [[chat1]]\n",
        # The dated line sits inside a multi-line HTML comment: lint
        # treats commented-out content as inert.
        "# Evidence (append-only)\n<!--\n"
        + UNCITED_LINE
        + "\n-->\n- 2026-11-10 — kickoff held — Source: [[chat1]]\n",
    ],
    ids=["frontmatter", "html_comment"],
)
def test_evidence_source_repair_rejects_line_lint_never_reported(
    open_vault: Vault, log: str
):
    """A dated-looking line lint skips (frontmatter / HTML comment) is not
    a lint-recognized missing_source bullet: the repair is invalid and
    writes nothing, even though the exact line is present in the file."""
    root = open_vault.root
    _build_vault(root)
    _write(root, EVIDENCE_PATH, log)
    vault = Vault(root)
    # Lint never flagged this line.
    assert _missing_source_count(vault) == 0

    result, code = submit_plan(vault, _plan(vault, [_repair_op(vault)]), now=NOW)

    assert code == 1
    assert [entry["id"] for entry in result["invalid"]] == ["op-repair-1"]
    assert "repair_not_found" in _error_codes(_record(root, "op-repair-1"))
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == log


def test_evidence_source_repair_ignores_inert_copy_and_repairs_live_bullet(
    open_vault: Vault,
):
    """The same exact line in a comment does not make the one live uncited
    bullet ambiguous: only the lint-recognized bullet is repaired, and
    the commented copy stays byte-identical."""
    root = open_vault.root
    _build_vault(root)
    log = (
        "# Evidence (append-only)\n<!--\n"
        + UNCITED_LINE
        + "\n-->\n"
        + UNCITED_LINE
        + "\n"
    )
    _write(root, EVIDENCE_PATH, log)
    vault = Vault(root)
    assert _missing_source_count(vault) == 1

    result, code = submit_plan(vault, _plan(vault, [_repair_op(vault)]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-repair-1"]

    result, code = approve(vault, "op-repair-1", "owner", now=NOW)
    assert code == 0 and result["ok"] is True
    expected = (
        "# Evidence (append-only)\n<!--\n"
        + UNCITED_LINE
        + "\n-->\n"
        + REPAIRED_LINE
        + "\n"
    )
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == expected
    assert _missing_source_count(Vault(root)) == 0


def test_evidence_source_repair_not_found_is_invalid_without_write(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, EVIDENCE_PATH, REPAIR_LOG)
    vault = Vault(root)
    repairs = [{"match": "- 2026-11-12 — a claim that is not there", "source_link": "[[chat1]]"}]

    result, code = submit_plan(
        vault, _plan(vault, [_repair_op(vault, repairs=repairs)]), now=NOW
    )

    assert code == 1
    assert "repair_not_found" in _error_codes(_record(root, "op-repair-1"))
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == REPAIR_LOG


@pytest.mark.parametrize(
    "source_link",
    ["[[missing-note]]", "[[seed]]", "not a link", "[[chat1]] [[chat1]]"],
    ids=["unresolved", "not_in_sources", "plain_text", "two_links"],
)
def test_evidence_source_repair_rejects_invalid_supplied_source(
    open_vault: Vault, source_link: str
):
    root = open_vault.root
    _build_vault(root)
    _write(root, EVIDENCE_PATH, REPAIR_LOG)
    vault = Vault(root)
    repairs = [{"match": UNCITED_LINE, "source_link": source_link}]

    result, code = submit_plan(
        vault, _plan(vault, [_repair_op(vault, repairs=repairs)]), now=NOW
    )

    assert code == 1
    assert [entry["id"] for entry in result["invalid"]] == ["op-repair-1"]
    codes = _error_codes(_record(root, "op-repair-1"))
    assert "bad_source_link" in codes or "bad_repair" in codes
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == REPAIR_LOG


def test_evidence_source_repair_stale_at_approval_writes_nothing(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    _write(root, EVIDENCE_PATH, REPAIR_LOG)
    vault = Vault(root)
    result, code = submit_plan(vault, _plan(vault, [_repair_op(vault)]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-repair-1"]

    # The evidence file moves after submission: approval must go stale and
    # leave the newer bytes untouched (no Source suffix added).
    moved = REPAIR_LOG + "- 2026-11-15 — owners meet again\n"
    _write(root, EVIDENCE_PATH, moved)

    result, code = approve(Vault(root), "op-repair-1", "owner", now=NOW)

    assert code == 1 and result["ok"] is False
    assert result["status"] == "stale"
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == moved
    assert _record(root, "op-repair-1")["status"] == "stale"


def test_evidence_source_repair_never_auto_applies(open_vault: Vault):
    """Even an auto_approve policy cannot skip review for a repair."""
    root = open_vault.root
    _build_vault(root)
    _write(root, EVIDENCE_PATH, REPAIR_LOG)
    vault = _set_policy(root, {"evidence_source_repair": "auto_approve"})

    result, code = submit_plan(vault, _plan(vault, [_repair_op(vault)]), now=NOW)

    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-repair-1"]
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == REPAIR_LOG


def test_uncited_control_bullet_still_fails_lint(open_vault: Vault):
    """Negative control: without an approved repair, lint still errors."""
    root = open_vault.root
    _build_vault(root)
    _write(root, EVIDENCE_PATH, REPAIR_LOG)
    vault = Vault(root)
    assert _missing_source_count(vault) == 1

    # A repair naming no source link is invalid and changes nothing.
    repairs = [{"match": UNCITED_LINE}]
    result, code = submit_plan(
        vault, _plan(vault, [_repair_op(vault, repairs=repairs)]), now=NOW
    )
    assert code == 1
    assert "bad_repair" in _error_codes(_record(root, "op-repair-1"))
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == REPAIR_LOG
    assert _missing_source_count(Vault(root)) == 1


def test_evidence_source_repair_fixture_167_to_30(open_vault: Vault):
    """Mirror of the reported vault: 137 repairs clear 137 missing_source
    errors; the 30 unrelated undated-bullet errors remain."""
    root = open_vault.root
    _write(root, CHAT_PATH, CHAT)
    uncited = [f"- 2026-11-10 — supported claim {index:03d}" for index in range(137)]
    unrelated = [
        f"- unrelated claim {index:03d} — Source: [[chat1]]" for index in range(30)
    ]
    log = "# Evidence (append-only)\n" + "\n".join(uncited + unrelated) + "\n"
    _write(root, EVIDENCE_PATH, log)
    vault = Vault(root)

    before = lint_paths(vault)
    assert len(before["errors"]) == 167
    assert sum(1 for i in before["errors"] if i["code"] == "missing_source") == 137
    assert sum(1 for i in before["errors"] if i["code"] == "undated_bullet") == 30

    repairs = [{"match": line, "source_link": "[[chat1]]"} for line in uncited]
    op = _repair_op(vault, op_id="op-repair-batch", repairs=repairs)
    # Capture the submit/approve outcomes without asserting them yet: the
    # lint assertions right after approval are this criterion's evidence,
    # so they come first. On a tree without the repair operation the
    # submission is refused, approval never runs, and the failure lands
    # on the lint counts below (137 missing_source still reported, 167
    # total) — demonstrating the lint defect itself, not merely that the
    # new change type is unregistered.
    submit_result, submit_code = submit_plan(
        vault, _plan(vault, [op], plan_id="plan-repair-batch"), now=NOW
    )
    text_after_submit = (root / EVIDENCE_PATH).read_text(encoding="utf-8")
    errors_after_submit = len(lint_paths(Vault(root))["errors"])
    approve_result, approve_code = None, None
    if submit_code == 0:
        approve_result, approve_code = approve(vault, "op-repair-batch", "owner", now=NOW)

    after = lint_paths(Vault(root))
    assert sum(1 for i in after["errors"] if i["code"] == "missing_source") == 0
    assert len(after["errors"]) == 30
    assert sum(1 for i in after["errors"] if i["code"] == "undated_bullet") == 30

    # Mechanism assertions for the same run, now that lint has passed.
    assert submit_code == 0
    assert [entry["id"] for entry in submit_result["pending"]] == ["op-repair-batch"]
    assert text_after_submit == log
    assert errors_after_submit == 167
    assert approve_code == 0 and approve_result["ok"] is True

    after_text = (root / EVIDENCE_PATH).read_text(encoding="utf-8")
    after_lines = after_text.splitlines()
    # Bullet count, order, claim, and date are preserved for every bullet;
    # each repaired bullet gained exactly one Source suffix, in place.
    assert after_lines[0] == "# Evidence (append-only)"
    assert len([line for line in after_lines if line.startswith("- ")]) == 167
    for index, line in enumerate(uncited):
        assert after_lines[1 + index] == line + " — Source: [[chat1]]"
    assert after_lines[138:] == unrelated

    # Replay under the same ID is a no-op: no duplicate bullets or suffixes.
    result, code = approve(Vault(root), "op-repair-batch", "owner", now=NOW)
    assert code == 0
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == after_text


@pytest.mark.parametrize(
    "outside_rel",
    ["Archive/outside.md", "Evidence/other/log.md", "Sources/Reference/outside.md"],
    ids=["outside_evidence", "other_area", "sources"],
)
def test_evidence_source_repair_symlink_outside_evidence_area_rejected(
    open_vault: Vault, outside_rel: str
):
    """An Evidence path that is a symlink to a file outside Evidence/<area>/
    is not a reviewed Evidence file: submission is invalid and the outside
    file is never written, even though the lexical path and the revision
    (read through the symlink) look right."""
    root = open_vault.root
    _build_vault(root)
    _write(root, outside_rel, REPAIR_LOG)
    outside_before = (root / outside_rel).read_bytes()
    (root / EVIDENCE_PATH).unlink()
    (root / EVIDENCE_PATH).symlink_to(root / outside_rel)
    vault = Vault(root)

    result, code = submit_plan(vault, _plan(vault, [_repair_op(vault)]), now=NOW)

    assert code == 1 and result["ok"] is False
    assert [entry["id"] for entry in result["invalid"]] == ["op-repair-1"]
    assert "bad_target" in _error_codes(_record(root, "op-repair-1"))
    assert (root / outside_rel).read_bytes() == outside_before
    assert (root / EVIDENCE_PATH).is_symlink()


def test_evidence_source_repair_symlink_swap_identical_content_stale_at_approval(
    open_vault: Vault,
):
    """The pending record binds the reviewed canonical Evidence path.
    Swapping the Evidence path for a symlink to an unlisted file with
    byte-identical content (so the expected revision still matches)
    makes approval stale and leaves the unlisted file untouched."""
    root = open_vault.root
    _build_vault(root)
    _write(root, EVIDENCE_PATH, REPAIR_LOG)
    _write(root, "Archive/unlisted.md", REPAIR_LOG)
    unlisted_before = (root / "Archive/unlisted.md").read_bytes()
    vault = Vault(root)

    result, code = submit_plan(vault, _plan(vault, [_repair_op(vault)]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-repair-1"]
    record = _record(root, "op-repair-1")
    assert record["canonical_targets"] == [EVIDENCE_PATH]

    (root / EVIDENCE_PATH).unlink()
    (root / EVIDENCE_PATH).symlink_to(root / "Archive/unlisted.md")

    result, code = approve(Vault(root), "op-repair-1", "owner", now=NOW)

    assert code == 1 and result["ok"] is False
    assert result["status"] == "stale"
    assert "stale" in _error_codes(_record(root, "op-repair-1")) or any(
        e["code"] == "stale" for e in result.get("errors", [])
    )
    assert (root / "Archive/unlisted.md").read_bytes() == unlisted_before
    assert (root / EVIDENCE_PATH).is_symlink()
    assert _record(root, "op-repair-1")["status"] == "stale"


def test_evidence_source_repair_legacy_record_without_canonical_fails_closed(
    open_vault: Vault,
):
    """A repair record written before canonical binding existed falls back
    to the submitted spelling, so a symlinked target fails closed at
    approval instead of guessing its reviewed location."""
    root = open_vault.root
    _build_vault(root)
    _write(root, EVIDENCE_PATH, REPAIR_LOG)
    _write(root, "Archive/unlisted.md", REPAIR_LOG)
    unlisted_before = (root / "Archive/unlisted.md").read_bytes()
    vault = Vault(root)
    result, code = submit_plan(vault, _plan(vault, [_repair_op(vault)]), now=NOW)
    assert code == 0

    record_path = root / record_rel("op-repair-1")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record.pop("canonical_targets", None)
    record_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    (root / EVIDENCE_PATH).unlink()
    (root / EVIDENCE_PATH).symlink_to(root / "Archive/unlisted.md")

    result, code = approve(Vault(root), "op-repair-1", "owner", now=NOW)

    assert code == 1 and result["status"] == "stale"
    assert (root / "Archive/unlisted.md").read_bytes() == unlisted_before
    assert (root / EVIDENCE_PATH).is_symlink()


def test_evidence_source_repair_stable_alias_inside_evidence_area_approves(
    open_vault: Vault,
):
    """A symlink alias whose canonical target stays inside the same
    Evidence/<area>/ is the reviewed file: the canonical path is bound
    at submission and approval repairs that real file in place."""
    root = open_vault.root
    _build_vault(root)
    real_rel = "Evidence/acme/real-log.md"
    _write(root, real_rel, REPAIR_LOG)
    (root / EVIDENCE_PATH).unlink()
    (root / EVIDENCE_PATH).symlink_to(root / real_rel)
    vault = Vault(root)

    result, code = submit_plan(vault, _plan(vault, [_repair_op(vault)]), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-repair-1"]
    assert _record(root, "op-repair-1")["canonical_targets"] == [real_rel]

    result, code = approve(Vault(root), "op-repair-1", "owner", now=NOW)

    assert code == 0 and result["ok"] is True
    assert result["applied_paths"] == [EVIDENCE_PATH]
    expected = REPAIR_LOG.replace(UNCITED_LINE + "\n", REPAIRED_LINE + "\n")
    assert (root / real_rel).read_text(encoding="utf-8") == expected
    assert (root / EVIDENCE_PATH).is_symlink()
    assert (root / EVIDENCE_PATH).read_text(encoding="utf-8") == expected
