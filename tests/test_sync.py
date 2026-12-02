"""Sync over a local bare remote: two clones, conflicts, ignore rules, hooks."""

from __future__ import annotations

import json
import multiprocessing
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from lexicon import index as index_hooks
from lexicon.cli import main
from lexicon.commands.init import GITIGNORE_ENTRIES
from lexicon.vault import Vault
from lexicon.writes import vault_lock, write_session

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def git_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Isolated HOME/XDG dirs plus a hermetic git identity (local remotes only)."""
    home = tmp_path / "home"
    home.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Lexicon Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "lexicon-test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Lexicon Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "lexicon-test@example.com")
    return {"home": home, "cache": cache, "tmp": tmp_path}


def git(*args: str, cwd: str | Path) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True
    )
    assert proc.returncode == 0, f"git {' '.join(args)} failed: {proc.stderr}"
    return proc.stdout.strip()


def git_bare(bare: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "--git-dir", str(bare), *args], capture_output=True, text=True
    )
    assert proc.returncode == 0, f"git {args} on bare failed: {proc.stderr}"
    return proc.stdout.strip()


def run_sync(root: str | Path, capsys) -> tuple[dict, int]:
    code = main(["--root", str(root), "--json", "sync"])
    out = capsys.readouterr().out
    return json.loads(out), code


@pytest.fixture
def pair(git_env: dict, capsys) -> SimpleNamespace:
    """Bare remote with clone A pushed (upstream set) and a fresh clone B."""
    tmp = git_env["tmp"]
    bare = tmp / "remote.git"
    git("init", "--bare", "-b", "main", str(bare), cwd=tmp)
    clone_a = tmp / "a"
    git("clone", str(bare), str(clone_a), cwd=tmp)
    assert main(["init", str(clone_a), "--vault-id", "test-vault"]) == 0
    capsys.readouterr()
    first, code = run_sync(clone_a, capsys)
    assert code == 0
    assert first["status"] == "no_upstream"
    assert first["committed"] is True
    git("push", "-u", "origin", "main", cwd=clone_a)
    clone_b = tmp / "b"
    git("clone", str(bare), str(clone_b), cwd=tmp)
    return SimpleNamespace(bare=bare, a=clone_a, b=clone_b)


def test_new_edited_and_deleted_files_reach_clone_b(pair, capsys):
    (pair.a / "Evidence" / "acme").mkdir(parents=True)
    (pair.a / "Evidence" / "acme" / "new.md").write_text("# new\n", encoding="utf-8")
    objectives = pair.a / "Synthesis" / "Objectives.md"
    objectives.write_text(
        objectives.read_text(encoding="utf-8") + "\n- edited in A\n", encoding="utf-8"
    )
    (pair.a / "Sources" / "README.md").unlink()

    synced_a, code_a = run_sync(pair.a, capsys)
    assert code_a == 0
    assert synced_a["status"] == "pushed"
    assert synced_a["committed"] is True

    synced_b, code_b = run_sync(pair.b, capsys)
    assert code_b == 0
    assert synced_b["pulled"] is True

    assert (pair.b / "Evidence" / "acme" / "new.md").read_text(encoding="utf-8") == "# new\n"
    assert "- edited in A\n" in (pair.b / "Synthesis" / "Objectives.md").read_text(
        encoding="utf-8"
    )
    assert not (pair.b / "Sources" / "README.md").exists()


def test_second_sync_with_no_changes_creates_no_commit(pair, capsys):
    first_b, code = run_sync(pair.b, capsys)
    assert code == 0
    head_before = git("rev-parse", "HEAD", cwd=pair.b)
    count_before = git("rev-list", "--count", "HEAD", cwd=pair.b)

    second_b, code = run_sync(pair.b, capsys)
    assert code == 0
    assert second_b["status"] == "up_to_date"
    assert second_b["committed"] is False
    assert second_b["commit"] is None
    assert second_b["pulled"] is False
    assert second_b["pushed"] is False
    assert git("rev-parse", "HEAD", cwd=pair.b) == head_before
    assert git("rev-list", "--count", "HEAD", cwd=pair.b) == count_before


def test_concurrent_same_line_edit_returns_conflict(pair, capsys):
    target = "Synthesis/Objectives.md"
    original = (pair.a / target).read_text(encoding="utf-8")
    anchor = "- _No objectives yet. Add one per line._"
    assert anchor in original
    (pair.a / target).write_text(
        original.replace(anchor, "- A choice"), encoding="utf-8"
    )
    (pair.b / target).write_text(
        original.replace(anchor, "- B choice"), encoding="utf-8"
    )

    synced_a, code_a = run_sync(pair.a, capsys)
    assert code_a == 0
    assert synced_a["status"] == "pushed"
    remote_before = git_bare(pair.bare, "rev-parse", "refs/heads/main")

    synced_b, code_b = run_sync(pair.b, capsys)
    assert code_b == 1
    assert synced_b["ok"] is False
    assert synced_b["status"] == "conflict"
    assert synced_b["committed"] is True
    assert synced_b["pushed"] is False
    assert target in synced_b["conflicts"]

    status = git("status", cwd=pair.b)
    assert "rebase in progress" not in status.lower()
    assert "merging" not in status.lower()
    dot_git = pair.b / ".git"
    assert not (dot_git / "rebase-merge").exists()
    assert not (dot_git / "rebase-apply").exists()
    assert not (dot_git / "MERGE_HEAD").exists()
    assert git("status", "--porcelain", cwd=pair.b) == ""

    local_subject = git("log", "-1", "--format=%s", cwd=pair.b)
    assert local_subject.startswith("lexicon sync: ")
    assert git("rev-parse", "HEAD", cwd=pair.b) != git_bare(
        pair.bare, "rev-parse", "refs/heads/main"
    )
    assert git_bare(pair.bare, "rev-parse", "refs/heads/main") == remote_before


def test_divergent_nonconflicting_rebase_reports_rewritten_commit(pair, capsys):
    (pair.a / "Evidence" / "acme").mkdir(parents=True, exist_ok=True)
    (pair.a / "Evidence" / "acme" / "a.md").write_text("# from A\n", encoding="utf-8")
    (pair.b / "Evidence" / "acme").mkdir(parents=True, exist_ok=True)
    (pair.b / "Evidence" / "acme" / "b.md").write_text("# from B\n", encoding="utf-8")

    synced_a, code_a = run_sync(pair.a, capsys)
    assert code_a == 0
    assert synced_a["status"] == "pushed"
    remote_before = git_bare(pair.bare, "rev-parse", "refs/heads/main")

    synced_b, code_b = run_sync(pair.b, capsys)
    assert code_b == 0
    assert synced_b["status"] == "pushed"
    assert synced_b["committed"] is True
    assert synced_b["pulled"] is True
    assert synced_b["pushed"] is True

    # The rebase rewrote B's just-created commit; the result must identify
    # the rewritten commit now on HEAD, not the abandoned pre-rebase object.
    head = git("rev-parse", "HEAD", cwd=pair.b)
    assert synced_b["commit"] == head
    assert head[:7] in synced_b["message"]
    assert git("rev-parse", "HEAD~1", cwd=pair.b) == remote_before
    assert git_bare(pair.bare, "rev-parse", "refs/heads/main") == head
    assert git("status", "--porcelain", cwd=pair.b) == ""
    assert (pair.b / "Evidence" / "acme" / "a.md").read_text(encoding="utf-8") == "# from A\n"

    synced_a2, code_a2 = run_sync(pair.a, capsys)
    assert code_a2 == 0
    assert (pair.a / "Evidence" / "acme" / "b.md").read_text(encoding="utf-8") == "# from B\n"


def test_obsidian_workspace_ignored_but_app_tracked(pair, capsys):
    obsidian = pair.a / ".obsidian"
    obsidian.mkdir()
    (obsidian / "workspace.json").write_text('{"layout": "a"}\n', encoding="utf-8")
    (obsidian / "app.json").write_text('{"theme": "dark"}\n', encoding="utf-8")

    synced_a, code_a = run_sync(pair.a, capsys)
    assert code_a == 0
    assert synced_a["status"] == "pushed"

    tracked = git("ls-files", cwd=pair.a).splitlines()
    assert ".obsidian/app.json" in tracked
    assert ".obsidian/workspace.json" not in tracked
    remote_tracked = git_bare(pair.bare, "ls-tree", "-r", "--name-only", "HEAD").splitlines()
    assert ".obsidian/app.json" in remote_tracked
    assert ".obsidian/workspace.json" not in remote_tracked

    _, code_b = run_sync(pair.b, capsys)
    assert code_b == 0
    assert (pair.b / ".obsidian" / "app.json").is_file()
    assert not (pair.b / ".obsidian" / "workspace.json").exists()


def test_not_a_repo_status(git_env, capsys):
    root = git_env["tmp"] / "plain"
    assert main(["init", str(root), "--vault-id", "plain-vault"]) == 0
    capsys.readouterr()
    result, code = run_sync(root, capsys)
    assert code == 0
    assert result["ok"] is True
    assert result["status"] == "not_a_repo"


def test_no_remote_status(git_env, capsys):
    root = git_env["tmp"] / "local-only"
    assert main(["init", str(root), "--vault-id", "local-vault"]) == 0
    capsys.readouterr()
    git("init", "-b", "main", cwd=root)
    result, code = run_sync(root, capsys)
    assert code == 0
    assert result["status"] == "no_remote"
    assert result["committed"] is True
    assert result["commit"] is not None


def test_no_upstream_status(git_env, capsys):
    tmp = git_env["tmp"]
    bare = tmp / "upstream.git"
    git("init", "--bare", "-b", "main", str(bare), cwd=tmp)
    root = tmp / "detached"
    assert main(["init", str(root), "--vault-id", "detached-vault"]) == 0
    capsys.readouterr()
    git("init", "-b", "main", cwd=root)
    git("remote", "add", "origin", str(bare), cwd=root)
    result, code = run_sync(root, capsys)
    assert code == 0
    assert result["status"] == "no_upstream"
    assert result["committed"] is True
    with pytest.raises(AssertionError):
        git_bare(bare, "rev-parse", "refs/heads/main")


def test_missing_git_identity_yields_error(git_env, capsys, monkeypatch):
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(var, raising=False)
    root = git_env["tmp"] / "noident"
    assert main(["init", str(root), "--vault-id", "noident-vault"]) == 0
    capsys.readouterr()
    git("init", "-b", "main", cwd=root)
    result, code = run_sync(root, capsys)
    assert code == 1
    assert result["ok"] is False
    assert result["status"] == "error"
    assert "git_identity_missing" in result["message"]


def test_refuses_while_rebase_in_progress(pair, capsys):
    target = "Synthesis/Objectives.md"
    original = (pair.a / target).read_text(encoding="utf-8")
    (pair.a / target).write_text(original + "\n- A line\n", encoding="utf-8")
    (pair.b / target).write_text(original + "\n- B line\n", encoding="utf-8")
    synced_a, _ = run_sync(pair.a, capsys)
    assert synced_a["status"] == "pushed"
    git("add", "-A", cwd=pair.b)
    git("commit", "-m", "local B edit", cwd=pair.b)
    rebase = subprocess.run(
        ["git", "pull", "--rebase"], cwd=pair.b, capture_output=True, text=True
    )
    assert rebase.returncode != 0
    assert (pair.b / ".git" / "rebase-merge").exists()

    result, code = run_sync(pair.b, capsys)
    assert code == 1
    assert result["status"] == "conflict"
    assert "rebase already in progress" in result["message"]
    assert (pair.b / ".git" / "rebase-merge").exists()
    git("rebase", "--abort", cwd=pair.b)


def test_pull_calls_index_post_write_with_changed_paths(pair, capsys, monkeypatch):
    seen: dict = {}

    def fake_index(vault, changed):
        seen["vault_root"] = str(vault.root)
        seen["changed"] = changed
        return {"status": "ok"}

    monkeypatch.setattr(index_hooks, "post_write", fake_index)
    rel = "Evidence/acme/pulled.md"
    (pair.a / "Evidence" / "acme").mkdir(parents=True)
    (pair.a / rel).write_text("# pulled\n", encoding="utf-8")
    synced_a, _ = run_sync(pair.a, capsys)
    assert synced_a["status"] == "pushed"

    synced_b, code = run_sync(pair.b, capsys)
    assert code == 0
    assert synced_b["pulled"] is True
    assert seen["vault_root"] == str(pair.b)
    assert seen["changed"] == [rel]


def test_write_session_commits_and_pushes_immediately(pair):
    remote_count_before = int(git_bare(pair.bare, "rev-list", "--count", "HEAD"))
    vault = Vault(pair.b)
    with write_session(vault, "capture note") as session:
        session.write_text("Sources/Clippings/x.md", "# clip\n")

    assert session.result is not None
    assert session.result["changed"] == ["Sources/Clippings/x.md"]
    assert session.result["sync"]["status"] == "pushed"
    assert session.result["sync"]["ok"] is True
    assert git("log", "-1", "--format=%s", cwd=pair.b) == "lexicon: capture note"
    assert int(git_bare(pair.bare, "rev-list", "--count", "HEAD")) == remote_count_before + 1
    assert "lexicon: capture note" in git_bare(pair.bare, "log", "--format=%s", "-1")


def _hold_lock(root: str, ready, release):
    vault = Vault(root)
    with vault_lock(vault, timeout=30):
        ready.set()
        assert release.wait(timeout=30)


def test_sync_waits_for_vault_lock(git_env, capsys):
    root = git_env["tmp"] / "locked"
    assert main(["init", str(root), "--vault-id", "locked-vault"]) == 0
    capsys.readouterr()

    ctx = multiprocessing.get_context("fork")
    ready = ctx.Event()
    release = ctx.Event()
    child = ctx.Process(target=_hold_lock, args=(str(root), ready, release))
    child.start()
    try:
        assert ready.wait(timeout=30)
        env = dict(
            os.environ,
            PYTHONPATH=str(REPO_ROOT / "src"),
            HOME=str(git_env["home"]),
            XDG_CACHE_HOME=str(git_env["cache"]),
        )
        env.pop("LEXICON_ROOT", None)
        proc = subprocess.Popen(
            [sys.executable, "-m", "lexicon", "--root", str(root), "--json", "sync"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        try:
            time.sleep(0.7)
            assert proc.poll() is None, "sync exited while the vault lock was held"
        finally:
            release.set()
        out, err = proc.communicate(timeout=60)
        assert proc.returncode == 0, err
        assert json.loads(out)["status"] == "not_a_repo"
    finally:
        release.set()
        child.join(timeout=30)
        assert child.exitcode == 0


def test_fresh_init_writes_all_gitignore_entries(git_env):
    root = git_env["tmp"] / "fresh"
    assert main(["init", str(root), "--vault-id", "fresh-vault"]) == 0
    lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    stripped = [line.strip() for line in lines]
    for entry in GITIGNORE_ENTRIES:
        assert entry in stripped


def _last_json(git_env: dict, vault_id: str) -> Path:
    return git_env["cache"] / "lexicon" / vault_id / "sync" / "last.json"


def _read_last_json(git_env: dict, vault_id: str) -> dict:
    from datetime import datetime

    path = _last_json(git_env, vault_id)
    assert path.is_file(), f"missing {path}"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert set(data) == {"status", "at", "message", "commit", "conflicts"}
    parsed = datetime.fromisoformat(data["at"])
    assert parsed.tzinfo is not None
    return data


def test_sync_records_last_json_after_pushed_run(pair, git_env, capsys):
    (pair.a / "Evidence" / "acme").mkdir(parents=True)
    (pair.a / "Evidence" / "acme" / "new.md").write_text("# new\n", encoding="utf-8")
    result, code = run_sync(pair.a, capsys)
    assert code == 0
    assert result["status"] == "pushed"

    record = _read_last_json(git_env, "test-vault")
    assert record["status"] == "pushed"
    assert record["message"] == result["message"]
    assert record["commit"] == result["commit"]
    assert record["conflicts"] == []
    assert list(pair.a.rglob("last.json")) == []
    assert list(pair.b.rglob("last.json")) == []


def test_sync_records_last_json_after_no_upstream_run(git_env, capsys):
    tmp = git_env["tmp"]
    bare = tmp / "record-upstream.git"
    git("init", "--bare", "-b", "main", str(bare), cwd=tmp)
    root = tmp / "record-detached"
    assert main(["init", str(root), "--vault-id", "record-vault"]) == 0
    capsys.readouterr()
    git("init", "-b", "main", cwd=root)
    git("remote", "add", "origin", str(bare), cwd=root)
    result, code = run_sync(root, capsys)
    assert code == 0
    assert result["status"] == "no_upstream"

    record = _read_last_json(git_env, "record-vault")
    assert record["status"] == "no_upstream"
    assert record["message"] == result["message"]
    assert record["commit"] == result["commit"]
    assert record["conflicts"] == []
    assert list(root.rglob("last.json")) == []


def test_sync_records_last_json_after_conflict_run(pair, git_env, capsys):
    target = "Synthesis/Objectives.md"
    original = (pair.a / target).read_text(encoding="utf-8")
    anchor = "- _No objectives yet. Add one per line._"
    assert anchor in original
    (pair.a / target).write_text(
        original.replace(anchor, "- A choice"), encoding="utf-8"
    )
    (pair.b / target).write_text(
        original.replace(anchor, "- B choice"), encoding="utf-8"
    )
    synced_a, _ = run_sync(pair.a, capsys)
    assert synced_a["status"] == "pushed"

    result, code = run_sync(pair.b, capsys)
    assert code == 1
    assert result["status"] == "conflict"

    record = _read_last_json(git_env, "test-vault")
    assert record["status"] == "conflict"
    assert record["message"] == result["message"]
    assert record["commit"] == result["commit"]
    assert record["conflicts"] == [target]
    assert list(pair.b.rglob("last.json")) == []


def test_sync_record_write_failure_does_not_fail_sync(pair, git_env, capsys):
    import shutil

    blocked = git_env["cache"] / "lexicon" / "test-vault" / "sync"
    shutil.rmtree(blocked, ignore_errors=True)
    blocked.parent.mkdir(parents=True, exist_ok=True)
    blocked.write_text("not a directory\n", encoding="utf-8")

    result, code = run_sync(pair.b, capsys)
    assert code == 0
    assert result["status"] in ("up_to_date", "pushed")
    assert blocked.is_file()


def test_init_appends_missing_gitignore_entries_without_duplicates(git_env, capsys):
    root = git_env["tmp"] / "existing"
    root.mkdir()
    (root / ".gitignore").write_text(".DS_Store\ncustom.log", encoding="utf-8")
    assert main(["--json", "init", str(root), "--vault-id", "existing-vault"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert ".gitignore" in payload["created"]

    lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    stripped = [line.strip() for line in lines]
    assert "custom.log" in stripped
    for entry in GITIGNORE_ENTRIES:
        assert stripped.count(entry) == 1, entry

    assert main(["--json", "init", str(root)]) == 0
    again = json.loads(capsys.readouterr().out)
    assert again["created"] == []
