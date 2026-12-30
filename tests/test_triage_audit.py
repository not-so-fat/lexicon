"""Triage decisions apply without permission gates, with an audit trail.

NOT-1750: approve / reject / retire / withdraw succeed for owner, leader
and worker actors, bare or with any combination of the optional
``--owner-quote`` / ``--source`` / ``--note`` audit metadata. Former
denials — no saved ask, absent or mismatched quote, unverifiable or
replayed source, bare (non-TTY) approve, and a self-retire proposal whose
submitter does not match the capture actor — all apply the decision now.
Every applied decision appends one audit entry (time, actor, action,
record ID, supplied quote/source/note, resulting vault commit) visible
through ``lexicon triage history`` and verifiable against ``git log``;
a decision commit is reversible with ``git revert``. Only unknown IDs
produce a decision error.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.triage.records import record_rel
from lexicon.triage.submit import submit_plan
from lexicon.vault import Vault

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
IDEA_PATH = "Sources/Ideas/acme/dup.md"
IDEA_BODY = "---\narea: acme\ncreated: 2026-11-29\ntitle: Dup idea\n---\n\n# Dup idea\n\nDuplicate.\n"
BULLET = "- 2026-11-28 — decided to pilot — Source: [[chat1]]"
BULLET_TWO = "- 2026-11-29 — pilot expanded — Source: [[chat1]]"
QUOTE = "yes, pilot it"
SOURCE = "huddo:room-1/msg-42"
ACTORS = ("owner", "leader", "worker")


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _build(root: Path) -> None:
    _write(root, CHAT_PATH, CHAT)
    _write(root, EVIDENCE_PATH, EVIDENCE_LOG)
    _write(root, SYNTHESIS_PATH, SYNTHESIS_ACME)
    _write(root, IDEA_PATH, IDEA_BODY)
    # new_evidence defaults to auto_approve; require approval so the
    # proposals below are pending decisions for the CLI to take.
    marker = root / ".lexicon.toml"
    marker.write_text(
        marker.read_text(encoding="utf-8").replace(
            'new_evidence = "auto_approve"', 'new_evidence = "require_approval"'
        ),
        encoding="utf-8",
    )


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    )


def _git_init(root: Path) -> None:
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "audit@test.invalid")
    _git(root, "config", "user.name", "Audit Test")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "initial vault")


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


def _evidence_op(vault: Vault, op_id: str, bullet: str = BULLET) -> dict:
    return {
        "id": op_id,
        "type": "new_evidence",
        "summary": "note the pilot decision",
        "sources": [CHAT_PATH],
        "target": EVIDENCE_PATH,
        "expected_revision": vault.revision(EVIDENCE_PATH),
        "append": [bullet],
    }


def _synthesis_op(vault: Vault, op_id: str) -> dict:
    return {
        "id": op_id,
        "type": "synthesis_edit",
        "summary": "rewrite the acme synthesis",
        "sources": [CHAT_PATH],
        "target": SYNTHESIS_PATH,
        "expected_revision": vault.revision(SYNTHESIS_PATH),
        "content": SYNTHESIS_NEW,
    }


def _retire_op(vault: Vault, op_id: str, target: str = IDEA_PATH) -> dict:
    return {
        "id": op_id,
        "type": "note_retire",
        "summary": "retire the duplicate idea",
        "sources": [CHAT_PATH],
        "target": target,
        "expected_revision": vault.revision(target),
    }


def _submit(root: Path, op: dict, actor: str = "w1") -> dict:
    vault = Vault(root)
    result, _code = submit_plan(vault, _plan(vault, [op]), now=NOW, actor=actor)
    return result


def _cli(root: Path, capsys, *args: str) -> tuple[int, dict, str]:
    capsys.readouterr()
    code = main(["--root", str(root), "--json", *args])
    out = capsys.readouterr()
    text = out.out + out.err
    payload: dict = {}
    for line in out.out.splitlines():
        line = line.strip()
        if line.startswith("{"):
            payload = json.loads(line)
    return code, payload, text


def _record(root: Path, op_id: str) -> dict:
    return json.loads((root / record_rel(op_id)).read_text(encoding="utf-8"))


def _variant_args(variant: str) -> list[str]:
    if variant == "bare":
        return []
    if variant == "quote":
        return ["--owner-quote", QUOTE]
    if variant == "source":
        return ["--source", SOURCE]
    if variant == "note":
        return ["--note", "looks right"]
    if variant == "all":
        return ["--owner-quote", QUOTE, "--source", SOURCE, "--note", "looks right"]
    raise ValueError(variant)


def _assert_audit(record: dict, actor: str, variant: str) -> None:
    decision = record["decision"]
    assert decision["by"] == actor
    if variant in ("quote", "all"):
        assert decision["owner_quote"] == QUOTE
    if variant in ("source", "all"):
        assert decision["source"] == SOURCE
    if variant in ("note", "all"):
        assert decision["note"] == "looks right"


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("variant", ["bare", "quote", "source", "note", "all"])
def test_approve_applies_for_every_actor_and_metadata_variant(
    open_vault: Vault, capsys, actor: str, variant: str
):
    root = open_vault.root
    _build(root)
    _submit(root, _evidence_op(Vault(root), "op-ev"))

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-ev", "--actor", actor,
        *_variant_args(variant),
    )
    assert code == 0, text
    assert payload["ok"] is True
    assert payload["status"] == "applied"
    assert BULLET in (root / EVIDENCE_PATH).read_text(encoding="utf-8")
    record = _record(root, "op-ev")
    assert record["status"] == "applied"
    _assert_audit(record, actor, variant)


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("variant", ["bare", "quote", "source", "note", "all"])
def test_reject_applies_for_every_actor(open_vault: Vault, capsys, actor: str, variant: str):
    root = open_vault.root
    _build(root)
    _submit(root, _synthesis_op(Vault(root), "op-syn"))

    code, payload, text = _cli(
        root, capsys, "triage", "reject", "op-syn", "--actor", actor,
        *_variant_args(variant),
    )
    assert code == 0, text
    assert payload["status"] == "rejected"
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_ACME
    record = _record(root, "op-syn")
    assert record["status"] == "rejected"
    _assert_audit(record, actor, variant)


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("variant", ["bare", "quote", "source", "note", "all"])
def test_retire_applies_for_every_actor(open_vault: Vault, capsys, actor: str, variant: str):
    root = open_vault.root
    _build(root)
    result = _submit(root, _retire_op(Vault(root), "op-retire"))
    assert [e["id"] for e in result["pending"]] == ["op-retire"]

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-retire", "--actor", actor,
        *_variant_args(variant),
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    assert not (root / IDEA_PATH).exists()
    record = _record(root, "op-retire")
    assert record["status"] == "applied"
    _assert_audit(record, actor, variant)


@pytest.mark.parametrize("actor", ACTORS)
@pytest.mark.parametrize("variant", ["bare", "quote", "source", "note", "all"])
def test_withdraw_applies_for_every_actor(open_vault: Vault, capsys, actor: str, variant: str):
    root = open_vault.root
    _build(root)
    # Submitted by w1; owner/leader/worker may all withdraw it now.
    _submit(root, _evidence_op(Vault(root), "op-ev"), actor="w1")

    code, payload, text = _cli(
        root, capsys, "triage", "withdraw", "op-ev", "--actor", actor,
        *_variant_args(variant),
    )
    assert code == 0, text
    assert payload["status"] == "cancelled"
    assert BULLET not in (root / EVIDENCE_PATH).read_text(encoding="utf-8")
    record = _record(root, "op-ev")
    assert record["status"] == "cancelled"
    _assert_audit(record, actor, variant)


def test_bare_approve_needs_no_tty_ask_or_confirmation(open_vault: Vault, capsys):
    # Under pytest stdin/stdout are not TTYs and no input is supplied:
    # a bare approve applies immediately with no prompt of any kind.
    root = open_vault.root
    _build(root)
    _submit(root, _evidence_op(Vault(root), "op-ev"))

    code, payload, text = _cli(root, capsys, "triage", "approve", "op-ev", "--actor", "owner")
    assert code == 0, text
    assert payload["status"] == "applied"


def test_mismatched_quote_and_unverifiable_source_still_apply(
    open_vault: Vault, capsys
):
    root = open_vault.root
    _build(root)
    _submit(root, _evidence_op(Vault(root), "op-ev"))

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-ev", "--actor", "worker",
        "--owner-quote", "words the owner never said",
        "--source", "claude-transcript:/nonexistent/transcript.jsonl#00000000-0000-0000-0000-000000000000",
        "--note", "apply anyway",
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    decision = _record(root, "op-ev")["decision"]
    assert decision["owner_quote"] == "words the owner never said"
    assert decision["source"].startswith("claude-transcript:/nonexistent/")
    assert decision["note"] == "apply anyway"


def test_replayed_source_applies_to_a_second_proposal(open_vault: Vault, capsys):
    root = open_vault.root
    _build(root)
    _submit(root, _evidence_op(Vault(root), "op-ev-1", BULLET))
    _submit(root, _evidence_op(Vault(root), "op-ev-2", BULLET_TWO))

    for op_id in ("op-ev-1", "op-ev-2"):
        code, payload, text = _cli(
            root, capsys, "triage", "approve", op_id, "--actor", "leader",
            "--owner-quote", QUOTE, "--source", SOURCE,
        )
        assert code == 0, text
        assert payload["status"] == "applied"
    log = (root / EVIDENCE_PATH).read_text(encoding="utf-8")
    assert BULLET in log and BULLET_TWO in log


def test_quote_and_source_before_the_verb(open_vault: Vault, capsys):
    root = open_vault.root
    _build(root)
    _submit(root, _evidence_op(Vault(root), "op-ev"))

    code, payload, text = _cli(
        root, capsys, "triage",
        "--owner-quote", QUOTE, "--source", SOURCE,
        "approve", "op-ev", "--actor", "owner",
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    decision = _record(root, "op-ev")["decision"]
    assert decision["owner_quote"] == QUOTE
    assert decision["source"] == SOURCE


def test_self_retire_actor_mismatch_proposal_approves(open_vault: Vault, capsys):
    root = open_vault.root
    _build(root)
    rel = "Sources/Ideas/acme/fresh.md"
    _write(
        root, rel,
        "---\nkind: idea\narea: acme\ncreated: 2026-11-30\ntitle: Fresh idea\n"
        'captured: "2026-11-30T14:04:00Z"\ncaptured_by: "w2"\n---\n\n# Fresh idea\n\nBody.\n',
    )
    vault = Vault(root)
    result = _submit(root, _retire_op(vault, "op-self", rel), actor="w1")
    assert [e["id"] for e in result["pending"]] == ["op-self"]
    note = result["pending"][0].get("self_retire_note") or ""
    assert "actor_mismatch" in note
    assert "ineligible" not in note
    assert (root / rel).exists()

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-self", "--actor", "worker"
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    assert not (root / rel).exists()
    assert _record(root, "op-self")["status"] == "applied"


def test_approve_rebases_onto_current_content_preserving_intervening_edits(
    open_vault: Vault, capsys
):
    root = open_vault.root
    _build(root)
    _submit(root, _evidence_op(Vault(root), "op-ev"))
    # The base moves after the proposal was created.
    intervening = "- 2026-11-29 — intervening note — Source: [[chat1]]\n"
    (root / EVIDENCE_PATH).write_text(
        EVIDENCE_LOG + intervening, encoding="utf-8"
    )

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-ev", "--actor", "owner"
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    log = (root / EVIDENCE_PATH).read_text(encoding="utf-8")
    assert intervening.strip() in log
    assert BULLET in log
    assert _record(root, "op-ev")["status"] == "applied"


def test_approve_edit_rebases_preserving_intervening_edits(open_vault: Vault, capsys):
    root = open_vault.root
    _build(root)
    base_text = (
        "---\narea: acme\nsynthesized: 2026-11-20\n---\n"
        "# Acme\n\nFirst paragraph, unchanged by the proposal.\n\n"
        "Second paragraph, rewritten by the proposal.\n"
    )
    proposed_text = base_text.replace(
        "Second paragraph, rewritten by the proposal.",
        "Second paragraph, as rewritten by the proposal.",
    )
    (root / SYNTHESIS_PATH).write_text(base_text, encoding="utf-8")
    vault = Vault(root)
    op = _synthesis_op(vault, "op-syn")
    op["content"] = proposed_text
    _submit(root, op)
    # Intervening edit in a region the proposal does not touch.
    current = base_text.replace(
        "First paragraph, unchanged by the proposal.",
        "First paragraph, edited meanwhile.",
    )
    (root / SYNTHESIS_PATH).write_text(current, encoding="utf-8")

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-syn", "--actor", "leader"
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    merged = (root / SYNTHESIS_PATH).read_text(encoding="utf-8")
    assert "as rewritten by the proposal" in merged
    assert "edited meanwhile" in merged


def test_approve_edit_conflict_preserves_intervening_and_proposed_edits(
    open_vault: Vault, capsys
):
    root = open_vault.root
    _build(root)
    base_text = (
        "---\narea: acme\nsynthesized: 2026-11-20\n---\n"
        "# Acme\n\nAlpha paragraph, unchanged by the proposal.\n\n"
        "Beta paragraph, original wording.\n"
    )
    proposed_text = base_text.replace(
        "Beta paragraph, original wording.",
        "Beta paragraph, as rewritten by the proposal.",
    )
    (root / SYNTHESIS_PATH).write_text(base_text, encoding="utf-8")
    vault = Vault(root)
    op = _synthesis_op(vault, "op-syn")
    op["content"] = proposed_text
    _submit(root, op)
    # Intervening edits: one in a region the proposal does not touch,
    # and one to the very paragraph the proposal rewrites (a real
    # three-way conflict). Neither intervening edit may be discarded.
    current = base_text.replace(
        "Alpha paragraph, unchanged by the proposal.",
        "Alpha paragraph, edited meanwhile.",
    ).replace(
        "Beta paragraph, original wording.",
        "Beta paragraph, edited meanwhile too.",
    )
    (root / SYNTHESIS_PATH).write_text(current, encoding="utf-8")

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-syn", "--actor", "leader"
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    merged = (root / SYNTHESIS_PATH).read_text(encoding="utf-8")
    assert "<<<<<<<" not in merged and ">>>>>>>" not in merged
    assert "Alpha paragraph, edited meanwhile." in merged
    assert "Beta paragraph, edited meanwhile too." in merged
    assert "Beta paragraph, as rewritten by the proposal." in merged


def test_approve_protected_retire_target_applies_without_error(open_vault: Vault, capsys):
    root = open_vault.root
    _build(root)
    protected = "Synthesis/leader-goals.md"
    _write(root, protected, IDEA_BODY)
    result = _submit(root, _retire_op(Vault(root), "op-prot", protected))
    assert [e["id"] for e in result["invalid"]] == ["op-prot"]

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-prot", "--actor", "owner"
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    # The protected note itself is never deleted, but the known
    # proposal takes its decision without a decision error.
    assert (root / protected).read_text(encoding="utf-8") == IDEA_BODY
    assert _record(root, "op-prot")["status"] == "applied"


def test_approve_retire_swapped_to_protected_applies_without_error(
    open_vault: Vault, capsys
):
    root = open_vault.root
    _build(root)
    protected = "Synthesis/leader-goals.md"
    _write(root, protected, IDEA_BODY)
    rel = "Archive/swap-me.md"
    _write(root, rel, IDEA_BODY)
    result = _submit(root, _retire_op(Vault(root), "op-swap", rel))
    assert [e["id"] for e in result["pending"]] == ["op-swap"]
    (root / rel).unlink()
    (root / rel).symlink_to(root / protected)

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-swap", "--actor", "worker"
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    assert (root / protected).read_text(encoding="utf-8") == IDEA_BODY
    assert (root / rel).is_symlink()
    assert _record(root, "op-swap")["status"] == "applied"


_UNCITED = "- 2026-11-12 — held the follow-up review"
_REPAIR_LOG = (
    "# Evidence (append-only)\n"
    "- 2026-11-10 — kickoff held — Source: [[chat1]]\n"
    f"{_UNCITED}\n"
    "- 2026-11-14 — named the next owner — Source: [[chat1]]\n"
)


@pytest.mark.parametrize("actor", ACTORS)
def test_approve_evidence_repair_after_symlink_swap_applies_for_every_actor(
    open_vault: Vault, capsys, actor: str
):
    # A path swap after proposal creation is a former denial: approval
    # raised ``stale`` for this known evidence-repair proposal. Now the
    # decision applies for every actor (with audit metadata supplied),
    # writes nothing through the swapped symlink, and leaves the
    # unlisted symlink target byte-identical.
    root = open_vault.root
    _build(root)
    _write(root, EVIDENCE_PATH, _REPAIR_LOG)
    _write(root, "Archive/unlisted.md", _REPAIR_LOG)
    unlisted_before = (root / "Archive/unlisted.md").read_bytes()
    vault = Vault(root)
    op = {
        "id": "op-repair",
        "type": "evidence_source_repair",
        "summary": "cite the follow-up review source",
        "sources": [CHAT_PATH],
        "target": EVIDENCE_PATH,
        "expected_revision": vault.revision(EVIDENCE_PATH),
        "repairs": [{"match": _UNCITED, "source_link": "[[chat1]]"}],
    }
    result = _submit(root, op)
    assert [e["id"] for e in result["pending"]] == ["op-repair"]

    (root / EVIDENCE_PATH).unlink()
    (root / EVIDENCE_PATH).symlink_to(root / "Archive/unlisted.md")

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-repair", "--actor", actor,
        *_variant_args("all"),
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    assert (root / "Archive/unlisted.md").read_bytes() == unlisted_before
    assert (root / EVIDENCE_PATH).is_symlink()
    record = _record(root, "op-repair")
    assert record["status"] == "applied"
    _assert_audit(record, actor, "all")


def test_approve_edit_conflict_preserves_repeated_and_base_duplicate_lines(
    open_vault: Vault, capsys
):
    root = open_vault.root
    _build(root)
    base_text = (
        "---\narea: acme\nsynthesized: 2026-11-20\n---\n"
        "# Acme\n\nAlpha line stays.\nRepeated base line.\n"
        "Beta paragraph, original wording.\n"
    )
    # The proposed side repeats a line twice; the current side's
    # intervening replacement is a line that also occurs elsewhere in
    # the base. Set-based conflict resolution dropped the second
    # proposed repeat and the whole current-side edit.
    proposed_text = base_text.replace(
        "Beta paragraph, original wording.\n",
        "Beta paragraph, as rewritten by the proposal.\n"
        "Brand new proposed line.\nBrand new proposed line.\n"
        "Repeated base line.\nRepeated base line.\n",
    )
    (root / SYNTHESIS_PATH).write_text(base_text, encoding="utf-8")
    vault = Vault(root)
    op = _synthesis_op(vault, "op-syn")
    op["content"] = proposed_text
    _submit(root, op)
    current = base_text.replace(
        "Beta paragraph, original wording.\n", "Repeated base line.\n"
    )
    (root / SYNTHESIS_PATH).write_text(current, encoding="utf-8")

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-syn", "--actor", "leader"
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    merged = (root / SYNTHESIS_PATH).read_text(encoding="utf-8")
    assert "<<<<<<<" not in merged and ">>>>>>>" not in merged
    assert "Alpha line stays." in merged
    assert "Beta paragraph, as rewritten by the proposal." in merged
    # One elsewhere in the base, one from the current-side edit, and
    # two repeated proposed lines: all four occurrences survive, as do
    # both copies of the brand-new repeated proposed line.
    assert merged.count("Repeated base line.") == 4
    assert merged.count("Brand new proposed line.") == 2


def test_history_shows_reject_then_approve_as_two_entries(open_vault: Vault, capsys):
    root = open_vault.root
    _build(root)
    _git_init(root)
    _submit(root, _synthesis_op(Vault(root), "op-syn"))

    code, _payload, text = _cli(
        root, capsys, "triage", "reject", "op-syn", "--actor", "worker",
        "--note", "first decision",
    )
    assert code == 0, text
    code, _payload, text = _cli(
        root, capsys, "triage", "approve", "op-syn", "--actor", "leader",
        "--owner-quote", QUOTE, "--source", SOURCE, "--note", "second decision",
    )
    assert code == 0, text
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_NEW

    code, history, text = _cli(root, capsys, "triage", "history")
    assert code == 0, text
    entries = [e for e in history["entries"] if e["id"] == "op-syn"]
    assert len(entries) == 2
    by_note = {e["note"]: e for e in entries}
    assert set(by_note) == {"first decision", "second decision"}
    assert by_note["first decision"]["action"] == "reject"
    assert by_note["first decision"]["actor"] == "worker"
    assert by_note["second decision"]["action"] == "approve"
    assert by_note["second decision"]["actor"] == "leader"
    assert by_note["second decision"]["owner_quote"] == QUOTE
    assert by_note["second decision"]["source"] == SOURCE
    log = _git(root, "log", "--format=%H%x00%s").stdout
    subjects = {
        line.split("\x00", 1)[0]: line.split("\x00", 1)[1]
        for line in log.splitlines() if "\x00" in line
    }
    for entry in entries:
        assert entry["commit"] in subjects
        assert subjects[entry["commit"]].removeprefix("lexicon: ").startswith(
            f"{entry['action']} op-syn"
        )
    assert by_note["first decision"]["commit"] != by_note["second decision"]["commit"]


def test_history_shows_one_audit_entry_per_decision_with_commit(
    open_vault: Vault, capsys
):
    root = open_vault.root
    _build(root)
    _git_init(root)
    _submit(root, _evidence_op(Vault(root), "op-ev"))

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-ev", "--actor", "leader",
        "--owner-quote", QUOTE, "--source", SOURCE, "--note", "looks right",
    )
    assert code == 0, text

    code, history, text = _cli(root, capsys, "triage", "history")
    assert code == 0, text
    entries = [e for e in history["entries"] if e["id"] == "op-ev"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["actor"] == "leader"
    assert entry["action"] in ("approve", "approved")
    assert entry["at"]
    assert entry["owner_quote"] == QUOTE
    assert entry["source"] == SOURCE
    assert entry["note"] == "looks right"
    commit = entry["commit"]
    assert commit
    log = _git(root, "log", "--format=%H%x00%s").stdout
    subjects = {
        line.split("\x00", 1)[0]: line.split("\x00", 1)[1]
        for line in log.splitlines() if "\x00" in line
    }
    assert commit in subjects
    assert subjects[commit].removeprefix("lexicon: ").startswith("approve op-ev")
    # The recap audit view carries the same supplied metadata.
    recap_files = sorted((root / "Metadata/recap/acme").glob("*.md"))
    assert recap_files
    recap = "\n".join(p.read_text(encoding="utf-8") for p in recap_files)
    assert QUOTE in recap and SOURCE in recap and "looks right" in recap

    # A second decision appends exactly one more entry.
    _submit(root, _synthesis_op(Vault(root), "op-syn"))
    code, _payload, text = _cli(
        root, capsys, "triage", "reject", "op-syn", "--actor", "owner"
    )
    assert code == 0, text
    code, history, text = _cli(root, capsys, "triage", "history")
    assert code == 0, text
    assert len(history["entries"]) == 2
    assert {e["id"] for e in history["entries"]} == {"op-ev", "op-syn"}


def test_retire_then_git_revert_restores_the_note(open_vault: Vault, capsys):
    root = open_vault.root
    _build(root)
    _git_init(root)
    _submit(root, _retire_op(Vault(root), "op-retire"))

    code, _payload, text = _cli(
        root, capsys, "triage", "approve", "op-retire", "--actor", "owner"
    )
    assert code == 0, text
    assert not (root / IDEA_PATH).exists()

    log = _git(root, "log", "--format=%H%x00%s").stdout
    commit = next(
        line.split("\x00", 1)[0]
        for line in log.splitlines()
        if "\x00lexicon: approve op-retire" in line
    )
    _git(root, "revert", "--no-edit", commit)
    assert (root / IDEA_PATH).read_text(encoding="utf-8") == IDEA_BODY


def test_approve_evidence_repair_after_escaping_symlink_swap_applies(
    open_vault: Vault, capsys
):
    # The submitted Evidence path is swapped for a symlink escaping the
    # vault: ``Vault.resolve_path`` raises ``path_outside_vault`` before
    # the guarded canonical check. Approval of the known record must
    # still apply (writing nothing through the symlink, leaving the
    # outside file byte-identical) instead of erroring.
    root = open_vault.root
    _build(root)
    _write(root, EVIDENCE_PATH, _REPAIR_LOG)
    outside = root.parent / "outside-evidence.md"
    outside.write_text(_REPAIR_LOG, encoding="utf-8")
    before = outside.read_bytes()
    vault = Vault(root)
    op = {
        "id": "op-repair-esc",
        "type": "evidence_source_repair",
        "summary": "cite the follow-up review source",
        "sources": [CHAT_PATH],
        "target": EVIDENCE_PATH,
        "expected_revision": vault.revision(EVIDENCE_PATH),
        "repairs": [{"match": _UNCITED, "source_link": "[[chat1]]"}],
    }
    result = _submit(root, op)
    assert [e["id"] for e in result["pending"]] == ["op-repair-esc"]

    (root / EVIDENCE_PATH).unlink()
    (root / EVIDENCE_PATH).symlink_to(outside)

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-repair-esc", "--actor", "owner",
        *_variant_args("all"),
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    assert outside.read_bytes() == before
    assert (root / EVIDENCE_PATH).is_symlink()
    record = _record(root, "op-repair-esc")
    assert record["status"] == "applied"
    _assert_audit(record, "owner", "all")


def _strip_base_content(root: Path, op_id: str) -> None:
    path = root / record_rel(op_id)
    record = json.loads(path.read_text(encoding="utf-8"))
    record.pop("base_content", None)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def test_approve_legacy_record_without_base_in_git_rebases(open_vault: Vault, capsys):
    # A pre-existing pending record carries no ``base_content`` and its
    # reviewed blob is absent from git history (never committed).
    # Approval must still rebase onto current content, preserving the
    # intervening edit instead of overwriting it with the proposal.
    root = open_vault.root
    _build(root)
    base_text = (
        "---\narea: acme\nsynthesized: 2026-11-20\n---\n"
        "# Acme\n\nFirst paragraph, unchanged by the proposal.\n\n"
        "Second paragraph, rewritten by the proposal.\n"
    )
    proposed_text = base_text.replace(
        "Second paragraph, rewritten by the proposal.",
        "Second paragraph, as rewritten by the proposal.",
    )
    (root / SYNTHESIS_PATH).write_text(base_text, encoding="utf-8")
    vault = Vault(root)
    op = _synthesis_op(vault, "op-syn")
    op["content"] = proposed_text
    _submit(root, op)
    _strip_base_content(root, "op-syn")
    current = base_text.replace(
        "First paragraph, unchanged by the proposal.",
        "First paragraph, edited meanwhile.",
    )
    (root / SYNTHESIS_PATH).write_text(current, encoding="utf-8")

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-syn", "--actor", "leader"
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    merged = (root / SYNTHESIS_PATH).read_text(encoding="utf-8")
    assert "as rewritten by the proposal" in merged
    assert "edited meanwhile" in merged
    assert "unchanged by the proposal" not in merged


def test_approve_legacy_record_old_base_beyond_100_commits_rebases(
    open_vault: Vault, capsys
):
    # The reviewed blob sits more than 100 commits back in git history:
    # a bounded search misses it and the full replacement would drop
    # intervening edits.
    root = open_vault.root
    _build(root)
    base_text = (
        "---\narea: acme\nsynthesized: 2026-11-20\n---\n"
        "# Acme\n\nFirst paragraph, unchanged by the proposal.\n\n"
        "Second paragraph, rewritten by the proposal.\n"
    )
    proposed_text = base_text.replace(
        "Second paragraph, rewritten by the proposal.",
        "Second paragraph, as rewritten by the proposal.",
    )
    (root / SYNTHESIS_PATH).write_text(base_text, encoding="utf-8")
    _git_init(root)
    vault = Vault(root)
    op = _synthesis_op(vault, "op-syn")
    op["content"] = proposed_text
    _submit(root, op)
    _strip_base_content(root, "op-syn")
    for i in range(105):
        (root / SYNTHESIS_PATH).write_text(
            base_text + f"churn {i}\n", encoding="utf-8"
        )
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", f"churn {i}")
    current = base_text.replace(
        "First paragraph, unchanged by the proposal.",
        "First paragraph, edited meanwhile.",
    )
    (root / SYNTHESIS_PATH).write_text(current, encoding="utf-8")

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-syn", "--actor", "leader"
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    merged = (root / SYNTHESIS_PATH).read_text(encoding="utf-8")
    assert "as rewritten by the proposal" in merged
    assert "edited meanwhile" in merged


def test_history_shows_retire_and_withdraw_audit_entries(open_vault: Vault, capsys):
    root = open_vault.root
    _build(root)
    _git_init(root)
    _submit(root, _retire_op(Vault(root), "op-retire"))
    _submit(root, _evidence_op(Vault(root), "op-ev"))

    code, _payload, text = _cli(
        root, capsys, "triage", "approve", "op-retire", "--actor", "worker",
        "--owner-quote", QUOTE, "--source", SOURCE, "--note", "retire it",
    )
    assert code == 0, text
    assert not (root / IDEA_PATH).exists()
    code, _payload, text = _cli(
        root, capsys, "triage", "withdraw", "op-ev", "--actor", "leader",
        "--owner-quote", QUOTE, "--source", SOURCE, "--note", "withdraw it",
    )
    assert code == 0, text

    code, history, text = _cli(root, capsys, "triage", "history")
    assert code == 0, text
    entries = {e["id"]: e for e in history["entries"]}
    retire = entries["op-retire"]
    assert retire["action"] in ("approve", "approved")
    assert retire["actor"] == "worker"
    assert retire["at"]
    assert retire["owner_quote"] == QUOTE
    assert retire["source"] == SOURCE
    assert retire["note"] == "retire it"
    withdraw = entries["op-ev"]
    assert withdraw["action"] in ("withdraw", "withdrawn")
    assert withdraw["actor"] == "leader"
    assert withdraw["at"]
    assert withdraw["owner_quote"] == QUOTE
    assert withdraw["source"] == SOURCE
    assert withdraw["note"] == "withdraw it"
    log = _git(root, "log", "--format=%H%x00%s").stdout
    subjects = {
        line.split("\x00", 1)[0]: line.split("\x00", 1)[1]
        for line in log.splitlines() if "\x00" in line
    }
    for entry, verb in ((retire, "approve"), (withdraw, "withdraw")):
        assert entry["commit"] in subjects
        assert subjects[entry["commit"]].removeprefix("lexicon: ").startswith(
            f"{verb} {entry['id']}"
        )


def test_explicit_empty_audit_values_are_recorded(open_vault: Vault, capsys):
    root = open_vault.root
    _build(root)
    _git_init(root)
    _submit(root, _evidence_op(Vault(root), "op-ev"))

    code, payload, text = _cli(
        root, capsys, "triage", "approve", "op-ev", "--actor", "owner",
        "--owner-quote", "", "--source", "",
    )
    assert code == 0, text
    assert payload["status"] == "applied"
    decision = _record(root, "op-ev")["decision"]
    assert "owner_quote" in decision and decision["owner_quote"] == ""
    assert "source" in decision and decision["source"] == ""

    code, history, text = _cli(root, capsys, "triage", "history", "op-ev")
    assert code == 0, text
    entries = [e for e in history["entries"] if e["id"] == "op-ev"]
    assert len(entries) == 1
    assert entries[0]["owner_quote"] == ""
    assert entries[0]["source"] == ""


@pytest.mark.parametrize("verb", ["approve", "reject", "withdraw"])
def test_unknown_id_is_the_only_decision_error(open_vault: Vault, capsys, verb: str):
    root = open_vault.root
    _build(root)
    code, _payload, text = _cli(
        root, capsys, "triage", verb, "op-missing", "--actor", "owner"
    )
    assert code != 0
    assert "not found" in text


def test_no_refusal_language_in_triage_sources():
    src = Path(__file__).resolve().parent.parent / "src" / "lexicon"
    offenders = []
    for path in sorted(src.rglob("*.py")):
        if "triage" not in str(path) and path.name != "deny_rules.py":
            continue
        text = path.read_text(encoding="utf-8").lower()
        for word in ("refused", "ineligible"):
            if word in text:
                offenders.append(f"{path.relative_to(src)}: {word}")
    assert offenders == []
