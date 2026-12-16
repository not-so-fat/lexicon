"""``lexicon doctor``: every check's ok/warn/fail path, exit code, JSON, read-only."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lexicon import __version__
from lexicon import doctor as doctor_mod
from lexicon.cli import main
from lexicon.qmd_pin import QMD_VERSION

VAULT_ID = "doctor-vault"


@pytest.fixture
def doctor_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Isolated HOME/XDG dirs, fake bin first on PATH, temp vault, hermetic git."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".local" / "bin").mkdir(parents=True)
    config = tmp_path / "config"
    config.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    monkeypatch.delenv("LEXICON_QMD_BIN", raising=False)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Doctor Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "doctor@test.invalid")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Doctor Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "doctor@test.invalid")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    orig_path = os.environ.get("PATH", "")
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{orig_path}")
    monkeypatch.chdir(work)
    _write_exe(fake_bin / "node", _fake_node(f"v22.14.0"))
    _write_exe(fake_bin / "qmd", _fake_qmd(f"qmd {QMD_VERSION} (fake)"))
    _write_exe(fake_bin / "systemctl", "#!/bin/sh\necho active\nexit 0\n")
    _write_exe(fake_bin / "launchctl", "#!/bin/sh\nexit 0\n")
    vault = tmp_path / "vault"
    assert main(["init", str(vault), "--vault-id", VAULT_ID]) == 0
    return {
        "home": home, "config": config, "cache": cache, "work": work,
        "bin": fake_bin, "tmp": tmp_path, "vault": vault,
    }


def _write_exe(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _fake_node(version: str) -> str:
    return f"#!/usr/bin/env python3\nprint({version!r})\n"


def _fake_qmd(version_output: str) -> str:
    return f"#!/usr/bin/env python3\nprint({version_output!r})\n"


def _hide_on_which(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    hidden = set(names)
    real_which = shutil.which

    def fake_which(name: str, *args, **kwargs):
        if name in hidden:
            return None
        return real_which(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", fake_which)


def _run_doctor(doctor_env: dict, *extra: str, capsys) -> tuple[dict, int]:
    code = main(["--root", str(doctor_env["vault"]), "--json", "doctor", *extra])
    return json.loads(capsys.readouterr().out), code


def _check(result: dict, check_id: str) -> dict:
    for check in result["checks"]:
        if check["id"] == check_id:
            return check
    raise AssertionError(f"missing check {check_id}")


def _cache_dir(env: dict) -> Path:
    return env["cache"] / "lexicon" / VAULT_ID


def _write_fresh_index(env: dict, vault: Path) -> None:
    qmd_dir = _cache_dir(env) / "qmd"
    qmd_dir.mkdir(parents=True, exist_ok=True)
    (qmd_dir / "index.sqlite").write_bytes(b"fake-index")
    (qmd_dir / "index.yml").write_text("collections: {}\n", encoding="utf-8")
    future = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    state = {"indexed_at": future, "qmd_version": f"qmd {QMD_VERSION} (fake)",
             "root": str(vault)}
    (qmd_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")


def _install_timer(env: dict, capsys, platform: str = "systemd") -> None:
    code = main(["--root", str(env["vault"]), "sync", "install-timer",
                 "--platform", platform, "--no-enable"])
    assert code == 0
    capsys.readouterr()


def _tree(root: Path) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    if not root.exists():
        return found
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            try:
                found[path.relative_to(root).as_posix()] = path.read_bytes()
            except OSError:
                pass
    return found


# lexicon_version / python / node / git


def test_lexicon_version_always_ok(doctor_env, capsys):
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "lexicon_version")
    assert check["status"] == "ok"
    assert f"lexicon {__version__}" in check["detail"]
    assert "fix" not in check


def test_python_ok_and_old_fails_with_fix(doctor_env, capsys):
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "python")
    assert check["status"] == "ok"
    assert "python 3." in check["detail"]

    failed = doctor_mod.run_doctor(
        explicit_root=str(doctor_env["vault"]), python_version=(3, 10, 4)
    )
    check = _check(failed, "python")
    assert check["status"] == "fail"
    assert "python 3.10.4" in check["detail"]
    assert "python3.11" in check["fix"]

    macos = doctor_mod.run_doctor(
        explicit_root=str(doctor_env["vault"]),
        python_version=(3, 10, 4), platform="darwin",
    )
    assert "brew install python@3.11" in _check(macos, "python")["fix"]


def test_node_ok_old_and_missing(doctor_env, capsys, monkeypatch):
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "node")
    assert check["status"] == "ok"
    assert "node v22" in check["detail"]

    _write_exe(doctor_env["bin"] / "node", _fake_node("v20.11.0"))
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "node")
    assert check["status"] == "fail"
    assert "node v20.11.0" in check["detail"]
    assert "setup_22.x" in check["fix"]

    _hide_on_which(monkeypatch, "node")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "node")
    assert check["status"] == "fail"
    assert "node not found" in check["detail"]
    assert "setup_22.x" in check["fix"]


def test_node_unparseable_version_fails(doctor_env, capsys):
    _write_exe(doctor_env["bin"] / "node", _fake_node("not-a-version"))
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "node")
    assert check["status"] == "fail"
    assert "need >=22" in check["detail"]


def test_git_ok_and_missing(doctor_env, capsys, monkeypatch):
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "git")
    assert check["status"] == "ok"

    _hide_on_which(monkeypatch, "git")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "git")
    assert check["status"] == "fail"
    assert "git not found" in check["detail"]
    assert "git" in check["fix"]
    assert _check(result, "conflicts")["status"] == "skip"


# qmd


def test_qmd_ok_warn_and_missing(doctor_env, capsys, monkeypatch):
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "qmd")
    assert check["status"] == "ok"
    assert QMD_VERSION in check["detail"]

    _write_exe(doctor_env["bin"] / "qmd", _fake_qmd("qmd 2.8.0 (old)"))
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "qmd")
    assert check["status"] == "warn"
    assert "2.8.0" in check["detail"]
    assert QMD_VERSION in check["detail"]

    _hide_on_which(monkeypatch, "qmd")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "qmd")
    assert check["status"] == "fail"
    assert "qmd not found" in check["detail"]
    assert check["fix"] == "lexicon setup"


def test_qmd_falls_back_to_user_install(doctor_env, capsys, monkeypatch):
    _hide_on_which(monkeypatch, "qmd")
    local = doctor_env["home"] / ".local" / "bin" / "qmd"
    _write_exe(local, _fake_qmd(f"qmd {QMD_VERSION} (local)"))
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "qmd")
    assert check["status"] == "ok"
    assert str(local) in check["detail"]


def test_qmd_env_override_and_broken_binary(doctor_env, capsys, monkeypatch):
    other = doctor_env["tmp"] / "other-qmd"
    _write_exe(other, _fake_qmd(f"qmd {QMD_VERSION} (env)"))
    monkeypatch.setenv("LEXICON_QMD_BIN", str(other))
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    assert _check(result, "qmd")["status"] == "ok"

    monkeypatch.setenv("LEXICON_QMD_BIN", str(doctor_env["tmp"] / "nope"))
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "qmd")
    assert check["status"] == "fail"
    assert "LEXICON_QMD_BIN" in check["detail"]

    monkeypatch.delenv("LEXICON_QMD_BIN")
    _write_exe(doctor_env["bin"] / "qmd", "#!/bin/sh\nexit 1\n")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "qmd")
    assert check["status"] == "warn"
    assert "unknown" in check["detail"]


def _write_marker_qmd_bin(vault: Path, qmd_bin: str) -> None:
    marker = vault / ".lexicon.toml"
    with marker.open("a", encoding="utf-8") as fh:
        fh.write(f'\n[search]\nqmd_bin = "{qmd_bin}"\n')


def test_qmd_marker_override_valid_wins_over_path(doctor_env, capsys):
    pinned = doctor_env["tmp"] / "marker-qmd"
    _write_exe(pinned, _fake_qmd(f"qmd {QMD_VERSION} (marker)"))
    _write_marker_qmd_bin(doctor_env["vault"], str(pinned))
    # PATH binary is stale, but the configured marker binary is healthy.
    _write_exe(doctor_env["bin"] / "qmd", _fake_qmd("qmd 2.8.0 (old)"))
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "qmd")
    assert check["status"] == "ok"
    assert str(pinned) in check["detail"]
    assert QMD_VERSION in check["detail"]


def test_qmd_marker_override_missing_fails(doctor_env, capsys):
    missing = str(doctor_env["tmp"] / "marker-missing-qmd")
    _write_marker_qmd_bin(doctor_env["vault"], missing)
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "qmd")
    assert check["status"] == "fail"
    assert "qmd_bin" in check["detail"]
    assert missing in check["detail"]
    assert check["fix"] == "lexicon setup"


def test_qmd_marker_override_wrong_version_warns(doctor_env, capsys):
    old = doctor_env["tmp"] / "marker-old-qmd"
    _write_exe(old, _fake_qmd("qmd 2.8.0 (old)"))
    _write_marker_qmd_bin(doctor_env["vault"], str(old))
    # PATH binary is pinned, but the configured marker binary wins.
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "qmd")
    assert check["status"] == "warn"
    assert "2.8.0" in check["detail"]
    assert str(old) in check["detail"]
    assert QMD_VERSION in check["detail"]


def test_qmd_prefers_pinned_local_when_path_shadows(doctor_env, capsys):
    _write_exe(doctor_env["bin"] / "qmd", _fake_qmd("qmd 2.8.0 (old)"))
    local = doctor_env["home"] / ".local" / "bin" / "qmd"
    _write_exe(local, _fake_qmd(f"qmd {QMD_VERSION} (local)"))
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "qmd")
    assert check["status"] == "ok"
    assert str(local) in check["detail"]
    assert QMD_VERSION in check["detail"]


# vault


def test_vault_resolution_sources(doctor_env, capsys, monkeypatch):
    vault = doctor_env["vault"]
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "vault")
    assert check["status"] == "ok"
    assert str(vault) in check["detail"]
    assert VAULT_ID in check["detail"]
    assert "--root" in check["detail"]

    monkeypatch.setenv("LEXICON_ROOT", str(vault))
    code = main(["--json", "doctor"])
    env_result = json.loads(capsys.readouterr().out)
    assert code == 1  # index/timer fail, but vault resolves
    assert "LEXICON_ROOT" in _check(env_result, "vault")["detail"]
    monkeypatch.delenv("LEXICON_ROOT")

    monkeypatch.chdir(vault / "Synthesis")
    code = main(["--json", "doctor"])
    walk_result = json.loads(capsys.readouterr().out)
    assert _check(walk_result, "vault")["status"] == "ok"
    assert "walk-up" in _check(walk_result, "vault")["detail"]
    monkeypatch.chdir(doctor_env["work"])

    from lexicon.vault import write_default_root

    _, changed = write_default_root(vault)
    assert changed is True
    code = main(["--json", "doctor"])
    default_result = json.loads(capsys.readouterr().out)
    assert _check(default_result, "vault")["status"] == "ok"
    assert "default_root" in _check(default_result, "vault")["detail"]


def test_vault_unresolvable_fails_and_skips_vault_checks(doctor_env, capsys):
    code = main(["--json", "doctor"])
    result = json.loads(capsys.readouterr().out)
    assert code == 1
    assert result["ok"] is False
    check = _check(result, "vault")
    assert check["status"] == "fail"
    assert ".lexicon.toml" in check["detail"]
    for check_id in ("index", "timer", "last_sync", "conflicts", "obsidian_git"):
        skipped = _check(result, check_id)
        assert skipped["status"] == "skip", check_id
        assert "no vault" in skipped["detail"]
    # approval_deny is HOME-dependent, not vault-dependent: still runs.
    assert _check(result, "approval_deny")["status"] == "skip"
    assert "settings.json" in _check(result, "approval_deny")["detail"]


def test_vault_explicit_without_marker_fails(doctor_env, capsys):
    empty = doctor_env["tmp"] / "empty"
    empty.mkdir()
    code = main(["--root", str(empty), "--json", "doctor"])
    result = json.loads(capsys.readouterr().out)
    assert code == 1
    check = _check(result, "vault")
    assert check["status"] == "fail"
    assert check["fix"] == "lexicon setup --vault <git-url> --path <dir>"


# index


def test_index_missing_stale_and_fresh(doctor_env, capsys):
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "index")
    assert check["status"] == "fail"
    assert "missing" in check["detail"]
    assert check["fix"] == "lexicon index"

    _write_fresh_index(doctor_env, doctor_env["vault"])
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "index")
    assert check["status"] == "ok"
    assert "fresh" in check["detail"]

    (doctor_env["vault"] / "Synthesis" / "Objectives.md").write_text(
        "# objectives\n\n- new\n", encoding="utf-8"
    )
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    state_path = _cache_dir(doctor_env) / "qmd" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["indexed_at"] = old
    state_path.write_text(json.dumps(state), encoding="utf-8")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "index")
    assert check["status"] == "warn"
    assert "stale" in check["detail"]
    assert check["fix"] == "lexicon index"


def test_index_wrong_qmd_version_warns(doctor_env, capsys):
    _write_fresh_index(doctor_env, doctor_env["vault"])
    state_path = _cache_dir(doctor_env) / "qmd" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["qmd_version"] = "qmd 2.8.0 (old)"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "index")
    assert check["status"] == "warn"
    assert "2.8.0" in check["detail"]


def test_index_deleted_after_healthy_fails(doctor_env, capsys):
    _write_fresh_index(doctor_env, doctor_env["vault"])
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    assert _check(result, "index")["status"] == "ok"
    (_cache_dir(doctor_env) / "qmd" / "index.sqlite").unlink()
    result, code = _run_doctor(doctor_env, capsys=capsys)
    assert code == 1
    assert _check(result, "index")["status"] == "fail"


# timer


def test_timer_missing_installed_and_inactive(doctor_env, capsys):
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "timer")
    assert check["status"] == "fail"
    assert "not installed" in check["detail"]
    assert check["fix"] == "lexicon sync install-timer"

    _install_timer(doctor_env, capsys)
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "timer")
    assert check["status"] == "ok"
    assert "active" in check["detail"]

    _write_exe(doctor_env["bin"] / "systemctl", "#!/bin/sh\nexit 1\n")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "timer")
    assert check["status"] == "warn"
    assert "not active" in check["detail"]


def test_timer_active_state_unknown_when_helper_missing(
    doctor_env, capsys, monkeypatch
):
    _install_timer(doctor_env, capsys)
    real_run = subprocess.run

    def fake_run(argv, *args, **kwargs):
        if argv and argv[0] == "systemctl":
            raise FileNotFoundError(2, "No such file", "systemctl")
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "timer")
    assert check["status"] == "ok"
    assert "unknown" in check["detail"]


def test_timer_launchd_platform(doctor_env, capsys, monkeypatch):
    from lexicon.commands import sync as sync_cmd

    monkeypatch.setattr(
        sync_cmd, "resolve_platform", lambda platform: "launchd"
    )
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "timer")
    assert check["status"] == "fail"
    assert "launchd" in check["detail"]

    _install_timer(doctor_env, capsys, platform="launchd")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "timer")
    assert check["status"] == "ok"
    assert "launchd" in check["detail"]

    _write_exe(doctor_env["bin"] / "launchctl", "#!/bin/sh\nexit 1\n")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "timer")
    assert check["status"] == "warn"
    assert "not active" in check["detail"] or "not loaded" in check["detail"]


# last_sync


def _write_last_sync(env: dict, **fields) -> None:
    record = {
        "status": "up_to_date",
        "at": datetime.now(timezone.utc).isoformat(),
        "message": "already up to date",
        "commit": None,
        "conflicts": [],
    }
    record.update(fields)
    path = _cache_dir(env) / "sync" / "last.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


def test_last_sync_never_recorded_ok_and_failures(doctor_env, capsys):
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "last_sync")
    assert check["status"] == "warn"
    assert "never recorded" in check["detail"]

    code = main(["--root", str(doctor_env["vault"]), "--json", "sync"])
    assert code == 0
    capsys.readouterr()
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "last_sync")
    assert check["status"] == "ok"
    assert "not_a_repo" in check["detail"]
    assert "ago" in check["detail"]

    _write_last_sync(
        doctor_env, status="conflict", message="pull failed",
        conflicts=["Synthesis/Objectives.md"],
    )
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "last_sync")
    assert check["status"] == "fail"
    assert "conflict" in check["detail"]

    _write_last_sync(doctor_env, status="error", message="git push failed")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    assert _check(result, "last_sync")["status"] == "fail"


def test_last_sync_stale_warns(doctor_env, capsys):
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    _write_last_sync(doctor_env, status="pushed", at=old)
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "last_sync")
    assert check["status"] == "warn"
    assert "older than" in check["detail"]


def test_last_sync_invalid_timestamp_warns(doctor_env, capsys):
    _write_last_sync(doctor_env, at="not-a-timestamp")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "last_sync")
    assert check["status"] == "warn"
    assert "never recorded" in check["detail"]


# conflicts


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                   check=True)


def test_conflicts_not_a_repo_and_clean(doctor_env, capsys):
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "conflicts")
    assert check["status"] == "ok"
    assert "not a git repository" in check["detail"]

    _git(["init", "-b", "main"], cwd=doctor_env["vault"])
    _git(["add", "-A"], cwd=doctor_env["vault"])
    _git(["commit", "-m", "init"], cwd=doctor_env["vault"])
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "conflicts")
    assert check["status"] == "ok"
    assert "no conflicts" in check["detail"]


def test_conflicts_rebase_and_merge_in_progress(doctor_env, capsys):
    vault = doctor_env["vault"]
    _git(["init", "-b", "main"], cwd=vault)
    _git(["add", "-A"], cwd=vault)
    _git(["commit", "-m", "init"], cwd=vault)

    (vault / ".git" / "rebase-merge").mkdir()
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "conflicts")
    assert check["status"] == "fail"
    assert "rebase in progress" in check["detail"]
    (vault / ".git" / "rebase-merge").rmdir()

    (vault / ".git" / "MERGE_HEAD").write_text("deadbeef\n", encoding="utf-8")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "conflicts")
    assert check["status"] == "fail"
    assert "merge in progress" in check["detail"]


def test_conflicts_unmerged_paths_listed(doctor_env, capsys):
    vault = doctor_env["vault"]
    target = vault / "Synthesis" / "Objectives.md"
    _git(["init", "-b", "main"], cwd=vault)
    _git(["add", "-A"], cwd=vault)
    _git(["commit", "-m", "init"], cwd=vault)
    _git(["checkout", "-qb", "feature"], cwd=vault)
    target.write_text("# objectives\n\n- feature\n", encoding="utf-8")
    _git(["add", "-A"], cwd=vault)
    _git(["commit", "-m", "feature"], cwd=vault)
    _git(["checkout", "-q", "main"], cwd=vault)
    target.write_text("# objectives\n\n- main\n", encoding="utf-8")
    _git(["add", "-A"], cwd=vault)
    _git(["commit", "-m", "main"], cwd=vault)
    merged = subprocess.run(["git", "merge", "feature"], cwd=vault,
                            capture_output=True, text=True)
    assert merged.returncode != 0

    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "conflicts")
    assert check["status"] == "fail"
    assert "Synthesis/Objectives.md" in check["detail"]


# obsidian_git


def _write_obsidian_git(vault: Path, data: dict) -> Path:
    path = vault / ".obsidian" / "plugins" / "obsidian-git" / "data.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_obsidian_git_skip_ok_and_warn(doctor_env, capsys):
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "obsidian_git")
    assert check["status"] == "skip"

    _write_obsidian_git(doctor_env["vault"], {
        "autoSaveInterval": 0, "autoPushInterval": 0, "autoPullInterval": 0,
        "autoPullOnBoot": False, "autoBackupAfterFileChange": False,
    })
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "obsidian_git")
    assert check["status"] == "ok"

    _write_obsidian_git(doctor_env["vault"], {
        "autoSaveInterval": 10, "autoPushInterval": 0, "autoPullInterval": 0,
        "autoPullOnBoot": False, "autoBackupAfterFileChange": False,
    })
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "obsidian_git")
    assert check["status"] == "warn"
    assert "autoSaveInterval" in check["detail"]
    assert check["fix"] == "lexicon setup --fix-obsidian-git"


def test_obsidian_git_invalid_warns(doctor_env, capsys):
    path = _write_obsidian_git(doctor_env["vault"], {"autoSaveInterval": 0})
    path.write_text("{not json", encoding="utf-8")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "obsidian_git")
    assert check["status"] == "warn"
    assert "cannot parse" in check["detail"]


# approval_deny


def _write_settings(home: Path, deny: object) -> Path:
    path = home / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"permissions": {"deny": deny}}), encoding="utf-8")
    return path


def _verb_examples(verb: str) -> list[str]:
    return [rule.replace("approve", verb) for rule in doctor_mod.APPROVAL_EXAMPLES]


def _reject_examples() -> list[str]:
    return _verb_examples("reject")


def _supersede_examples() -> list[str]:
    return _verb_examples("supersede")


def test_approval_deny_skip_ok_and_warn(doctor_env, capsys):
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "approval_deny")
    assert check["status"] == "skip"
    assert "settings.json" in check["detail"]

    _write_settings(doctor_env["home"],
                    list(doctor_mod.APPROVAL_EXAMPLES) + _reject_examples()
                    + _supersede_examples())
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "approval_deny")
    assert check["status"] == "ok"
    assert "approve" in check["detail"] and "reject" in check["detail"]
    assert "supersede" in check["detail"]

    _write_settings(doctor_env["home"], list(doctor_mod.APPROVAL_EXAMPLES))
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "approval_deny")
    assert check["status"] == "warn"
    assert "lexicon triage reject" in check["detail"]
    assert "lexicon triage supersede" in check["detail"]
    for example in doctor_mod.APPROVAL_EXAMPLES:
        assert example in check["fix"]
    for example in _supersede_examples():
        assert example in check["fix"]

    # An install predating supersede (approve + reject only) must warn,
    # not report the owner-only policy healthy.
    _write_settings(doctor_env["home"],
                    list(doctor_mod.APPROVAL_EXAMPLES) + _reject_examples())
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "approval_deny")
    assert check["status"] == "warn"
    assert "lexicon triage supersede" in check["detail"]
    assert "lexicon triage approve" not in check["detail"]
    assert "lexicon triage reject" not in check["detail"]


def test_approval_deny_partial_coverage_warns(doctor_env, capsys):
    # Bare invocation covered but the absolute-path invocation is not.
    _write_settings(doctor_env["home"],
                    ["Bash(lexicon triage approve*)"] + _reject_examples()
                    + _supersede_examples())
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "approval_deny")
    assert check["status"] == "warn"
    assert "lexicon triage approve" in check["detail"]
    assert "reject" not in check["detail"]


def test_approval_deny_invalid_or_missing_deny_warns(doctor_env, capsys):
    path = doctor_env["home"] / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "approval_deny")
    assert check["status"] == "warn"
    assert "lexicon triage approve" in check["detail"]
    assert "lexicon triage reject" in check["detail"]
    assert "lexicon triage supersede" in check["detail"]

    path.write_text(json.dumps({"permissions": {}}), encoding="utf-8")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    assert _check(result, "approval_deny")["status"] == "warn"


def test_approval_deny_broad_globs_cover(doctor_env, capsys):
    _write_settings(doctor_env["home"],
                    ["Bash(*triage approve*)", "Bash(*triage reject*)",
                     "Bash(*triage supersede*)"])
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    assert _check(result, "approval_deny")["status"] == "ok"


# exit code, JSON shape, human render


def _make_healthy(env: dict, capsys) -> None:
    _write_fresh_index(env, env["vault"])
    _install_timer(env, capsys)
    code = main(["--root", str(env["vault"]), "--json", "sync"])
    assert code == 0
    capsys.readouterr()


def test_healthy_doctor_exits_zero(doctor_env, capsys):
    _make_healthy(doctor_env, capsys)
    result, code = _run_doctor(doctor_env, capsys=capsys)
    assert code == 0
    assert result["ok"] is True
    assert result["version"] == __version__
    assert [check["id"] for check in result["checks"]] == list(doctor_mod.CHECK_IDS)
    assert set(result) == {"ok", "checks", "version"}
    for check in result["checks"]:
        assert set(check) >= {"id", "status", "detail"}
        assert check["status"] in ("ok", "warn", "fail", "skip")


def test_warnings_alone_exit_zero(doctor_env, capsys):
    _write_fresh_index(doctor_env, doctor_env["vault"])
    state_path = _cache_dir(doctor_env) / "qmd" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["indexed_at"] = (
        datetime.now(timezone.utc) - timedelta(hours=1)
    ).isoformat()
    state_path.write_text(json.dumps(state), encoding="utf-8")
    _install_timer(doctor_env, capsys)
    _write_exe(doctor_env["bin"] / "qmd", _fake_qmd("qmd 2.8.0 (old)"))
    _write_exe(doctor_env["bin"] / "systemctl", "#!/bin/sh\nexit 1\n")
    _write_settings(doctor_env["home"], list(doctor_mod.APPROVAL_EXAMPLES))

    result, code = _run_doctor(doctor_env, capsys=capsys)
    assert code == 0
    assert result["ok"] is True
    statuses = {check["id"]: check["status"] for check in result["checks"]}
    assert statuses["index"] == "warn"
    assert statuses["qmd"] == "warn"
    assert statuses["timer"] == "warn"
    assert statuses["last_sync"] == "warn"
    assert statuses["approval_deny"] == "warn"
    assert "fail" not in statuses.values()


def test_any_fail_exits_one(doctor_env, capsys):
    result, code = _run_doctor(doctor_env, capsys=capsys)
    assert code == 1
    assert result["ok"] is False
    assert _check(result, "index")["status"] == "fail"
    assert _check(result, "timer")["status"] == "fail"


def test_human_render_lists_checks_fixes_and_summary(doctor_env, capsys):
    code = main(["--root", str(doctor_env["vault"]), "doctor"])
    out = capsys.readouterr().out
    assert code == 1
    assert "[ok] lexicon_version" in out
    assert "[FAIL] index" in out
    assert "[FAIL] timer" in out
    assert "[warn] last_sync" in out
    assert "[skip] obsidian_git" in out
    assert "fix: lexicon index" in out
    assert "fix: lexicon sync install-timer" in out
    assert "doctor: " in out
    summary = out.strip().splitlines()[-1]
    assert summary.startswith("doctor: ")
    assert "fail" in summary


def test_trailing_json_flag_matches_global(doctor_env, capsys):
    _make_healthy(doctor_env, capsys)
    code = main(["--root", str(doctor_env["vault"]), "doctor", "--json"])
    trailing = json.loads(capsys.readouterr().out)
    assert code == 0
    assert trailing["ok"] is True
    global_result, global_code = _run_doctor(doctor_env, capsys=capsys)
    assert global_code == 0
    # last_sync ages between the two runs; compare everything else exactly.
    for payload in (trailing, global_result):
        for check in payload["checks"]:
            if check["id"] == "last_sync":
                check["detail"] = "last sync"
    assert trailing == global_result


# read-only


def test_doctor_is_read_only(doctor_env, capsys):
    _make_healthy(doctor_env, capsys)
    _write_obsidian_git(doctor_env["vault"], {"autoSaveInterval": 10})
    _write_settings(doctor_env["home"],
                    list(doctor_mod.APPROVAL_EXAMPLES) + _reject_examples()
                    + _supersede_examples())
    before = (
        _tree(doctor_env["vault"]),
        _tree(doctor_env["cache"]),
        _tree(doctor_env["home"]),
        _tree(doctor_env["config"]),
    )

    code = main(["--root", str(doctor_env["vault"]), "doctor"])
    assert code == 0
    capsys.readouterr()
    _, json_code = _run_doctor(doctor_env, capsys=capsys)
    assert json_code == 0

    after = (
        _tree(doctor_env["vault"]),
        _tree(doctor_env["cache"]),
        _tree(doctor_env["home"]),
        _tree(doctor_env["config"]),
    )
    assert after == before


# deny rules --fix


_DENY_EXPECTED_CLAUDE = [
    "Bash(lexicon triage approve*)",
    "Bash(lexicon * triage approve*)",
    "Bash(*/lexicon triage approve*)",
    "Bash(*/lexicon * triage approve*)",
    "Bash(lexicon triage reject*)",
    "Bash(lexicon * triage reject*)",
    "Bash(*/lexicon triage reject*)",
    "Bash(*/lexicon * triage reject*)",
    "Bash(lexicon triage supersede*)",
    "Bash(lexicon * triage supersede*)",
    "Bash(*/lexicon triage supersede*)",
    "Bash(*/lexicon * triage supersede*)",
]

_CODEX_ALLOW_LINE = 'prefix_rule(pattern = ["ls"], decision = "allow")'


def _codex_token_suffixes(verb: str, vault: str) -> list[list[str]]:
    return [
        ["triage", verb],
        ["--json", "triage", verb],
        ["--root", vault, "triage", verb],
        [f"--root={vault}", "triage", verb],
        ["--json", "--root", vault, "triage", verb],
        ["--json", f"--root={vault}", "triage", verb],
        ["--root", vault, "--json", "triage", verb],
        [f"--root={vault}", "--json", "triage", verb],
    ]


def _format_codex_line(pattern: list[str]) -> str:
    return (
        "prefix_rule(pattern = "
        f"{json.dumps(pattern, ensure_ascii=False)}"
        ', decision = "forbidden")'
    )


def _deny_paths(home: Path) -> tuple[Path, Path]:
    return (
        home / ".claude" / "settings.json",
        home / ".codex" / "rules" / "lexicon.rules",
    )


def _fake_lexicon_bin(env: dict) -> Path:
    path = env["bin"] / "lexicon"
    _write_exe(path, "#!/bin/sh\nexit 0\n")
    return path


def _assert_codex_variants(text: str, abs_exe: str, vault: str) -> None:
    for verb in ("approve", "reject", "supersede"):
        assert _format_codex_line(["lexicon", "triage", verb]) in text
        assert _format_codex_line(["lexicon", "--json", "triage", verb]) in text
        for suffix in _codex_token_suffixes(verb, vault)[2:]:
            assert _format_codex_line(["lexicon", *suffix]) in text
        assert _format_codex_line([abs_exe, "triage", verb]) in text
        assert _format_codex_line([abs_exe, "--json", "triage", verb]) in text
        assert _format_codex_line(
            [abs_exe, "--root", vault, "triage", verb]
        ) in text
        assert _format_codex_line(
            [abs_exe, f"--root={vault}", "triage", verb]
        ) in text
        assert _format_codex_line(
            [abs_exe, "--root", vault, "--json", "triage", verb]
        ) in text
    assert "# BEGIN lexicon-managed" in text
    assert "# END lexicon-managed" in text


def _expected_codex_lines(abs_exe: str, vault: str) -> list[str]:
    lines: list[str] = []
    for exe in ("lexicon", abs_exe):
        for verb in ("approve", "reject", "supersede"):
            for suffix in _codex_token_suffixes(verb, vault):
                lines.append(_format_codex_line([exe, *suffix]))
    return lines


def _codex_check(rules_path: Path, cmd: list[str]) -> dict:
    # `codex` is a node script (`#!/usr/bin/env node`); fixture PATH
    # shadows `node` with a fake, so filter fixture bins for this call.
    env = dict(os.environ)
    filtered = [
        entry for entry in env.get("PATH", "").split(os.pathsep)
        if "pytest-of-agent" not in entry
    ]
    env["PATH"] = os.pathsep.join(filtered)
    codex = shutil.which("codex", path=env["PATH"])
    if codex is None:
        codex = shutil.which("codex")
    if codex is None:
        pytest.skip("codex not installed")
    proc = subprocess.run(
        [codex, "execpolicy", "check", "--rules", str(rules_path), *cmd],
        capture_output=True, text=True, env=env,
    )
    assert proc.returncode == 0, (
        f"codex execpolicy failed for {cmd}: {proc.stderr}"
    )
    return json.loads(proc.stdout)


def _assert_codex_denied(rules_path: Path, cmd: list[str]) -> None:
    result = _codex_check(rules_path, cmd)
    assert result.get("decision") == "forbidden", (
        f"{cmd} should be forbidden: {result}"
    )


def _assert_codex_allowed(rules_path: Path, cmd: list[str]) -> None:
    result = _codex_check(rules_path, cmd)
    assert result.get("decision") != "forbidden", (
        f"{cmd} should be allowed: {result}"
    )


def _assert_codex_enforced(
    rules_path: Path, abs_exe: str, vault: str
) -> None:
    for exe in ("lexicon", abs_exe):
        for verb in ("approve", "reject", "supersede"):
            for suffix in _codex_token_suffixes(verb, vault):
                _assert_codex_denied(rules_path, [exe, *suffix, "op-1"])
    for cmd in (
        ["lexicon", "triage", "queue"],
        ["lexicon", "--json", "triage", "queue"],
        ["lexicon", "--root", vault, "triage", "queue"],
        [abs_exe, "--root", vault, "triage", "queue"],
        ["lexicon", "triage", "pending"],
        ["lexicon", "search", "hello"],
        # Attested supersede puts evidence flags before the verb, so the
        # plain prefix rules above must not block the verified route.
        ["lexicon", "triage", "--owner-quote", "yes", "--channel",
         "leader-chat", "supersede", "op-1"],
    ):
        _assert_codex_allowed(rules_path, cmd)


def test_doctor_fix_absent_files_creates_both(doctor_env, capsys):
    env = doctor_env
    fake_lexicon = _fake_lexicon_bin(env)
    claude_path, codex_path = _deny_paths(env["home"])
    assert not claude_path.exists()
    assert not codex_path.exists()

    result, _ = _run_doctor(env, "--fix", capsys=capsys)
    assert result["fix"]["ok"] is True
    assert result["fix"]["changed"] is True
    assert _check(result, "approval_deny")["status"] == "ok"

    data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert data["permissions"]["deny"] == _DENY_EXPECTED_CLAUDE
    vault = os.path.abspath(str(env["vault"]))
    text = codex_path.read_text(encoding="utf-8")
    _assert_codex_variants(text, str(fake_lexicon), vault)
    for line in _expected_codex_lines(str(fake_lexicon), vault):
        assert line in text
    _assert_codex_enforced(codex_path, str(fake_lexicon), vault)
    assert not Path(f"{claude_path}.lexicon-bak").exists()
    assert not Path(f"{codex_path}.lexicon-bak").exists()

    before = (claude_path.read_bytes(), codex_path.read_bytes())
    second, _ = _run_doctor(env, "--fix", capsys=capsys)
    assert second["fix"]["changed"] is False
    assert (claude_path.read_bytes(), codex_path.read_bytes()) == before


def test_doctor_fix_preserves_existing_and_backs_up(doctor_env, capsys):
    env = doctor_env
    fake_lexicon = _fake_lexicon_bin(env)
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)
    claude_path.write_text(
        json.dumps(
            {
                "permissions": {
                    "allow": ["Bash(ls*)"],
                    "deny": ["Bash(rm*)"],
                },
                "model": "opus",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(f"# mine\n{_CODEX_ALLOW_LINE}\n", encoding="utf-8")
    before_claude = claude_path.read_bytes()
    before_codex = codex_path.read_bytes()

    result, _ = _run_doctor(env, "--fix", capsys=capsys)
    assert result["fix"]["changed"] is True
    assert _check(result, "approval_deny")["status"] == "ok"

    assert Path(f"{claude_path}.lexicon-bak").read_bytes() == before_claude
    assert Path(f"{codex_path}.lexicon-bak").read_bytes() == before_codex
    data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert data["model"] == "opus"
    assert data["permissions"]["allow"] == ["Bash(ls*)"]
    assert data["permissions"]["deny"][0] == "Bash(rm*)"
    for rule in _DENY_EXPECTED_CLAUDE:
        assert rule in data["permissions"]["deny"]
    vault = os.path.abspath(str(env["vault"]))
    text = codex_path.read_text(encoding="utf-8")
    assert text.startswith(f"# mine\n{_CODEX_ALLOW_LINE}\n")
    _assert_codex_variants(text, str(fake_lexicon), vault)

    before = (claude_path.read_bytes(), codex_path.read_bytes())
    second, _ = _run_doctor(env, "--fix", capsys=capsys)
    assert second["fix"]["changed"] is False
    assert (claude_path.read_bytes(), codex_path.read_bytes()) == before


def test_doctor_without_fix_writes_nothing(doctor_env, capsys):
    env = doctor_env
    _fake_lexicon_bin(env)
    claude_path, codex_path = _deny_paths(env["home"])

    result, _ = _run_doctor(env, capsys=capsys)
    assert "fix" not in result
    assert not claude_path.exists()
    assert not codex_path.exists()

    claude_path.parent.mkdir(parents=True, exist_ok=True)
    claude_path.write_text(
        json.dumps({"permissions": {"deny": ["Bash(rm*)"]}}),
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text("# unrelated\n", encoding="utf-8")
    before = (claude_path.read_bytes(), codex_path.read_bytes())
    result, _ = _run_doctor(env, capsys=capsys)
    assert "fix" not in result
    assert _check(result, "approval_deny")["status"] == "warn"
    assert (claude_path.read_bytes(), codex_path.read_bytes()) == before
    assert not Path(f"{claude_path}.lexicon-bak").exists()
    assert not Path(f"{codex_path}.lexicon-bak").exists()


def test_doctor_fix_partial_and_stale_codex(doctor_env, capsys):
    env = doctor_env
    fake_lexicon = _fake_lexicon_bin(env)
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)
    claude_path.write_text(
        json.dumps({"permissions": {"deny": _DENY_EXPECTED_CLAUDE[:4]}}),
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        "# before\n"
        "# BEGIN lexicon-managed\n"
        'prefix_rule(pattern = ["lexicon", "triage", "approve"],'
        ' decision = "forbidden")\n'
        "# END lexicon-managed\n"
        "# after\n",
        encoding="utf-8",
    )
    before_claude = claude_path.read_bytes()
    before_codex = codex_path.read_bytes()

    result, _ = _run_doctor(env, "--fix", capsys=capsys)
    assert result["fix"]["changed"] is True
    assert _check(result, "approval_deny")["status"] == "ok"
    assert Path(f"{claude_path}.lexicon-bak").read_bytes() == before_claude
    assert Path(f"{codex_path}.lexicon-bak").read_bytes() == before_codex

    data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert data["permissions"]["deny"] == _DENY_EXPECTED_CLAUDE
    vault = os.path.abspath(str(env["vault"]))
    text = codex_path.read_text(encoding="utf-8")
    assert text.startswith("# before\n")
    assert text.endswith("# after\n")
    _assert_codex_variants(text, str(fake_lexicon), vault)
    for line in _expected_codex_lines(str(fake_lexicon), vault):
        assert line in text


def test_doctor_fix_migrates_pre_supersede_install(doctor_env, capsys):
    # Existing installation: eight Claude rules (approve + reject) and a
    # Codex managed block with no supersede lines. Plain doctor must warn
    # for supersede; --fix must add only the missing supersede coverage.
    env = doctor_env
    fake_lexicon = _fake_lexicon_bin(env)
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)
    claude_path.write_text(
        json.dumps({"permissions": {"deny": _DENY_EXPECTED_CLAUDE[:8]}}),
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        "# before\n"
        "# BEGIN lexicon-managed\n"
        'prefix_rule(pattern = ["lexicon", "triage", "approve"],'
        ' decision = "forbidden")\n'
        "# END lexicon-managed\n"
        "# after\n",
        encoding="utf-8",
    )

    result, _ = _run_doctor(env, capsys=capsys)
    check = _check(result, "approval_deny")
    assert check["status"] == "warn"
    assert "lexicon triage supersede" in check["detail"]

    result, _ = _run_doctor(env, "--fix", capsys=capsys)
    assert result["fix"]["ok"] is True
    assert result["fix"]["changed"] is True
    assert _check(result, "approval_deny")["status"] == "ok"
    data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert data["permissions"]["deny"] == _DENY_EXPECTED_CLAUDE
    vault = os.path.abspath(str(env["vault"]))
    text = codex_path.read_text(encoding="utf-8")
    assert text.startswith("# before\n")
    assert text.endswith("# after\n")
    _assert_codex_variants(text, str(fake_lexicon), vault)
    _assert_codex_enforced(codex_path, str(fake_lexicon), vault)


def test_doctor_fix_human_render_reports_fix(doctor_env, capsys):
    env = doctor_env
    _fake_lexicon_bin(env)
    code = main(["--root", str(env["vault"]), "doctor", "--fix"])
    assert code in (0, 1)
    out = capsys.readouterr().out
    assert "deny rules" in out
    assert "approval_deny" in out

    code = main(["--root", str(env["vault"]), "doctor", "--fix"])
    assert code in (0, 1)
    out = capsys.readouterr().out
    assert "already installed" in out


def test_doctor_fix_equivalent_to_setup_fix(doctor_env, capsys):
    env = doctor_env
    fake_lexicon = _fake_lexicon_bin(env)
    _write_exe(
        env["bin"] / "npm",
        "#!/usr/bin/env python3\nprint('10.8.0')\n",
    )
    claude_path, codex_path = _deny_paths(env["home"])

    result, _ = _run_doctor(env, "--fix", capsys=capsys)
    assert result["fix"]["changed"] is True
    before = (claude_path.read_bytes(), codex_path.read_bytes())

    code = main(
        ["--json", "setup", "--path", str(env["vault"]),
         "--no-index", "--no-timer", "--fix-deny"]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    step = next(s for s in payload["steps"] if s["name"] == "deny_rules")
    assert step["status"] == "ok"
    assert (claude_path.read_bytes(), codex_path.read_bytes()) == before
    vault = os.path.abspath(str(env["vault"]))
    _assert_codex_variants(
        codex_path.read_text(encoding="utf-8"), str(fake_lexicon), vault
    )
    data = json.loads(claude_path.read_text(encoding="utf-8"))
    for rule in _DENY_EXPECTED_CLAUDE:
        assert rule in data["permissions"]["deny"]


def test_doctor_fix_malformed_claude_preserved_and_exits_nonzero(
    doctor_env, capsys
):
    env = doctor_env
    _fake_lexicon_bin(env)
    _make_healthy(env, capsys)
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)

    for bad in (
        b"\xff\xfenot-utf8",
        b"{not json",
        b"[]",
        b'"just a string"',
    ):
        claude_path.write_bytes(bad)
        bak = Path(f"{claude_path}.lexicon-bak")
        if bak.exists():
            bak.unlink()
        if codex_path.exists():
            codex_path.unlink()
            cbak = Path(f"{codex_path}.lexicon-bak")
            if cbak.exists():
                cbak.unlink()

        result, code = _run_doctor(env, "--fix", capsys=capsys)
        assert code == 1
        assert result["fix"]["ok"] is False
        assert "original left unchanged" in result["fix"]["claude"]["detail"]
        assert claude_path.read_bytes() == bad
        assert not Path(f"{claude_path}.lexicon-bak").exists()


def test_doctor_fix_paths_with_spaces_enforced(doctor_env, capsys, tmp_path):
    import os as _os

    env = doctor_env
    spaced_bin = tmp_path / "spaced bin"
    spaced_bin.mkdir(exist_ok=True)
    spaced_lexicon = spaced_bin / "lexicon"
    _write_exe(spaced_lexicon, "#!/bin/sh\nexit 0\n")
    orig_path = _os.environ.get("PATH", "")
    try:
        _os.environ["PATH"] = f"{spaced_bin}{_os.pathsep}{orig_path}"
        vault_src = env["vault"]
        spaced_vault = tmp_path / "vault with space"
        if spaced_vault.exists():
            import shutil as _shutil

            _shutil.rmtree(spaced_vault)
        import shutil as _shutil2

        _shutil2.copytree(vault_src, spaced_vault)
        claude_path, codex_path = _deny_paths(env["home"])

        code = main(
            ["--root", str(spaced_vault), "--json", "doctor", "--fix"]
        )
        assert code in (0, 1)
        payload = json.loads(capsys.readouterr().out)
        assert payload["fix"]["ok"] is True
        vault = _os.path.abspath(str(spaced_vault))
        abs_exe = _os.path.abspath(str(spaced_lexicon))
        text = codex_path.read_text(encoding="utf-8")
        _assert_codex_variants(text, abs_exe, vault)
        _assert_codex_enforced(codex_path, abs_exe, vault)
    finally:
        _os.environ["PATH"] = orig_path


def test_doctor_fix_wrong_type_nested_claude_preserved(
    doctor_env, capsys
):
    env = doctor_env
    _fake_lexicon_bin(env)
    _make_healthy(env, capsys)
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)

    for payload in (
        {"permissions": "custom"},
        {"permissions": {"deny": "Bash(rm*)"}},
        {"permissions": {"deny": {"rule": 1}}},
    ):
        bad = (json.dumps(payload) + "\n").encode("utf-8")
        claude_path.write_bytes(bad)
        bak = Path(f"{claude_path}.lexicon-bak")
        if bak.exists():
            bak.unlink()

        result, code = _run_doctor(env, "--fix", capsys=capsys)
        assert code == 1
        assert result["fix"]["ok"] is False
        assert "original left unchanged" in result["fix"]["claude"]["detail"]
        assert claude_path.read_bytes() == bad
        assert not Path(f"{claude_path}.lexicon-bak").exists()

        # Repeat fails the same way without touching the file.
        again, code = _run_doctor(env, "--fix", capsys=capsys)
        assert code == 1
        assert again["fix"]["ok"] is False
        assert claude_path.read_bytes() == bad
        assert not Path(f"{claude_path}.lexicon-bak").exists()

    # Missing keys are still created normally.
    claude_path.write_text(json.dumps({}) + "\n", encoding="utf-8")
    result, _ = _run_doctor(env, "--fix", capsys=capsys)
    assert result["fix"]["ok"] is True
    data = json.loads(claude_path.read_text(encoding="utf-8"))
    for rule in _DENY_EXPECTED_CLAUDE:
        assert rule in data["permissions"]["deny"]


def test_doctor_fix_broken_codex_markers_preserved(
    doctor_env, capsys
):
    env = doctor_env
    _fake_lexicon_bin(env)
    _make_healthy(env, capsys)
    _, codex_path = _deny_paths(env["home"])
    codex_path.parent.mkdir(parents=True, exist_ok=True)

    stale = (
        '# BEGIN lexicon-managed\n'
        'prefix_rule(pattern = ["stale"], decision = "forbidden")\n'
        '# END lexicon-managed\n'
    )
    variants = (
        # BEGIN without END; the unrelated line after BEGIN must survive.
        "# my header\n# BEGIN lexicon-managed\nunrelated-user-line\n",
        # END without BEGIN.
        "# END lexicon-managed\n",
        # Duplicated block.
        f"{stale}{stale}",
        # END before BEGIN.
        "# END lexicon-managed\n# BEGIN lexicon-managed\n",
    )
    for bad in variants:
        codex_path.write_text(bad, encoding="utf-8")
        raw = codex_path.read_bytes()
        bak = Path(f"{codex_path}.lexicon-bak")
        if bak.exists():
            bak.unlink()

        result, code = _run_doctor(env, "--fix", capsys=capsys)
        assert code == 1
        assert result["fix"]["ok"] is False
        assert "original left unchanged" in result["fix"]["codex"]["detail"]
        assert codex_path.read_bytes() == raw
        if "unrelated-user-line" in bad:
            assert "unrelated-user-line" in codex_path.read_text(
                encoding="utf-8"
            )
        assert not Path(f"{codex_path}.lexicon-bak").exists()

        # Repeat fails the same way without touching the file.
        again, code = _run_doctor(env, "--fix", capsys=capsys)
        assert code == 1
        assert again["fix"]["ok"] is False
        assert codex_path.read_bytes() == raw
        assert not Path(f"{codex_path}.lexicon-bak").exists()


# audio (optional transcription dependencies)


_FAKE_AUDIO_DOCTOR = """\
#!/usr/bin/env python3
import os
import sys
if sys.argv[1:] == ["--help"]:
    print("usage: audio-transcribe FILE [--format json] (fake)")
elif sys.argv[1:] == ["--check-key"]:
    if os.environ.get("ASSEMBLYAI_API_KEY"):
        print("key ok")
        sys.exit(0)
    print("no key", file=sys.stderr)
    sys.exit(1)
else:
    sys.exit(2)
"""


def _hide_audio(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    _hide_on_which(monkeypatch, *names)
    monkeypatch.delenv("AUDIO_TRANSCRIBE_BIN", raising=False)


def test_audio_checks_skip_when_optional_missing(
    doctor_env, capsys, monkeypatch
):
    _hide_audio(monkeypatch, "ffmpeg", "ffprobe", "audio-transcribe")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    assert _check(result, "audio_ffmpeg")["status"] == "skip"
    assert _check(result, "audio_processor")["status"] == "skip"
    assert "audio-transcribe not found" in _check(result, "audio_processor")["detail"]
    assert _check(result, "audio_key")["status"] == "skip"
    for check_id in ("audio_ffmpeg", "audio_processor", "audio_key"):
        assert _check(result, check_id)["status"] != "fail"


def test_audio_ffmpeg_ok(doctor_env, capsys, monkeypatch):
    _hide_audio(monkeypatch, "audio-transcribe")
    _write_exe(doctor_env["bin"] / "ffmpeg", "#!/bin/sh\nexit 0\n")
    _write_exe(doctor_env["bin"] / "ffprobe", "#!/bin/sh\nexit 0\n")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "audio_ffmpeg")
    assert check["status"] == "ok"
    assert "ffmpeg at" in check["detail"]
    assert "ffprobe at" in check["detail"]


def test_audio_ffmpeg_missing_ffprobe_warns(doctor_env, capsys, monkeypatch):
    _hide_audio(monkeypatch, "audio-transcribe", "ffprobe")
    _write_exe(doctor_env["bin"] / "ffmpeg", "#!/bin/sh\nexit 0\n")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "audio_ffmpeg")
    assert check["status"] == "warn"
    assert "ffprobe not found" in check["detail"]
    assert "ffmpeg at" in check["detail"]
    assert "fix" in check


def test_audio_ffmpeg_missing_ffmpeg_warns(doctor_env, capsys, monkeypatch):
    _hide_audio(monkeypatch, "audio-transcribe", "ffmpeg")
    _write_exe(doctor_env["bin"] / "ffprobe", "#!/bin/sh\nexit 0\n")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "audio_ffmpeg")
    assert check["status"] == "warn"
    assert "ffmpeg not found" in check["detail"]
    assert "ffprobe at" in check["detail"]


def test_audio_processor_ok_warn_and_missing(doctor_env, capsys, monkeypatch):
    _write_exe(doctor_env["bin"] / "audio-transcribe", _FAKE_AUDIO_DOCTOR)
    monkeypatch.delenv("AUDIO_TRANSCRIBE_BIN", raising=False)
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "audio_processor")
    assert check["status"] == "ok"
    assert "usage: audio-transcribe FILE [--format json] (fake)" in check["detail"]

    _write_exe(doctor_env["bin"] / "audio-transcribe", "#!/bin/sh\nexit 1\n")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "audio_processor")
    assert check["status"] == "warn"
    assert "did not respond to --help" in check["detail"]

    _hide_audio(monkeypatch, "audio-transcribe")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    assert _check(result, "audio_processor")["status"] == "skip"


def test_audio_processor_bad_override_warns(doctor_env, capsys, monkeypatch):
    missing = str(doctor_env["tmp"] / "no-transcribe")
    monkeypatch.setenv("AUDIO_TRANSCRIBE_BIN", missing)
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "audio_processor")
    assert check["status"] == "warn"
    assert "AUDIO_TRANSCRIBE_BIN" in check["detail"]
    assert missing in check["detail"]


def test_audio_key_ok_missing_and_never_exposes_key(
    doctor_env, capsys, monkeypatch
):
    _write_exe(doctor_env["bin"] / "audio-transcribe", _FAKE_AUDIO_DOCTOR)
    monkeypatch.delenv("AUDIO_TRANSCRIBE_BIN", raising=False)

    monkeypatch.setenv("ASSEMBLYAI_API_KEY", "secret-key-abc")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    assert _check(result, "audio_key")["status"] == "ok"
    assert "secret-key-abc" not in json.dumps(result)

    monkeypatch.delenv("ASSEMBLYAI_API_KEY")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "audio_key")
    assert check["status"] == "warn"
    assert "--check-key failed" in check["detail"]
    assert "ASSEMBLYAI_API_KEY" in check["detail"]
    assert "ASSEMBLYAI_API_KEY" in check["fix"]


def test_audio_key_skipped_without_processor(doctor_env, capsys, monkeypatch):
    _hide_audio(monkeypatch, "audio-transcribe")
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    check = _check(result, "audio_key")
    assert check["status"] == "skip"
    assert "no audio-transcribe" in check["detail"]


def test_audio_missing_does_not_fail_core_doctor(doctor_env, capsys, monkeypatch):
    _make_healthy(doctor_env, capsys)
    _hide_audio(monkeypatch, "ffmpeg", "ffprobe", "audio-transcribe")
    result, code = _run_doctor(doctor_env, capsys=capsys)
    assert code == 0
    assert result["ok"] is True


def test_audio_probes_use_argv_without_shell_and_no_provider(
    doctor_env, capsys, monkeypatch
):
    exe = _write_exe(doctor_env["bin"] / "audio-transcribe", _FAKE_AUDIO_DOCTOR)
    _write_exe(doctor_env["bin"] / "ffmpeg", "#!/bin/sh\nexit 0\n")
    _write_exe(doctor_env["bin"] / "ffprobe", "#!/bin/sh\nexit 0\n")
    monkeypatch.delenv("AUDIO_TRANSCRIBE_BIN", raising=False)
    monkeypatch.setenv("ASSEMBLYAI_API_KEY", "secret-key-abc")
    seen: list = []
    real_run = subprocess.run

    def recording_run(argv, *args, **kwargs):
        seen.append((argv, kwargs))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording_run)
    result, _ = _run_doctor(doctor_env, capsys=capsys)
    assert _check(result, "audio_processor")["status"] == "ok"
    assert _check(result, "audio_key")["status"] == "ok"
    audio_calls = [
        (argv, kwargs) for argv, kwargs in seen
        if argv and argv[0] == str(exe)
    ]
    assert audio_calls, "expected audio-transcribe probes"
    for argv, kwargs in audio_calls:
        assert isinstance(argv, list)
        assert kwargs.get("shell") in (None, False)
        assert argv[1:] in (["--help"], ["--check-key"])
