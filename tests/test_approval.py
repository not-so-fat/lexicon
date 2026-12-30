"""Owner approval: pending review, approve, and reject.

Every test builds a temporary vault, never a real one. Vault content is
generic fixture data; no person is ever named.
"""

from __future__ import annotations

import fnmatch
import io
import json
import os
import select
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import lexicon
from lexicon import deny_rules
from lexicon.cli import main
from lexicon.errors import LexiconError
from lexicon.triage.approval import approve, list_pending, record_ask, reject
from lexicon.triage import attestation as attestation_mod
from lexicon.triage import source_evidence as source_evidence_mod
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
DIRECTION_PATH = "Synthesis/Direction/acme.md"
DIRECTION_ACME = (
    "---\narea: acme\ndirection_updated: 2026-11-01\n---\n"
    "# Direction — Acme\n\n## Purpose\n\nWhy this area exists.\n"
)
DIRECTION_NEW = DIRECTION_ACME + "\n## Principles\n\n- P1 — pilot first (adopted 2026-11-28)\n"
BULLET = "- 2026-11-28 — decided to pilot — Source: [[chat1]]"
BULLET_TWO = "- 2026-11-29 — pilot expanded — Source: [[chat1]]"


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _build_vault(root: Path) -> None:
    _write(root, CHAT_PATH, CHAT)
    _write(root, EVIDENCE_PATH, EVIDENCE_LOG)
    _write(root, SYNTHESIS_PATH, SYNTHESIS_ACME)
    _write(root, DIRECTION_PATH, DIRECTION_ACME)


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


def _record(root: Path, op_id: str) -> dict:
    return json.loads((root / record_rel(op_id)).read_text(encoding="utf-8"))


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file() and ".git/" not in str(path.relative_to(root))
    }


def _decision_lines(text: str, op_id: str) -> list[str]:
    """Dated decision lines mentioning ``op_id`` (submit entries excluded)."""
    return [
        line
        for line in text.splitlines()
        if line.startswith("- 2026-") and op_id in line
    ]


def _craft_applied(root: Path, op_id: str) -> dict:
    """Write one applied direction record related to the _submit_pair plan."""
    record: dict = {
        "id": op_id,
        "plan_id": "plan-1",
        "area": "acme",
        "kind": "triage",
        "change_type": "direction_edit",
        "target": DIRECTION_PATH,
        "summary": f"applied replacement {op_id}",
        "sources": [CHAT_PATH],
        "plan_sources": [{"path": CHAT_PATH, "revision": None}],
        "expected_revision": None,
        "payload": {"content": DIRECTION_NEW},
        "proposed_diff": "diff",
        "prerequisites": [],
        "status": "applied",
        "decision": {
            "decision": "approved", "by": "owner",
            "at": "2026-11-25T11:00:00+00:00", "note": None,
        },
        "result": {"applied_paths": [DIRECTION_PATH], "result_revision": "sha256:x"},
        "errors": [],
        "created_at": "2026-11-02T10:00:00+00:00",
        "updated_at": "2026-11-25T11:00:00+00:00",
    }
    _write(root, record_rel(op_id), json.dumps(record, indent=2) + "\n")
    return record


def _submit_pair(open_vault: Vault) -> Path:
    """Submit pending synthesis S with auto evidence E waiting on S."""
    root = open_vault.root
    _build_vault(root)
    vault = Vault(root)
    ops = [
        _synthesis_op(vault, op_id="op-syn-s"),
        _evidence_op(vault, op_id="op-ev-e", depends_on=["op-syn-s"]),
    ]
    result, code = submit_plan(vault, _plan(vault, ops), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-syn-s"]
    assert [entry["id"] for entry in result["waiting"]] == ["op-ev-e"]
    return root


# ------------------------------------------------- main approval flow (NOT-698) ---


def test_approve_applies_pending_and_releases_waiting(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    before_synthesis = (root / SYNTHESIS_PATH).read_bytes()
    vault = Vault(root)
    ops = [
        _synthesis_op(vault, op_id="op-syn-s"),
        _evidence_op(vault, op_id="op-ev-e", depends_on=["op-syn-s"]),
    ]
    result, code = submit_plan(vault, _plan(vault, ops), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["pending"]] == ["op-syn-s"]
    assert [entry["id"] for entry in result["waiting"]] == ["op-ev-e"]

    listed = list_pending(Vault(root))
    assert listed["ok"] is True
    by_id = {item["id"]: item for item in listed["items"]}
    assert set(by_id) == {"op-syn-s", "op-ev-e"}
    assert by_id["op-syn-s"]["status"] == "pending"
    assert by_id["op-syn-s"]["proposed_diff"] != ""
    assert "New read after the pilot decision" in by_id["op-syn-s"]["proposed_diff"]
    assert by_id["op-syn-s"]["sources"] == [CHAT_PATH]
    assert by_id["op-ev-e"]["status"] == "waiting"
    assert by_id["op-ev-e"]["prerequisites"] == ["op-syn-s"]
    assert (root / SYNTHESIS_PATH).read_bytes() == before_synthesis

    decision, code = approve(Vault(root), "op-syn-s", "owner", now=NOW)
    assert code == 0
    assert decision["ok"] is True
    assert decision["status"] == "applied"
    assert decision["decision"]["decision"] == "approved"
    assert decision["decision"]["by"] == "owner"
    assert SYNTHESIS_PATH in decision["applied_paths"]
    assert "op-ev-e" in decision["released"]
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_NEW
    applied_record = _record(root, "op-syn-s")
    assert applied_record["status"] == "applied"
    assert applied_record["decision"]["decision"] == "approved"
    assert applied_record["result"]["applied_paths"] == [SYNTHESIS_PATH]
    assert _record(root, "op-ev-e")["status"] == "applied"
    assert BULLET in (root / EVIDENCE_PATH).read_text(encoding="utf-8")

    snapshot = _snapshot(root)
    again, code = approve(Vault(root), "op-syn-s", "owner", now=NOW)
    assert code == 0
    assert again["status"] == "applied"
    assert _snapshot(root) == snapshot

    recap = (root / "Metadata/recap/acme/2026-11.md").read_text(encoding="utf-8")
    assert len(_decision_lines(recap, "op-syn-s")) == 1
    assert "approved op-ev-e" not in recap  # auto-release is not an owner decision


def test_require_policy_dependent_becomes_pending(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    vault = Vault(root)
    ops = [
        _synthesis_op(vault, op_id="op-syn-s"),
        {
            "id": "op-dir-d",
            "type": "direction_edit",
            "summary": "add the pilot principle",
            "sources": [CHAT_PATH],
            "target": DIRECTION_PATH,
            "expected_revision": vault.revision(DIRECTION_PATH),
            "content": DIRECTION_NEW,
            "depends_on": ["op-syn-s"],
        },
    ]
    result, code = submit_plan(vault, _plan(vault, ops), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["waiting"]] == ["op-dir-d"]

    decision, code = approve(Vault(root), "op-syn-s", "owner", now=NOW)
    assert code == 0
    assert "op-dir-d" in decision["released"]
    assert _record(root, "op-dir-d")["status"] == "pending"
    assert (root / DIRECTION_PATH).read_text(encoding="utf-8") == DIRECTION_ACME

    decision, code = approve(Vault(root), "op-dir-d", "owner", now=NOW)
    assert code == 0
    assert (root / DIRECTION_PATH).read_text(encoding="utf-8") == DIRECTION_NEW
    assert _record(root, "op-dir-d")["status"] == "applied"


def test_pending_area_filter_and_all(open_vault: Vault, capsys):
    root = _submit_pair(open_vault)
    assert {item["id"] for item in list_pending(Vault(root), area="acme")["items"]} == {
        "op-syn-s",
        "op-ev-e",
    }
    assert list_pending(Vault(root), area="other")["items"] == []

    decision, code = approve(Vault(root), "op-syn-s", "owner", now=NOW)
    assert code == 0
    assert list_pending(Vault(root))["items"] == []
    resolved = list_pending(Vault(root), include_all=True)["items"]
    by_id = {item["id"]: item for item in resolved}
    assert by_id["op-syn-s"]["status"] == "applied"
    assert by_id["op-ev-e"]["status"] == "applied"

    assert main(["--root", str(root), "--json", "triage", "pending", "--all"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert {item["id"] for item in payload["items"]} == {"op-syn-s", "op-ev-e"}
    assert main(["--root", str(root), "triage", "pending"]) == 0
    assert "op-syn-s" not in capsys.readouterr().out


# ------------------------------------------------- stale and reject (NOT-698) ---


def test_approve_after_target_change_goes_stale(open_vault: Vault):
    root = _submit_pair(open_vault)
    edited = SYNTHESIS_ACME + "\nOwner note added after submission.\n"
    (root / SYNTHESIS_PATH).write_text(edited, encoding="utf-8")

    decision, code = approve(Vault(root), "op-syn-s", "owner", now=NOW)
    assert code == 1
    assert decision["ok"] is False
    assert decision["status"] == "stale"
    assert decision["returned_to_agent"] is True
    assert decision["applied_paths"] == []
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == edited
    record = _record(root, "op-syn-s")
    assert record["status"] == "stale"
    assert record["decision"]["decision"] == "approved"
    assert record["result"] is None
    assert [entry["code"] for entry in record["errors"]] and "stale" in [
        entry["code"] for entry in record["errors"]
    ]
    assert _record(root, "op-ev-e")["status"] == "waiting"

    recap = (root / "Metadata/recap/acme/2026-11.md").read_text(encoding="utf-8")
    assert len(_decision_lines(recap, "op-syn-s")) == 1

    # A stale record is no longer decidable.
    decision, code = approve(Vault(root), "op-syn-s", "owner", now=NOW)
    assert code == 1
    assert decision["reason"] == "not_pending"


def test_reject_cancels_dependents_transitively(open_vault: Vault):
    root = open_vault.root
    _build_vault(root)
    vault = Vault(root)
    ops = [
        _synthesis_op(vault, op_id="op-syn-s"),
        _evidence_op(vault, op_id="op-ev-e", depends_on=["op-syn-s"]),
        _evidence_op(
            vault,
            op_id="op-ev-f",
            depends_on=["op-ev-e"],
            append=[BULLET_TWO],
            summary="note the expansion",
        ),
    ]
    result, code = submit_plan(vault, _plan(vault, ops), now=NOW)
    assert code == 0
    assert [entry["id"] for entry in result["waiting"]] == ["op-ev-e", "op-ev-f"]
    before_evidence = (root / EVIDENCE_PATH).read_bytes()
    before_synthesis = (root / SYNTHESIS_PATH).read_bytes()

    decision, code = reject(Vault(root), "op-syn-s", "owner", note="not yet", now=NOW)
    assert code == 0
    assert decision["ok"] is True
    assert decision["status"] == "rejected"
    assert decision["decision"] == {
        "decision": "rejected",
        "by": "owner",
        "at": decision["decision"]["at"],
        "note": "not yet",
    }
    assert decision["cancelled"] == ["op-ev-e", "op-ev-f"]
    assert decision["applied_paths"] == []
    assert _record(root, "op-syn-s")["status"] == "rejected"
    assert _record(root, "op-ev-e")["status"] == "cancelled"
    assert _record(root, "op-ev-f")["status"] == "cancelled"
    assert (root / EVIDENCE_PATH).read_bytes() == before_evidence
    assert (root / SYNTHESIS_PATH).read_bytes() == before_synthesis

    recap = (root / "Metadata/recap/acme/2026-11.md").read_text(encoding="utf-8")
    assert len(_decision_lines(recap, "op-syn-s")) == 1

    snapshot = _snapshot(root)
    again, code = reject(Vault(root), "op-syn-s", "owner", now=NOW)
    assert code == 0
    assert again["status"] == "rejected"
    assert _snapshot(root) == snapshot

    # A rejected record can never be approved afterwards.
    decision, code = approve(Vault(root), "op-syn-s", "owner", now=NOW)
    assert code == 1
    assert decision["ok"] is False
    assert decision["reason"] == "not_pending"
    assert decision["error"]["code"] == "not_pending"
    assert _snapshot(root) == snapshot


def test_reject_waiting_leaves_prerequisite_pending(open_vault: Vault):
    root = _submit_pair(open_vault)
    decision, code = reject(Vault(root), "op-ev-e", "owner", now=NOW)
    assert code == 0
    assert decision["cancelled"] == []
    assert _record(root, "op-ev-e")["status"] == "rejected"
    assert _record(root, "op-syn-s")["status"] == "pending"


def test_unknown_approval_id_is_not_found(open_vault: Vault):
    root = _submit_pair(open_vault)
    with pytest.raises(LexiconError) as excinfo:
        approve(Vault(root), "op-nope-1", "owner")
    assert excinfo.value.code == "not_found"
    with pytest.raises(LexiconError) as excinfo:
        reject(Vault(root), "op-nope-1", "owner")
    assert excinfo.value.code == "not_found"


# ------------------------------------------------- owner TTY guard (NOT-698) ---


def _cli_env() -> dict[str, str]:
    srcdir = str(Path(lexicon.__file__).resolve().parent.parent)
    env = dict(os.environ)
    env["PYTHONPATH"] = srcdir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


def test_non_tty_approve_and_reject_are_refused(open_vault: Vault):
    root = _submit_pair(open_vault)
    env = _cli_env()
    for argv in (
        ["triage", "approve", "op-syn-s"],
        ["triage", "approve", "op-syn-s", "--yes"],
        ["triage", "approve", "op-syn-s", "--note", "hi", "--yes"],
        ["triage", "reject", "op-syn-s", "--yes"],
    ):
        with open("/dev/null", encoding="utf-8") as devnull:
            proc = subprocess.run(
                [sys.executable, "-m", "lexicon", "--root", str(root), *argv],
                stdin=devnull,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                timeout=60,
            )
        assert proc.returncode == 2, (argv, proc.stdout, proc.stderr)
        assert "owner_confirmation_required" in proc.stderr
    assert _record(root, "op-syn-s")["status"] == "pending"
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_ACME


def test_pty_approve_answering_yes_applies(open_vault: Vault):
    import pty

    root = _submit_pair(open_vault)
    master, slave = pty.openpty()
    proc = subprocess.Popen(
        [sys.executable, "-m", "lexicon", "--root", str(root), "triage", "approve", "op-syn-s"],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=_cli_env(),
        close_fds=True,
    )
    os.close(slave)
    output = b""
    answered = False
    deadline = time.time() + 60
    try:
        while True:
            if proc.poll() is not None:
                break
            if time.time() > deadline:
                proc.kill()
                pytest.fail(f"pty approve timed out; output so far: {output!r}")
            ready, _, _ = select.select([master], [], [], 1.0)
            if not ready:
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
            if not answered and b"Type 'yes'" in output:
                os.write(master, b"yes\n")
                answered = True
        # Drain any remaining output after exit.
        while True:
            ready, _, _ = select.select([master], [], [], 0.2)
            if not ready:
                break
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
    finally:
        os.close(master)
        proc.wait(timeout=60)
    assert answered, f"never saw the confirmation prompt: {output!r}"
    assert proc.returncode == 0, output.decode("utf-8", "replace")
    assert b"New read after the pilot decision" in output  # the owner saw the diff
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_NEW
    assert _record(root, "op-syn-s")["status"] == "applied"
    assert _record(root, "op-ev-e")["status"] == "applied"


class _TtyIO(io.StringIO):
    def isatty(self) -> bool:  # noqa: D102
        return True


def test_declined_confirmation_changes_nothing(open_vault: Vault, monkeypatch):
    root = _submit_pair(open_vault)
    fake_out = _TtyIO()
    monkeypatch.setattr(sys, "stdin", _TtyIO("no\n"))
    monkeypatch.setattr(sys, "stdout", fake_out)
    snapshot = _snapshot(root)
    assert main(["--root", str(root), "triage", "approve", "op-syn-s"]) == 1
    out = fake_out.getvalue()
    assert "op-syn-s" in out and "Diff:" in out
    assert _snapshot(root) == snapshot
    assert _record(root, "op-syn-s")["status"] == "pending"


def test_yes_confirmation_applies_in_process(open_vault: Vault, monkeypatch):
    root = _submit_pair(open_vault)
    monkeypatch.setattr(sys, "stdin", _TtyIO("yes\n"))
    monkeypatch.setattr(sys, "stdout", _TtyIO())
    assert main(["--root", str(root), "triage", "approve", "op-syn-s"]) == 0
    assert _record(root, "op-syn-s")["status"] == "applied"
    assert (root / SYNTHESIS_PATH).read_text(encoding="utf-8") == SYNTHESIS_NEW


def test_approve_help_names_harness_denial(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["triage", "approve", "--help"])
    assert excinfo.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "harness permissions should deny unattested agents" in out
    assert "lexicon triage approve|reject" in out
    with pytest.raises(SystemExit) as excinfo:
        main(["triage", "reject", "--help"])
    assert excinfo.value.code == 0
    out = " ".join(capsys.readouterr().out.split())
    assert "harness permissions should deny unattested agents" in out
    assert "lexicon triage approve|reject" in out


# ------------------------------------------ authenticated owner chat path ---


def _attestation_signer(tmp_path: Path, monkeypatch):
    private = tmp_path / "owner-key"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(private)],
        check=True,
    )
    public = private.with_suffix(".pub").read_text(encoding="utf-8").strip()
    keyring = tmp_path / "owner-attestation-keys.json"
    keyring.write_text(json.dumps({
        "version": 1,
        "keys": [{
            "key_id": "leader-key-1",
            "channel": "leader-chat",
            "approver": "verified-owner",
            "public_key": public,
        }],
    }), encoding="utf-8")
    monkeypatch.setattr(attestation_mod, "keyring_path", lambda: keyring)

    def sign(
        vault: Vault, item_id: str, action: str, quote: str, evidence_id: str,
        replacement_id: str | None = None,
    ):
        issued = datetime.now(timezone.utc)
        payload = {
            "version": 1,
            "evidence_id": evidence_id,
            "vault_id": vault.config.vault_id,
            "item_id": item_id,
            "action": action,
            "quote": quote,
            "channel": "leader-chat",
            "issued_at": issued.isoformat(),
            "expires_at": (issued + timedelta(minutes=5)).isoformat(),
            "key_id": "leader-key-1",
        }
        if replacement_id is not None:
            payload["replacement_id"] = replacement_id
        statement = tmp_path / f"{evidence_id}.json"
        statement.write_bytes(attestation_mod._canonical(payload))
        subprocess.run(
            [
                "ssh-keygen", "-Y", "sign", "-q", "-f", str(private),
                "-n", attestation_mod.NAMESPACE, str(statement),
            ],
            check=True,
        )
        signature = statement.with_suffix(".json.sig").read_text(encoding="utf-8")
        return json.dumps({"payload": payload, "signature": signature})

    return sign


def _attested_cli_args(action: str, item_id: str, quote: str) -> list[str]:
    return [
        "triage", action, item_id,
        "--owner-quote", quote,
        "--channel", "leader-chat",
    ]


def _harness_attested_cli_args(action: str, item_id: str, quote: str) -> list[str]:
    return [
        "triage", "--owner-quote", quote, "--channel", "leader-chat",
        action, item_id,
    ]


def test_owner_attestation_trust_anchor_ignores_hostile_home(
    tmp_path: Path, monkeypatch
):
    attacker_home = tmp_path / "attacker-home"
    attacker_keyring = attacker_home / ".config/lexicon/owner-attestation-keys.json"
    attacker_keyring.parent.mkdir(parents=True)
    attacker_keyring.write_text(
        json.dumps({"version": 1, "keys": []}), encoding="utf-8"
    )
    monkeypatch.setenv("HOME", str(attacker_home))

    assert attestation_mod.keyring_path() == attestation_mod.SYSTEM_KEYRING_PATH
    assert attestation_mod.keyring_path() != attacker_keyring


def test_owner_attestation_verification_ignores_hostile_path(
    open_vault: Vault, tmp_path: Path, monkeypatch
):
    root = _submit_pair(open_vault)
    vault = Vault(root)
    sign = _attestation_signer(tmp_path, monkeypatch)
    quote = "I approve."
    token = json.loads(sign(vault, "op-syn-s", "approve", quote, "hostile-path"))
    token["signature"] = "fabricated signature"
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    fake_verifier = fake_bin / "ssh-keygen"
    fake_verifier.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_verifier.chmod(0o700)
    monkeypatch.setenv("PATH", str(fake_bin))
    monkeypatch.setenv("LD_PRELOAD", str(tmp_path / "attacker.so"))
    monkeypatch.setenv(attestation_mod.ATTESTATION_ENV, json.dumps(token))

    assert main([
        "--root", str(root), *_attested_cli_args("approve", "op-syn-s", quote)
    ]) == 2
    assert _record(root, "op-syn-s")["status"] == "pending"


def test_attested_approve_records_audit_and_commit_message(
    open_vault: Vault, tmp_path: Path, monkeypatch
):
    from lexicon import sync as sync_hooks

    root = _submit_pair(open_vault)
    vault = Vault(root)
    sign = _attestation_signer(tmp_path, monkeypatch)
    quote = "Approve this exact revision.\nShip it."
    monkeypatch.setenv(
        attestation_mod.ATTESTATION_ENV,
        sign(vault, "op-syn-s", "approve", quote, "chat-message-101"),
    )
    messages = []
    monkeypatch.setattr(
        sync_hooks, "post_write",
        lambda vault, changed, message: messages.append(message) or {"status": "test"},
    )
    assert main(["--root", str(root), *_attested_cli_args("approve", "op-syn-s", quote)]) == 0
    record = _record(root, "op-syn-s")
    audit = record["decision"]["attestation"]
    assert audit["owner_quote"] == quote
    assert audit["approver"] == "verified-owner"
    assert audit["channel"] == "leader-chat"
    assert audit["owner_time"]
    recap = (root / "Metadata/recap/acme/2026-12.md").read_text(encoding="utf-8")
    assert "    Approve this exact revision.\n    Ship it." in recap
    for value in ("verified-owner", "leader-chat", audit["owner_time"]):
        assert value in recap
        assert value in messages[0]
    assert quote in messages[0]


@pytest.mark.parametrize("mismatch", ["item_id", "action", "quote"])
def test_attested_approve_rejects_wrong_binding(
    open_vault: Vault, tmp_path: Path, monkeypatch, mismatch: str
):
    root = _submit_pair(open_vault)
    vault = Vault(root)
    sign = _attestation_signer(tmp_path, monkeypatch)
    quote = "I approve."
    signed_item = "op-other" if mismatch == "item_id" else "op-syn-s"
    signed_action = "reject" if mismatch == "action" else "approve"
    signed_quote = "Different words" if mismatch == "quote" else quote
    monkeypatch.setenv(
        attestation_mod.ATTESTATION_ENV,
        sign(vault, signed_item, signed_action, signed_quote, f"wrong-{mismatch}"),
    )
    assert main(["--root", str(root), *_attested_cli_args("approve", "op-syn-s", quote)]) == 2
    assert _record(root, "op-syn-s")["status"] == "pending"


def test_attested_approve_rejects_missing_blank_fabricated_and_replay(
    open_vault: Vault, tmp_path: Path, monkeypatch
):
    root = _submit_pair(open_vault)
    vault = Vault(root)
    sign = _attestation_signer(tmp_path, monkeypatch)
    assert main([
        "--root", str(root), "triage", "approve", "op-syn-s",
        "--owner-quote", " ", "--channel", "leader-chat",
    ]) == 2
    assert main(["--root", str(root), *_attested_cli_args("approve", "op-syn-s", "yes")]) == 2
    token = json.loads(sign(vault, "op-syn-s", "approve", "yes", "one-use"))
    token["payload"]["quote"] = "fabricated"
    monkeypatch.setenv(attestation_mod.ATTESTATION_ENV, json.dumps(token))
    assert main([
        "--root", str(root), *_attested_cli_args("approve", "op-syn-s", "fabricated")
    ]) == 2
    valid = sign(vault, "op-syn-s", "approve", "yes", "one-use-valid")
    monkeypatch.setenv(attestation_mod.ATTESTATION_ENV, valid)
    assert main(["--root", str(root), *_attested_cli_args("approve", "op-syn-s", "yes")]) == 0
    monkeypatch.setenv(attestation_mod.ATTESTATION_ENV, valid)
    assert main(["--root", str(root), *_attested_cli_args("approve", "op-syn-s", "yes")]) == 2


def test_attested_reject_requires_authentication_and_records_quote(
    open_vault: Vault, tmp_path: Path, monkeypatch
):
    root = _submit_pair(open_vault)
    vault = Vault(root)
    sign = _attestation_signer(tmp_path, monkeypatch)
    quote = "Reject this proposal."
    assert main(["--root", str(root), *_attested_cli_args("reject", "op-syn-s", quote)]) == 2
    monkeypatch.setenv(
        attestation_mod.ATTESTATION_ENV,
        sign(vault, "op-syn-s", "reject", quote, "chat-reject-1"),
    )
    assert main([
        "--root", str(root), *_harness_attested_cli_args("reject", "op-syn-s", quote)
    ]) == 0
    record = _record(root, "op-syn-s")
    assert record["status"] == "rejected"
    assert record["decision"]["attestation"]["owner_quote"] == quote


def test_attested_supersede_binds_replacement_id(
    open_vault: Vault, tmp_path: Path, monkeypatch
):
    # Both applied replacements are related to the pending duplicate (same
    # plan, kind, area, and source), so only the attestation binding can
    # tell evidence issued for A from a --by naming B.
    root = _submit_pair(open_vault)
    _craft_applied(root, "op-repl-a")
    _craft_applied(root, "op-repl-b")
    vault = Vault(root)
    sign = _attestation_signer(tmp_path, monkeypatch)
    quote = "Supersede it by A."
    snapshot = _snapshot(root)

    def run_supersede(by: str) -> int:
        return main([
            "--root", str(root), "triage", "supersede", "op-syn-s",
            "--by", by, "--owner-quote", quote, "--channel", "leader-chat",
        ])

    monkeypatch.setenv(
        attestation_mod.ATTESTATION_ENV,
        sign(vault, "op-syn-s", "supersede", quote, "supersede-for-a",
             replacement_id="op-repl-a"),
    )
    assert run_supersede("op-repl-b") == 2
    assert _record(root, "op-syn-s")["status"] == "pending"
    assert _snapshot(root) == snapshot

    # A legacy envelope with no replacement binding cannot supersede at all.
    monkeypatch.setenv(
        attestation_mod.ATTESTATION_ENV,
        sign(vault, "op-syn-s", "supersede", quote, "supersede-unbound"),
    )
    assert run_supersede("op-repl-a") == 2
    assert _record(root, "op-syn-s")["status"] == "pending"
    assert _snapshot(root) == snapshot

    monkeypatch.setenv(
        attestation_mod.ATTESTATION_ENV,
        sign(vault, "op-syn-s", "supersede", quote, "supersede-for-a-ok",
             replacement_id="op-repl-a"),
    )
    assert run_supersede("op-repl-a") == 0
    record = _record(root, "op-syn-s")
    assert record["status"] == "superseded"
    assert record["superseded_by"] == "op-repl-a"
    assert record["decision"]["attestation"]["replacement_id"] == "op-repl-a"


def test_supersede_confirmation_shows_replacement(open_vault: Vault, monkeypatch):
    root = _submit_pair(open_vault)
    _craft_applied(root, "op-repl-a")
    fake_out = _TtyIO()
    monkeypatch.setattr(sys, "stdin", _TtyIO("no\n"))
    monkeypatch.setattr(sys, "stdout", fake_out)
    snapshot = _snapshot(root)
    assert main([
        "--root", str(root), "triage", "supersede", "op-syn-s",
        "--by", "op-repl-a",
    ]) == 1
    out = fake_out.getvalue()
    assert "op-repl-a" in out
    assert DIRECTION_PATH in out
    assert _snapshot(root) == snapshot
    assert _record(root, "op-syn-s")["status"] == "pending"


def test_installed_denials_keep_plain_calls_out_and_route_attested_calls_in():
    plain = "lexicon triage approve op-syn-s"
    attested = (
        'lexicon triage --owner-quote "yes" --channel leader-chat '
        "approve op-syn-s"
    )
    claude_patterns = [
        rule.removeprefix("Bash(").removesuffix(")")
        for rule in deny_rules.CLAUDE_DENY_RULES
    ]
    assert any(fnmatch.fnmatchcase(plain, pattern) for pattern in claude_patterns)
    assert not any(fnmatch.fnmatchcase(attested, pattern) for pattern in claude_patterns)

    plain_tokens = plain.split()
    attested_tokens = [
        "lexicon", "triage", "--owner-quote", "yes", "--channel",
        "leader-chat", "approve", "op-syn-s",
    ]
    codex_patterns = deny_rules.desired_codex_patterns()
    assert any(plain_tokens[:len(pattern)] == pattern for pattern in codex_patterns)
    assert not any(attested_tokens[:len(pattern)] == pattern for pattern in codex_patterns)

    sourced = (
        'lexicon triage --owner-quote "yes" --source '
        'claude-transcript:project/session.jsonl#message-1 approve op-syn-s'
    )
    assert not any(fnmatch.fnmatchcase(sourced, pattern) for pattern in claude_patterns)
    sourced_tokens = [
        "lexicon", "triage", "--owner-quote", "yes", "--source",
        "claude-transcript:project/session.jsonl#message-1", "approve", "op-syn-s",
    ]
    assert not any(sourced_tokens[:len(pattern)] == pattern for pattern in codex_patterns)

    # Supersede is owner-only too: plain calls stay denied by both
    # harnesses, while the attested form (evidence flags before the verb)
    # routes through to Lexicon's verification.
    plain_supersede = "lexicon triage supersede op-syn-s --by op-syn-applied"
    attested_supersede = (
        'lexicon triage --owner-quote "yes" --channel leader-chat '
        "supersede op-syn-s --by op-syn-applied"
    )
    assert any(
        fnmatch.fnmatchcase(plain_supersede, pattern)
        for pattern in claude_patterns
    )
    assert not any(
        fnmatch.fnmatchcase(attested_supersede, pattern)
        for pattern in claude_patterns
    )
    plain_supersede_tokens = plain_supersede.split()
    attested_supersede_tokens = [
        "lexicon", "triage", "--owner-quote", "yes", "--channel",
        "leader-chat", "supersede", "op-syn-s", "--by", "op-syn-applied",
    ]
    assert any(
        plain_supersede_tokens[:len(pattern)] == pattern
        for pattern in codex_patterns
    )
    assert not any(
        attested_supersede_tokens[:len(pattern)] == pattern
        for pattern in codex_patterns
    )


# -------------------------------------------- verified owner source path ---


def _write_claude_approval_transcript(root: Path) -> Path:
    transcript = root / "project" / "session.jsonl"
    transcript.parent.mkdir(parents=True)
    entries = [
        {
            "uuid": "11111111-1111-4111-8111-111111111111",
            "type": "user",
            "isMeta": False,
            "timestamp": "2026-12-16T11:00:00Z",
            "message": {"role": "user", "content": "Approve this exact revision.\nShip it."},
        },
        {
            "uuid": "22222222-2222-4222-8222-222222222222",
            "type": "assistant",
            "message": {"role": "assistant", "content": "ASSISTANT ONLY APPROVAL"},
        },
        {
            "uuid": "33333333-3333-4333-8333-333333333333",
            "type": "user",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "content": "TOOL ONLY APPROVAL"}],
            },
        },
    ]
    transcript.write_text(
        "".join(json.dumps(entry) + "\n" for entry in entries), encoding="utf-8"
    )
    return transcript


def _trust_source_config(
    monkeypatch,
    *,
    transcript_root: Path | None = None,
    huddo_api_url: str | None = None,
    huddo_api_token: str | None = None,
) -> None:
    config = source_evidence_mod.SourceTrustConfig(
        claude_transcript_root=transcript_root,
        huddo_api_url=huddo_api_url,
        huddo_api_token=huddo_api_token,
    )
    monkeypatch.setattr(source_evidence_mod, "_trusted_source_config", lambda: config)


def _set_owner_id(root: Path, owner_id: str) -> Vault:
    marker = root / ".lexicon.toml"
    marker.write_text(
        marker.read_text(encoding="utf-8")
        + f'\n[triage]\nowner_id = "{owner_id}"\n',
        encoding="utf-8",
    )
    return Vault(root)


@pytest.mark.parametrize(
    ("message_uuid", "quote"),
    [
        ("11111111-1111-4111-8111-111111111111", "words that are absent"),
        ("22222222-2222-4222-8222-222222222222", "ASSISTANT ONLY APPROVAL"),
        ("33333333-3333-4333-8333-333333333333", "TOOL ONLY APPROVAL"),
    ],
)
def test_claude_source_rejects_missing_assistant_and_tool_quotes(
    open_vault: Vault, tmp_path: Path, monkeypatch, message_uuid: str, quote: str
):
    root = _submit_pair(open_vault)
    transcripts = tmp_path / "claude-projects"
    transcript = _write_claude_approval_transcript(transcripts)
    _trust_source_config(monkeypatch, transcript_root=transcripts)
    source = f"claude-transcript:{transcript.relative_to(transcripts)}#{message_uuid}"

    assert main([
        "--root", str(root), "triage", "approve", "op-syn-s",
        "--owner-quote", quote, "--source", source,
    ]) == 2
    assert _record(root, "op-syn-s")["status"] == "pending"


def _ask_source(vault: Vault, op_id: str) -> None:
    _result, code = record_ask(
        vault,
        [op_id],
        "approve",
        actor="leader-1",
        now=datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc),
    )
    assert code == 0


def test_claude_source_approve_records_exact_quote_source_and_commit(
    open_vault: Vault, tmp_path: Path, monkeypatch
):
    from lexicon import sync as sync_hooks

    root = _submit_pair(open_vault)
    transcripts = tmp_path / "claude-projects"
    transcript = _write_claude_approval_transcript(transcripts)
    _trust_source_config(monkeypatch, transcript_root=transcripts)
    source = (
        f"claude-transcript:{transcript.relative_to(transcripts)}"
        "#11111111-1111-4111-8111-111111111111"
    )
    quote = "Approve this exact revision.\nShip it."
    messages = []
    _ask_source(Vault(root), "op-syn-s")
    monkeypatch.setattr(
        sync_hooks, "post_write",
        lambda vault, changed, message: messages.append(message) or {"status": "test"},
    )

    assert main([
        "--root", str(root), "triage", "approve", "op-syn-s",
        "--owner-quote", quote, "--source", source,
    ]) == 0
    evidence = _record(root, "op-syn-s")["decision"]["attestation"]
    assert evidence["source_ref"] == source
    assert evidence["owner_quote"] == quote
    recap = (root / "Metadata/recap/acme/2026-12.md").read_text(encoding="utf-8")
    assert source in recap and quote.replace("\n", "\n    ") in recap
    assert source in messages[0] and quote in messages[0]


def test_claude_source_ignores_process_transcript_root_override(
    open_vault: Vault, tmp_path: Path, monkeypatch
):
    trusted = tmp_path / "trusted"
    attacker = tmp_path / "attacker"
    trusted_transcript = _write_claude_approval_transcript(trusted)
    attacker_transcript = attacker / trusted_transcript.relative_to(trusted)
    attacker_transcript.parent.mkdir(parents=True)
    attacker_transcript.write_text(
        json.dumps({
            "uuid": "11111111-1111-4111-8111-111111111111",
            "type": "user",
            "message": {"role": "user", "content": "FABRICATED APPROVAL"},
        }) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LEXICON_CLAUDE_TRANSCRIPT_ROOT", str(attacker))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(attacker))
    monkeypatch.setenv("HOME", str(attacker))
    _trust_source_config(monkeypatch, transcript_root=trusted)
    source = (
        "claude-transcript:project/session.jsonl"
        "#11111111-1111-4111-8111-111111111111"
    )

    with pytest.raises(LexiconError, match="not present"):
        source_evidence_mod.verify_source(
            open_vault, owner_quote="FABRICATED APPROVAL", source_ref=source
        )


def test_huddo_source_rejects_non_owner_sender(
    open_vault: Vault, monkeypatch
):
    root = _submit_pair(open_vault)
    vault = _set_owner_id(root, "owner-42")
    monkeypatch.setattr(
        source_evidence_mod,
        "_fetch_huddo_message",
        lambda room, message_id: {
            "id": message_id,
            "room": room,
            "sender_id": "someone-else",
            "text": "I approve.",
        },
    )

    with pytest.raises(LexiconError) as excinfo:
        source_evidence_mod.verify_source(
            vault, owner_quote="I approve.", source_ref="huddo:personal/message-7"
        )
    assert excinfo.value.code == "invalid_owner_source"
    assert _record(root, "op-syn-s")["status"] == "pending"


def test_huddo_fetch_ignores_process_origin_and_uses_trusted_service(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"id":"message-7","room":"Personal/G2","sender_id":"owner-42","text":"yes"}'

    def fake_urlopen(message_request, timeout):
        captured["url"] = message_request.full_url
        captured["authorization"] = message_request.get_header("Authorization")
        captured["timeout"] = timeout
        return Response()

    _trust_source_config(
        monkeypatch,
        huddo_api_url="https://huddo.example/api",
        huddo_api_token="secret-token",
    )
    monkeypatch.setenv("LEXICON_HUDDO_API_URL", "http://attacker.invalid/api")
    monkeypatch.setenv("LEXICON_HUDDO_API_TOKEN", "attacker-token")

    class Opener:
        def open(self, message_request, timeout):
            return fake_urlopen(message_request, timeout)

    monkeypatch.setattr(source_evidence_mod, "_huddo_ssl_context", object)
    monkeypatch.setattr(
        source_evidence_mod.request, "build_opener", lambda *handlers: Opener()
    )

    message = source_evidence_mod._fetch_huddo_message("Personal/G2", "message-7")
    assert message["sender_id"] == "owner-42"
    assert captured == {
        "url": "https://huddo.example/api/rooms/Personal%2FG2/messages/message-7",
        "authorization": "Bearer secret-token",
        "timeout": 15,
    }


def test_huddo_fetch_ignores_proxy_and_ca_environment(monkeypatch):
    captured = {}

    class ProtectedContext:
        def load_verify_locations(self, *, cafile):
            captured["cafile"] = cafile

    protected_context = ProtectedContext()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"id":"7","room":"personal","sender_id":"owner","text":"yes"}'

    class Opener:
        def open(self, message_request, timeout):
            return Response()

    def fake_ssl_context(protocol):
        captured["protocol"] = protocol
        return protected_context

    def fake_build_opener(*handlers):
        captured["handlers"] = handlers
        return Opener()

    _trust_source_config(
        monkeypatch,
        huddo_api_url="https://huddo.example/api",
        huddo_api_token="secret-token",
    )
    monkeypatch.setenv("HTTPS_PROXY", "https://attacker.invalid:8443")
    monkeypatch.setenv("ALL_PROXY", "https://attacker.invalid:8443")
    monkeypatch.setenv("SSL_CERT_FILE", "/attacker/ca.pem")
    monkeypatch.setenv("SSL_CERT_DIR", "/attacker/certs")
    monkeypatch.setenv("SSLKEYLOGFILE", "/attacker/tls.keys")
    monkeypatch.setattr(
        source_evidence_mod,
        "_trusted_ca_bundle_path",
        lambda: Path("/protected/system-ca.pem"),
    )
    monkeypatch.setattr(
        source_evidence_mod.ssl,
        "SSLContext",
        fake_ssl_context,
    )
    monkeypatch.setattr(
        source_evidence_mod.request, "build_opener", fake_build_opener
    )

    source_evidence_mod._fetch_huddo_message("personal", "7")

    proxy_handler, https_handler, redirect_handler = captured["handlers"]
    assert isinstance(proxy_handler, source_evidence_mod.request.ProxyHandler)
    assert proxy_handler.proxies == {}
    assert isinstance(https_handler, source_evidence_mod.request.HTTPSHandler)
    assert https_handler._context is protected_context
    assert isinstance(redirect_handler, source_evidence_mod._SameOriginRedirectHandler)
    assert captured["protocol"] == source_evidence_mod.ssl.PROTOCOL_TLS_CLIENT
    assert captured["cafile"] == "/protected/system-ca.pem"


def test_huddo_ca_bundle_rejects_process_owned_file(tmp_path: Path, monkeypatch):
    ca_bundle = tmp_path / "attacker-ca.pem"
    ca_bundle.write_text("attacker CA", encoding="utf-8")
    monkeypatch.setattr(
        source_evidence_mod, "system_ca_bundle_path", lambda: ca_bundle
    )

    with pytest.raises(LexiconError, match="not root-owned"):
        source_evidence_mod._huddo_ssl_context()


def test_source_config_rejects_process_owned_file(tmp_path: Path, monkeypatch):
    config_path = tmp_path / "source-evidence.json"
    config_path.write_text(
        json.dumps({"version": 1, "claude_transcript_root": str(tmp_path)}),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        source_evidence_mod, "source_config_path", lambda: config_path
    )

    with pytest.raises(LexiconError, match="not root-owned"):
        source_evidence_mod._trusted_source_config()


def test_source_config_requires_https_huddo_origin(tmp_path: Path, monkeypatch):
    config_path = tmp_path / "source-evidence.json"
    config_path.write_text(
        json.dumps({
            "version": 1,
            "huddo_api_url": "http://huddo.example/api",
            "huddo_api_token": "secret-token",
        }),
        encoding="utf-8",
    )
    real_lstat = Path.lstat

    def root_owned_lstat(path):
        metadata = real_lstat(path)
        if path == config_path:
            values = list(metadata)
            values[4] = 0
            return os.stat_result(values)
        return metadata

    monkeypatch.setattr(source_evidence_mod, "source_config_path", lambda: config_path)
    monkeypatch.setattr(Path, "lstat", root_owned_lstat)

    with pytest.raises(LexiconError, match="must be an HTTPS URL"):
        source_evidence_mod._trusted_source_config()


def test_huddo_redirect_handler_rejects_cross_origin():
    handler = source_evidence_mod._SameOriginRedirectHandler()
    original = source_evidence_mod.request.Request(
        "https://huddo.example/api/rooms/personal/messages/7",
        headers={"Authorization": "Bearer secret-token"},
    )

    with pytest.raises(source_evidence_mod.error.HTTPError, match="cross-origin"):
        handler.redirect_request(
            original,
            None,
            302,
            "Found",
            {},
            "https://attacker.invalid/messages/7",
        )


def test_huddo_source_approve_records_exact_quote_source_and_commit(
    open_vault: Vault, monkeypatch
):
    from lexicon import sync as sync_hooks

    root = _submit_pair(open_vault)
    _set_owner_id(root, "owner-42")
    source = "huddo:personal/message-8"
    quote = "Yes, approve the Lexicon triage."
    monkeypatch.setattr(
        source_evidence_mod,
        "_fetch_huddo_message",
        lambda room, message_id: {
            "id": message_id,
            "room": room,
            "sender_id": "owner-42",
            "text": quote,
            "created_at": "2026-12-16T11:00:00Z",
        },
    )
    _ask_source(Vault(root), "op-syn-s")
    messages = []
    monkeypatch.setattr(
        sync_hooks, "post_write",
        lambda vault, changed, message: messages.append(message) or {"status": "test"},
    )

    # Flags before the verb remain available to authenticated harness callers.
    assert main([
        "--root", str(root), "triage", "--owner-quote", quote, "--source", source,
        "approve", "op-syn-s",
    ]) == 0
    evidence = _record(root, "op-syn-s")["decision"]["attestation"]
    assert evidence["approver"] == "owner-42"
    assert evidence["source_ref"] == source
    assert evidence["owner_quote"] == quote
    recap = (root / "Metadata/recap/acme/2026-12.md").read_text(encoding="utf-8")
    assert source in recap and quote in recap
    assert source in messages[0] and quote in messages[0]
