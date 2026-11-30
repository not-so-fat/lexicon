"""Serialized writes: lock, session recording, and post-write stubs."""

from __future__ import annotations

import multiprocessing
import time

import pytest

from lexicon import index as index_hooks
from lexicon import sync as sync_hooks
from lexicon.errors import LexiconError
from lexicon.vault import Vault
from lexicon.writes import vault_lock, write_session


def _hold_lock(root: str, ready, release):
    vault = Vault(root)
    with vault_lock(vault, timeout=10):
        ready.set()
        assert release.wait(timeout=30)


def test_write_session_records_changed_and_sync_skipped_without_repo(open_vault: Vault):
    with write_session(open_vault, "test write") as session:
        session.write_text("Evidence/acme/a.md", "# A\n")
        session.append_text("Evidence/acme/a.md", "- item\n")
        session.write_text("Sources/Ideas/acme/b.md", "# B\n")

    assert session.result is not None
    assert session.result["changed"] == [
        "Evidence/acme/a.md",
        "Sources/Ideas/acme/b.md",
    ]
    assert session.result["sync"]["status"] == "not_a_repo"
    assert session.result["sync"]["ok"] is True
    assert session.result["index"] == {"status": "skipped", "reason": "not_implemented"}
    assert (open_vault.root / "Evidence/acme/a.md").read_text(encoding="utf-8") == (
        "# A\n- item\n"
    )


def test_index_stub_exposes_only_post_write():
    assert index_hooks.post_write(object(), []) == {
        "status": "skipped",
        "reason": "not_implemented",
    }


def test_sync_post_write_never_raises(open_vault: Vault):
    result = sync_hooks.post_write(open_vault, [], "m")
    assert result["status"] == "not_a_repo"
    assert result["ok"] is True
    # Even a broken vault object yields an error dict, never an exception.
    broken = sync_hooks.post_write(object(), [], "m")
    assert broken["status"] == "error"
    assert broken["ok"] is False


def test_second_process_lock_attempt_times_out(open_vault: Vault):
    ctx = multiprocessing.get_context("fork")
    ready = ctx.Event()
    release = ctx.Event()
    child = ctx.Process(target=_hold_lock, args=(str(open_vault.root), ready, release))
    child.start()
    try:
        assert ready.wait(timeout=30)
        started = time.monotonic()
        with pytest.raises(LexiconError) as excinfo:
            with vault_lock(open_vault, timeout=0.2):
                pass
        assert excinfo.value.code == "lock_timeout"
        assert time.monotonic() - started < 10
    finally:
        release.set()
        child.join(timeout=30)
        assert child.exitcode == 0


def test_exception_inside_session_skips_post_write(open_vault: Vault, monkeypatch):
    calls = []
    monkeypatch.setattr(sync_hooks, "post_write", lambda *a: calls.append("sync"))
    monkeypatch.setattr(index_hooks, "post_write", lambda *a: calls.append("index"))

    with pytest.raises(RuntimeError, match="boom"):
        with write_session(open_vault, "doomed") as session:
            session.write_text("Evidence/acme/x.md", "# X\n")
            raise RuntimeError("boom")

    assert calls == []
    assert session.result is None


def test_post_write_hooks_called_with_changed_and_message(open_vault: Vault, monkeypatch):
    seen = {}

    def fake_sync(vault, changed, message):
        seen["sync"] = (vault, changed, message)
        return {"s": 1}

    def fake_index(vault, changed):
        seen["index"] = (vault, changed)
        return {"i": 1}

    monkeypatch.setattr(sync_hooks, "post_write", fake_sync)
    monkeypatch.setattr(index_hooks, "post_write", fake_index)

    with write_session(open_vault, "hello") as session:
        session.write_text("Evidence/acme/a.md", "# A\n")

    assert seen["sync"][1:] == (["Evidence/acme/a.md"], "hello")
    assert seen["sync"][0] is open_vault
    assert seen["index"] == (open_vault, ["Evidence/acme/a.md"])
    assert session.result == {
        "changed": ["Evidence/acme/a.md"],
        "sync": {"s": 1},
        "index": {"i": 1},
    }


def test_delete_removes_file_and_records_change(open_vault: Vault):
    (open_vault.root / "Evidence" / "acme").mkdir(parents=True)
    (open_vault.root / "Evidence" / "acme" / "gone.md").write_text("x", encoding="utf-8")

    with write_session(open_vault, "delete") as session:
        session.delete("Evidence/acme/gone.md")

    assert not (open_vault.root / "Evidence" / "acme" / "gone.md").exists()
    assert session.result["changed"] == ["Evidence/acme/gone.md"]


def test_delete_missing_file_raises_not_found(open_vault: Vault):
    with write_session(open_vault, "delete") as session:
        with pytest.raises(LexiconError) as excinfo:
            session.delete("Evidence/acme/missing.md")
    assert excinfo.value.code == "not_found"


def test_session_paths_reject_escapes(open_vault: Vault):
    with write_session(open_vault, "escape") as session:
        with pytest.raises(LexiconError) as excinfo:
            session.write_text("../evil.md", "x")
    assert excinfo.value.code == "path_outside_vault"
