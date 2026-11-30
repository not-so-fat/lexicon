"""Timer installers: systemd and launchd units render without side effects."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lexicon.cli import main


@pytest.fixture
def timer_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Fresh vault with HOME and XDG dirs pointed at temp dirs."""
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
    root = tmp_path / "vault"
    assert main(["init", str(root), "--vault-id", "timer-vault"]) == 0
    return {"home": home, "cache": cache, "root": root}


def run_timer(root: Path, *extra: str, capsys) -> tuple[dict, int]:
    code = main(["--root", str(root), "--json", "sync", *extra])
    return json.loads(capsys.readouterr().out), code


def forbid_subprocess(monkeypatch: pytest.MonkeyPatch):
    calls: list = []

    def fail(*args, **kwargs):
        calls.append(args)
        raise AssertionError(f"must not invoke subprocess in tests: {args}")

    monkeypatch.setattr(subprocess, "run", fail)
    return calls


def test_systemd_install_dry_run_prints_paths_and_contents(timer_env, capsys):
    result, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "systemd", "--dry-run",
        capsys=capsys,
    )
    assert code == 0
    assert result["ok"] is True
    assert result["platform"] == "systemd"
    assert result["enabled"] is False

    service = timer_env["home"] / ".config/systemd/user/lexicon-sync-timer-vault.service"
    timer = timer_env["home"] / ".config/systemd/user/lexicon-sync-timer-vault.timer"
    assert result["files"] == [str(service), str(timer)]
    assert not service.exists()
    assert not timer.exists()

    contents = result["contents"]
    assert "Type=oneshot" in contents[str(service)]
    assert f"--root {timer_env['root']} sync" in contents[str(service)]
    assert str(timer_env["root"]) in contents[str(service)]
    assert Path(contents[str(service)].split("ExecStart=", 1)[1].split()[0]).is_absolute()
    assert "OnBootSec=1min" in contents[str(timer)]
    assert "OnUnitActiveSec=3min" in contents[str(timer)]
    assert "Persistent=true" in contents[str(timer)]


def test_launchd_install_dry_run_prints_paths_and_contents(timer_env, capsys):
    result, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "launchd", "--dry-run",
        capsys=capsys,
    )
    assert code == 0
    assert result["platform"] == "launchd"
    plist = timer_env["home"] / "Library/LaunchAgents/com.lexicon.sync.timer-vault.plist"
    assert result["files"] == [str(plist)]
    assert not plist.exists()

    text = result["contents"][str(plist)]
    assert "<integer>180</integer>" in text
    assert "<key>RunAtLoad</key>" in text
    assert "<string>--root</string>" in text
    assert f"<string>{timer_env['root']}</string>" in text
    assert "<string>sync</string>" in text
    expected_log = timer_env["cache"] / "lexicon" / "timer-vault" / "sync.log"
    assert f"<string>{expected_log}</string>" in text


def test_systemd_install_no_enable_writes_without_systemctl(
    timer_env, capsys, monkeypatch
):
    calls = forbid_subprocess(monkeypatch)
    result, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "systemd", "--no-enable",
        capsys=capsys,
    )
    assert code == 0
    assert result["enabled"] is False
    assert calls == []
    for path in result["files"]:
        assert Path(path).is_file()
    timer_text = Path(result["files"][1]).read_text(encoding="utf-8")
    assert "OnUnitActiveSec=3min" in timer_text


def test_launchd_install_no_enable_writes_without_launchctl(
    timer_env, capsys, monkeypatch
):
    calls = forbid_subprocess(monkeypatch)
    result, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "launchd", "--no-enable",
        capsys=capsys,
    )
    assert code == 0
    assert result["enabled"] is False
    assert calls == []
    (plist,) = result["files"]
    assert Path(plist).is_file()
    assert "<integer>180</integer>" in Path(plist).read_text(encoding="utf-8")


def test_dry_run_human_output_shows_paths_and_contents(timer_env, capsys):
    code = main(
        ["--root", str(timer_env["root"]), "sync", "install-timer",
         "--platform", "systemd", "--dry-run"]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "lexicon-sync-timer-vault.service" in out
    assert "lexicon-sync-timer-vault.timer" in out
    assert "Type=oneshot" in out
    assert "OnUnitActiveSec=3min" in out
    assert f"--root {timer_env['root']} sync" in out


def test_uninstall_dry_run_and_no_enable(timer_env, capsys, monkeypatch):
    calls = forbid_subprocess(monkeypatch)
    installed, _ = run_timer(
        timer_env["root"], "install-timer", "--platform", "systemd", "--no-enable",
        capsys=capsys,
    )
    assert all(Path(path).is_file() for path in installed["files"])

    preview, code = run_timer(
        timer_env["root"], "uninstall-timer", "--platform", "systemd", "--dry-run",
        capsys=capsys,
    )
    assert code == 0
    assert preview["files"] == installed["files"]
    assert all(Path(path).is_file() for path in preview["files"])

    removed, code = run_timer(
        timer_env["root"], "uninstall-timer", "--platform", "systemd", "--no-enable",
        capsys=capsys,
    )
    assert code == 0
    assert removed["enabled"] is False
    assert removed["files"] == installed["files"]
    assert all(not Path(path).exists() for path in removed["files"])
    assert calls == []

    empty, code = run_timer(
        timer_env["root"], "uninstall-timer", "--platform", "systemd", "--no-enable",
        capsys=capsys,
    )
    assert code == 0
    assert empty["files"] == []


def test_launchd_uninstall_no_enable(timer_env, capsys, monkeypatch):
    calls = forbid_subprocess(monkeypatch)
    installed, _ = run_timer(
        timer_env["root"], "install-timer", "--platform", "launchd", "--no-enable",
        capsys=capsys,
    )
    removed, code = run_timer(
        timer_env["root"], "uninstall-timer", "--platform", "launchd", "--no-enable",
        capsys=capsys,
    )
    assert code == 0
    assert removed["files"] == installed["files"]
    assert all(not Path(path).exists() for path in removed["files"])
    assert calls == []


def test_install_uses_lexicon_executable_when_on_path(
    timer_env, capsys, monkeypatch, tmp_path
):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_lexicon = fake_bin / "lexicon"
    fake_lexicon.write_text("#!/bin/sh\nexec true\n", encoding="utf-8")
    fake_lexicon.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_bin}{':'}{'/usr/bin'}{':'}{'/bin'}")
    result, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "systemd", "--dry-run",
        capsys=capsys,
    )
    assert code == 0
    service = result["contents"][result["files"][0]]
    assert f"ExecStart={fake_lexicon} --root {timer_env['root']} sync" in service


def test_install_falls_back_to_python_m_lexicon(timer_env, capsys, monkeypatch):
    monkeypatch.setenv("PATH", "/nonexistent-path-for-lexicon-test")
    result, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "systemd", "--dry-run",
        capsys=capsys,
    )
    assert code == 0
    service = result["contents"][result["files"][0]]
    assert f"{sys.executable} -m lexicon --root {timer_env['root']} sync" in service


def _record_subprocess(monkeypatch: pytest.MonkeyPatch) -> list:
    """Replace subprocess.run with a recorder that always succeeds."""
    calls: list = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def test_launchd_install_enabled_creates_cache_dir_and_bootstraps(
    timer_env, capsys, monkeypatch
):
    calls = _record_subprocess(monkeypatch)
    cache_dir = timer_env["cache"] / "lexicon" / "timer-vault"
    assert not cache_dir.exists()

    result, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "launchd",
        capsys=capsys,
    )
    assert code == 0
    assert result["ok"] is True
    assert result["platform"] == "launchd"
    assert result["enabled"] is True
    (plist,) = result["files"]
    assert Path(plist).is_file()
    assert cache_dir.is_dir()
    assert calls == [["launchctl", "bootstrap", f"gui/{os.getuid()}", plist]]


def test_launchd_uninstall_enabled_uses_domain_and_plist_target(
    timer_env, capsys, monkeypatch
):
    installed, _ = run_timer(
        timer_env["root"], "install-timer", "--platform", "launchd", "--no-enable",
        capsys=capsys,
    )
    (plist,) = installed["files"]
    assert Path(plist).is_file()

    calls = _record_subprocess(monkeypatch)
    removed, code = run_timer(
        timer_env["root"], "uninstall-timer", "--platform", "launchd",
        capsys=capsys,
    )
    assert code == 0
    assert removed["files"] == [plist]
    assert not Path(plist).exists()
    assert calls == [["launchctl", "bootout", f"gui/{os.getuid()}", plist]]
