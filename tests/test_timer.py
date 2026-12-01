"""Timer installers: systemd and launchd units render without side effects."""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lexicon.cli import main
from lexicon.commands.sync import timer_path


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
    assert "Environment=PATH=" in contents[str(service)]
    service_path_value = next(
        line.split("PATH=", 1)[1].strip().strip('"')
        for line in contents[str(service)].splitlines()
        if "PATH=" in line
    )
    service_components = service_path_value.split(":")
    assert "/usr/bin" in service_components
    assert "/bin" in service_components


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
    assert "<key>EnvironmentVariables</key>" in text
    assert "<key>PATH</key>" in text
    parsed = plistlib.loads(text.encode("utf-8"))
    plist_components = parsed["EnvironmentVariables"]["PATH"].split(":")
    assert "/usr/bin" in plist_components
    assert "/bin" in plist_components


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
    assert "Environment=PATH=" in out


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
    assert calls == [
        ["launchctl", "bootout", f"gui/{os.getuid()}", plist],
        ["launchctl", "bootstrap", f"gui/{os.getuid()}", plist],
    ]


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


def _fake_which_for_timer(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point lexicon/qmd/node at fixed locations for PATH assertions."""
    lexicon = home / ".local" / "bin" / "lexicon"
    real_which = shutil.which

    def fake_which(name: str, *args, **kwargs):
        if name == "lexicon":
            return str(lexicon)
        if name == "qmd":
            return "/opt/homebrew/bin/qmd"
        if name == "node":
            return "/usr/local/bin/node"
        return real_which(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", fake_which)


def test_systemd_service_includes_timer_path(timer_env, capsys, monkeypatch):
    _fake_which_for_timer(timer_env["home"], monkeypatch)
    result, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "systemd", "--dry-run",
        capsys=capsys,
    )
    assert code == 0
    expected = (
        f"{timer_env['home']}/.local/bin"
        ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    )
    service = result["contents"][result["files"][0]]
    assert f"Environment=PATH={expected}\n" in service


def test_launchd_plist_includes_timer_path(timer_env, capsys, monkeypatch):
    _fake_which_for_timer(timer_env["home"], monkeypatch)
    result, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "launchd", "--dry-run",
        capsys=capsys,
    )
    assert code == 0
    (plist,) = result["files"]
    text = result["contents"][plist]
    parsed = plistlib.loads(text.encode("utf-8"))
    expected = (
        f"{timer_env['home']}/.local/bin"
        ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    )
    assert parsed["EnvironmentVariables"]["PATH"] == expected


@pytest.mark.parametrize(
    "argv0,qmd_path,node_path,expected",
    [
        pytest.param(
            "/home/testuser/.local/bin/lexicon",
            None,
            None,
            "/home/testuser/.local/bin"
            ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            id="missing-tools",
        ),
        pytest.param(
            "/opt/python/bin/python",
            None,
            None,
            "/opt/python/bin:/home/testuser/.local/bin"
            ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            id="python-fallback",
        ),
        pytest.param(
            "/usr/local/bin/lexicon",
            "/usr/local/bin/qmd",
            "/opt/homebrew/bin/node",
            "/usr/local/bin:/opt/homebrew/bin"
            ":/home/testuser/.local/bin:/usr/bin:/bin",
            id="duplicates",
        ),
        pytest.param(
            "lexicon",
            None,
            None,
            "/home/testuser/.local/bin"
            ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            id="empty-lexicon-dir",
        ),
    ],
)
def test_timer_path_resolution(monkeypatch, argv0, qmd_path, node_path, expected):
    def fake_which(name: str, *args, **kwargs):
        if name == "qmd":
            return qmd_path
        if name == "node":
            return node_path
        return None

    monkeypatch.setattr(shutil, "which", fake_which)
    argv = [argv0, "--root", "/vault", "sync"]
    assert timer_path(Path("/home/testuser"), argv) == expected


def test_timer_path_fallback_uses_sys_executable(monkeypatch):
    monkeypatch.setattr(sys, "executable", "/opt/python/bin/python")
    monkeypatch.setattr(shutil, "which", lambda *args, **kwargs: None)
    expected = (
        "/opt/python/bin:/home/testuser/.local/bin"
        ":/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    )
    assert timer_path(Path("/home/testuser")) == expected


def test_launchd_dry_run_human_output_shows_path(timer_env, capsys):
    code = main(
        ["--root", str(timer_env["root"]), "sync", "install-timer",
         "--platform", "launchd", "--dry-run"]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "EnvironmentVariables" in out
    assert "<key>PATH</key>" in out


def test_systemd_reinstall_no_enable_is_idempotent(timer_env, capsys):
    first, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "systemd", "--no-enable",
        capsys=capsys,
    )
    assert code == 0
    before = {path: Path(path).read_bytes() for path in first["files"]}
    second, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "systemd", "--no-enable",
        capsys=capsys,
    )
    assert code == 0
    assert second["files"] == first["files"]
    for path in second["files"]:
        assert Path(path).read_bytes() == before[path]


def test_launchd_reinstall_no_enable_is_idempotent(timer_env, capsys):
    first, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "launchd", "--no-enable",
        capsys=capsys,
    )
    assert code == 0
    (plist,) = first["files"]
    before = Path(plist).read_bytes()
    second, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "launchd", "--no-enable",
        capsys=capsys,
    )
    assert code == 0
    assert second["files"] == first["files"]
    assert Path(plist).read_bytes() == before


def test_launchd_reinstall_enabled_bootouts_before_bootstrap(
    timer_env, capsys, monkeypatch
):
    calls: list = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "bootout":
            return subprocess.CompletedProcess(
                argv, 3, stdout="", stderr="No such process"
            )
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    result, code = run_timer(
        timer_env["root"], "install-timer", "--platform", "launchd",
        capsys=capsys,
    )
    assert code == 0
    assert result["ok"] is True
    assert result["enabled"] is True
    (plist,) = result["files"]
    assert calls == [
        ["launchctl", "bootout", f"gui/{os.getuid()}", plist],
        ["launchctl", "bootstrap", f"gui/{os.getuid()}", plist],
    ]
