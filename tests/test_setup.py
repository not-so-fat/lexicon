"""``lexicon setup``: prereqs, QMD pin, vault, index, timer, Obsidian Git."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lexicon import obsidian_git
from lexicon import setup as setup_mod
from lexicon.cli import main
from lexicon.commands.init import init_vault
from lexicon.qmd_pin import QMD_VERSION

FAKE_QMD = Path(__file__).parent / "fixtures" / "fake_qmd.py"


@pytest.fixture
def setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Isolated HOME/XDG dirs, temp PATH, hermetic git identity."""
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
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    for name in ("FAKE_QMD_LOG", "FAKE_QMD_CANNED", "FAKE_QMD_FAIL", "FAKE_QMD_VERSION"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Setup Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "setup@test.invalid")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Setup Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "setup@test.invalid")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    orig_path = os.environ.get("PATH", "")
    monkeypatch.setenv(
        "PATH", f"{fake_bin}{os.pathsep}{home}/.local/bin{os.pathsep}{orig_path}"
    )
    monkeypatch.chdir(work)
    return {
        "home": home, "config": config, "cache": cache, "work": work,
        "bin": fake_bin, "tmp": tmp_path,
    }


def _write_exe(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _fake_node(version: str = "v22.14.0") -> str:
    return (
        "#!/usr/bin/env python3\nimport sys\n"
        f"print({version!r})\n"
    )


def _fake_npm_simple() -> str:
    return (
        "#!/usr/bin/env python3\nimport sys\n"
        "if '--version' in sys.argv or '-v' in sys.argv:\n"
        "    print('10.8.0')\n"
        "else:\n"
        "    print('fake-npm ok')\n"
    )


def _fake_npm_recording() -> str:
    return (
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "log = os.environ.get('FAKE_NPM_LOG')\n"
        "if log:\n"
        "    Path(log).parent.mkdir(parents=True, exist_ok=True)\n"
        "    with open(log, 'a', encoding='utf-8') as fh:\n"
        "        fh.write(json.dumps(sys.argv) + '\\n')\n"
        "if '--version' in sys.argv or '-v' in sys.argv:\n"
        "    print('10.8.0')\n"
        "    sys.exit(0)\n"
        "args = sys.argv[1:]\n"
        "if len(args) >= 5 and args[0] == 'install' and args[1] == '-g' and args[2] == '--prefix':\n"
        "    prefix = Path(args[3])\n"
        "    pkg = args[4]\n"
        "    if pkg == '@tobilu/qmd@" + QMD_VERSION + "':\n"
        "        target = prefix / 'bin' / 'qmd'\n"
        "        target.parent.mkdir(parents=True, exist_ok=True)\n"
        "        target.write_text(\n"
        "            '#!/usr/bin/env python3\\nimport os, sys\\n'\n"
        "            'from pathlib import Path\\n'\n"
        "            'if \"--version\" in sys.argv:\\n'\n"
        "            '    print(\"qmd " + QMD_VERSION + " (fake)\")\\n'\n"
        "            'elif len(sys.argv) > 1 and sys.argv[1] == \"update\":\\n'\n"
        "            '    cache = os.environ.get(\"XDG_CACHE_HOME\", \"\")\\n'\n"
        "            '    t = Path(cache) / \"qmd\" / \"index.sqlite\"\\n'\n"
        "            '    t.parent.mkdir(parents=True, exist_ok=True)\\n'\n"
        "            '    t.touch(exist_ok=True)\\n'\n"
        "            'else:\\n'\n"
        "            '    print(\"fake-qmd\")\\n',\n"
        "            encoding='utf-8')\n"
        "        target.chmod(0o755)\n"
        "        sys.exit(0)\n"
        "print('fake-npm: unexpected argv', file=sys.stderr)\n"
        "sys.exit(1)\n"
    )


def _fake_qmd_version(version: str) -> str:
    return (
        "#!/usr/bin/env python3\nimport sys\n"
        f"print({version!r})\n"
    )


def _fake_systemctl() -> str:
    return "#!/bin/sh\nexit 0\n"


def _install_basics(env: dict, node_version: str = "v22.14.0") -> None:
    _write_exe(env["bin"] / "node", _fake_node(node_version))
    _write_exe(env["bin"] / "npm", _fake_npm_simple())
    _write_exe(env["bin"] / "systemctl", _fake_systemctl())


def _use_fake_qmd_env(env: dict, monkeypatch, version: str = QMD_VERSION) -> None:
    os.chmod(FAKE_QMD, 0o755)
    monkeypatch.setenv("LEXICON_QMD_BIN", str(FAKE_QMD))
    monkeypatch.setenv("FAKE_QMD_VERSION", version)
    monkeypatch.setenv("FAKE_QMD_CANNED", str(env["tmp"] / "canned.json"))
    monkeypatch.setenv("FAKE_QMD_LOG", str(env["tmp"] / "qmd.log"))


def _run_setup_json(*args: str, capsys) -> tuple[dict, int]:
    code = main(["--json", "setup", *args])
    return json.loads(capsys.readouterr().out), code


def _step(result: dict, name: str) -> dict:
    for step in result["steps"]:
        if step["name"] == name:
            return step
    raise AssertionError(f"missing step {name}: {result['steps']}")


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


def _git(args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], capture_output=True, text=True, cwd=str(cwd) if cwd else None,
        check=True,
    )


def _init_bare(bare: Path) -> None:
    try:
        _git(["init", "--bare", "-b", "main", str(bare)])
    except subprocess.CalledProcessError:
        _git(["init", "--bare", str(bare)])
        subprocess.run(
            ["git", "--git-dir", str(bare), "symbolic-ref", "HEAD", "refs/heads/main"],
            capture_output=True, text=True, check=True,
        )


def _make_bare(env: dict, name: str = "bare.git", vault_id: str = "setup-vault") -> tuple[Path, Path]:
    src = env["tmp"] / f"src-{vault_id}"
    init_vault(src, vault_id)
    _git(["init", "-b", "main"], cwd=src)
    _git(["add", "-A"], cwd=src)
    _git(["commit", "-m", "init"], cwd=src)
    bare = env["tmp"] / name
    _init_bare(bare)
    _git(["remote", "add", "origin", str(bare)], cwd=src)
    _git(["push", "-u", "origin", "main"], cwd=src)
    return bare, src


# Prereqs


def test_prereqs_node20_fails_with_linux_fix_and_no_writes(setup_env, capsys):
    env = setup_env
    _install_basics(env, node_version="v20.11.0")
    before_home = _tree(env["home"])
    before_config = _tree(env["config"])
    before_cache = _tree(env["cache"])

    result, code = _run_setup_json(capsys=capsys)

    assert code == 1
    assert result["ok"] is False
    step = _step(result, "prereqs")
    assert step["status"] == "fail"
    assert "node v20.11.0" in step["detail"]
    assert "setup_22.x" in step["fix"]
    assert "nodejs" in step["fix"]
    assert _tree(env["home"]) == before_home
    assert _tree(env["config"]) == before_config
    assert _tree(env["cache"]) == before_cache


def test_prereqs_no_git_fails_with_fix_and_no_writes(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    real_which = shutil.which

    def fake_which(name: str, *args, **kwargs):
        if name == "git":
            return None
        return real_which(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", fake_which)
    before_home = _tree(env["home"])

    result, code = _run_setup_json(capsys=capsys)

    assert code == 1
    step = _step(result, "prereqs")
    assert step["status"] == "fail"
    assert "git not found" in step["detail"]
    assert "sudo apt-get install -y git" in step["fix"]
    assert _tree(env["home"]) == before_home


def test_prereqs_python_old_injected_fails_with_fix_and_no_writes(setup_env):
    env = setup_env
    _install_basics(env)
    before_home = _tree(env["home"])

    result = setup_mod.run_setup(python_version=(3, 10, 4))

    assert result["ok"] is False
    step = _step(result, "prereqs")
    assert step["status"] == "fail"
    assert "python 3.10.4" in step["detail"]
    assert "python3.11" in step["fix"]
    assert _tree(env["home"]) == before_home


def test_prereqs_macos_fixes(setup_env, monkeypatch):
    env = setup_env
    _install_basics(env, node_version="v20.11.0")
    real_which = shutil.which
    monkeypatch.setattr(
        shutil, "which",
        lambda name, *a, **k: None if name == "git" else real_which(name, *a, **k),
    )
    step = setup_mod.check_prereqs(python_version=(3, 11, 0), platform="darwin")
    assert step["status"] == "fail"
    assert "brew install node@22" in step["fix"]
    assert "brew install git" in step["fix"]
    assert "xcode-select --install" in step["fix"]


def test_prereqs_ok(setup_env):
    _install_basics(setup_env)
    step = setup_mod.check_prereqs()
    assert step["status"] == "ok"
    assert "python" in step["detail"]
    assert "node v22" in step["detail"]


# QMD


def test_qmd_skipped_when_pin_reports(setup_env, monkeypatch):
    _install_basics(setup_env)
    _use_fake_qmd_env(setup_env, monkeypatch, version=f"qmd {QMD_VERSION} (aa247d0)")
    step = setup_mod.check_qmd()
    assert step["status"] == "skipped"
    assert QMD_VERSION in step["detail"]


def test_qmd_installs_once_then_skips(setup_env, capsys, monkeypatch):
    env = setup_env
    _write_exe(env["bin"] / "node", _fake_node("v22.14.0"))
    _write_exe(env["bin"] / "npm", _fake_npm_recording())
    _write_exe(env["bin"] / "systemctl", _fake_systemctl())
    npm_log = env["tmp"] / "npm.log"
    monkeypatch.setenv("FAKE_NPM_LOG", str(npm_log))
    bare, _ = _make_bare(env)
    target = env["tmp"] / "clone"

    first, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(first, "qmd")["status"] == "changed"
    assert (env["home"] / ".local" / "bin" / "qmd").is_file()
    calls = [
        json.loads(line) for line in npm_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    installs = [argv for argv in calls if "install" in argv]
    assert len(installs) == 1
    assert installs[0][1:] == [
        "install", "-g", "--prefix", f"{env['home']}/.local",
        f"@tobilu/qmd@{QMD_VERSION}",
    ]

    second, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "qmd")["status"] in ("skipped", "ok")
    calls_after = [
        json.loads(line) for line in npm_log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [argv for argv in calls_after if "install" in argv] == installs


def _strip_qmd_dirs_from_path(env: dict, monkeypatch) -> None:
    """Leave no ``qmd`` on PATH, including ``~/.local/bin``.

    Simulates a machine where ``~/.local/bin`` is not yet on PATH and
    keeps the test hermetic on boxes with a system-wide ``qmd`` (which
    would otherwise shadow the fixture through the real PATH).
    """
    kept: list[str] = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if entry == f"{env['home']}/.local/bin":
            continue
        if entry and (Path(entry) / "qmd").exists():
            continue
        kept.append(entry)
    monkeypatch.setenv("PATH", os.pathsep.join(kept))


def test_resolve_qmd_bin_falls_back_to_user_install(setup_env, monkeypatch):
    from lexicon.errors import LexiconError
    from lexicon.index import resolve_qmd_bin
    from lexicon.vault import Vault

    env = setup_env
    local = env["tmp"] / "fallback-vault"
    init_vault(local, "fallback-vault")
    vault = Vault(local)
    monkeypatch.setattr(shutil, "which", lambda *args, **kwargs: None)
    with pytest.raises(LexiconError) as excinfo:
        resolve_qmd_bin(vault)
    assert excinfo.value.code == "qmd_unavailable"

    planted = env["home"] / ".local" / "bin" / "qmd"
    planted.write_text("#!/bin/sh\necho qmd\n", encoding="utf-8")
    assert resolve_qmd_bin(vault) == str(planted)


def test_fresh_qmd_install_works_without_local_bin_on_path(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _write_exe(env["bin"] / "node", _fake_node("v22.14.0"))
    _write_exe(env["bin"] / "npm", _fake_npm_recording())
    _write_exe(env["bin"] / "systemctl", _fake_systemctl())
    _strip_qmd_dirs_from_path(env, monkeypatch)
    assert shutil.which("qmd") is None
    bare, _ = _make_bare(env)
    target = env["tmp"] / "clone"

    first, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target), capsys=capsys,
    )
    assert code == 0
    assert _step(first, "qmd")["status"] == "changed"
    assert _step(first, "index")["status"] == "changed"
    assert _step(first, "timer")["status"] == "changed"
    head_before = _git(["rev-parse", "HEAD"], cwd=target).stdout.strip()

    second, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target), capsys=capsys,
    )
    assert code == 0
    assert [step["status"] for step in second["steps"]].count("changed") == 0
    assert _git(["rev-parse", "HEAD"], cwd=target).stdout.strip() == head_before
    assert _git(["status", "--porcelain"], cwd=target).stdout == ""


def test_qmd_wrong_version_installs_and_warns_shadow(setup_env, monkeypatch):
    env = setup_env
    _write_exe(env["bin"] / "node", _fake_node("v22.14.0"))
    _write_exe(env["bin"] / "npm", _fake_npm_recording())
    _write_exe(env["bin"] / "qmd", _fake_qmd_version("qmd 2.8.0 (old)"))
    npm_log = env["tmp"] / "npm.log"
    monkeypatch.setenv("FAKE_NPM_LOG", str(npm_log))

    step = setup_mod.check_qmd()
    assert step["status"] == "warn"
    assert "shadows" in step["detail"]
    assert str(env["bin"] / "qmd") in step["detail"]

    again = setup_mod.check_qmd()
    assert again["status"] == "warn"
    installs = [
        json.loads(line) for line in npm_log.read_text(encoding="utf-8").splitlines()
        if "install" in line
    ]
    assert len(installs) == 1


# Vault


def test_vault_clone_missing_and_empty(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare, _ = _make_bare(env)

    missing = env["tmp"] / "clone-missing"
    result, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(missing),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "vault")["status"] == "changed"
    assert (missing / ".lexicon.toml").is_file()

    empty = env["tmp"] / "clone-empty"
    empty.mkdir()
    result, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(empty),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "vault")["status"] == "changed"
    assert (empty / ".lexicon.toml").is_file()


def test_vault_adopt_existing_without_git_operations(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare, _ = _make_bare(env)
    target = env["tmp"] / "clone"
    first, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0

    calls: list = []
    real_run = subprocess.run

    def recording_run(argv, *args, **kwargs):
        calls.append(argv)
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording_run)
    second, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "vault")["status"] == "skipped"
    git_calls = [
        argv for argv in calls
        if argv and Path(str(argv[0])).name == "git"
    ]
    # Adopt performs no mutating git operations (clone/fetch/checkout);
    # only the read-only effective-origin lookup is allowed.
    for argv in git_calls:
        assert list(argv) == [
            "git", "-C", str(target),
            "config", "--get", "remote.origin.url",
        ]


def test_vault_fail_without_marker(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare, _ = _make_bare(env)
    plain = env["tmp"] / "plain"
    plain.mkdir()
    (plain / "note.md").write_text("# hi\n", encoding="utf-8")

    result, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(plain), capsys=capsys,
    )
    assert code == 1
    step = _step(result, "vault")
    assert step["status"] == "fail"
    assert f"lexicon init {plain}" in step["detail"]
    assert f"lexicon init {plain}" in step["fix"]


def test_vault_origin_differs_warns_and_keeps_clone(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare_one, _ = _make_bare(env, name="one.git", vault_id="origin-vault")
    bare_two, _ = _make_bare(env, name="two.git", vault_id="other-vault")
    target = env["tmp"] / "clone"
    first, code = _run_setup_json(
        "--vault", f"file://{bare_one}", "--path", str(target),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    before = _git(["rev-parse", "HEAD"], cwd=target).stdout.strip()

    result, code = _run_setup_json(
        "--vault", f"file://{bare_two}", "--path", str(target),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    step = _step(result, "vault")
    assert step["status"] == "warn"
    assert "differs" in step["detail"]
    assert _git(["rev-parse", "HEAD"], cwd=target).stdout.strip() == before
    assert "one.git" in (target / ".git" / "config").read_text(encoding="utf-8")


def test_vault_neither_fails_with_usage(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    result, code = _run_setup_json("--no-index", "--no-timer", capsys=capsys)
    assert code == 1
    step = _step(result, "vault")
    assert step["status"] == "fail"
    assert "lexicon setup --vault" in step["detail"]


# Default vault, index, timer


def test_setup_records_default_and_resolves_from_unrelated_cwd(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    (env["tmp"] / "canned.json").write_text("{}", encoding="utf-8")
    bare, _ = _make_bare(env)
    target = env["tmp"] / "clone"

    result, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target), capsys=capsys,
    )
    assert code == 0
    assert _step(result, "default_vault")["status"] == "changed"
    assert _step(result, "index")["status"] == "changed"
    assert _step(result, "timer")["status"] == "changed"
    config_file = env["config"] / "lexicon" / "config.toml"
    assert config_file.is_file()
    assert f'default_root = "{target}"' in config_file.read_text(encoding="utf-8")
    assert (env["cache"] / "lexicon" / "setup-vault" / "qmd" / "index.sqlite").is_file()

    elsewhere = env["tmp"] / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("LEXICON_ROOT", raising=False)
    assert main(["--json", "info"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["root"] == str(target)
    assert payload["vault_id"] == "setup-vault"
    assert main(["--json", "search", "nothing-here"]) == 0
    searched = json.loads(capsys.readouterr().out)
    assert searched["ok"] is True


def test_setup_path_flag_adopts_and_root_flag_adopts(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "local-vault"
    init_vault(local, "local-vault")

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "vault")["status"] == "skipped"

    code = main(["--root", str(local), "--json", "setup", "--no-index", "--no-timer"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert _step(payload, "vault")["status"] == "skipped"


# Obsidian Git


def _seed_obsidian(root: Path) -> Path:
    data = root / ".obsidian" / "plugins" / "obsidian-git" / "data.json"
    data.parent.mkdir(parents=True, exist_ok=True)
    data.write_text(
        json.dumps(
            {
                "autoSaveInterval": 30,
                "autoPullInterval": 1,
                "autoPullOnBoot": True,
                "unrelated": "keep-me",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return data


def test_obsidian_git_warn_then_fix(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "obs-vault"
    init_vault(local, "obs-vault")
    data = _seed_obsidian(local)
    original = data.read_bytes()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    step = _step(result, "obsidian_git")
    assert step["status"] == "warn"
    assert "autoSaveInterval" in step["detail"]
    assert "30" in step["detail"]
    assert step["fix"] == "lexicon setup --fix-obsidian-git"
    assert data.read_bytes() == original

    info = obsidian_git.inspect(local)
    assert info["present"] is True
    assert info["all_off"] is False
    assert info["enabled"] == {
        "autoSaveInterval": 30, "autoPullInterval": 1, "autoPullOnBoot": True,
    }

    fixed, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--fix-obsidian-git", capsys=capsys,
    )
    assert code == 0
    assert _step(fixed, "obsidian_git")["status"] == "changed"
    after = json.loads(data.read_text(encoding="utf-8"))
    assert after["autoSaveInterval"] == 0
    assert after["autoPullInterval"] == 0
    assert after["autoPullOnBoot"] is False
    assert after["unrelated"] == "keep-me"
    backup = Path(f"{data}{obsidian_git.BACKUP_SUFFIX}")
    assert backup.read_bytes() == original
    # Indentation style preserved (2 spaces).
    assert '\n  "autoSaveInterval"' in data.read_text(encoding="utf-8")


def test_obsidian_git_skipped_and_ok(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "plain-vault"
    init_vault(local, "plain-vault")

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "obsidian_git")["status"] == "skipped"

    data = local / ".obsidian" / "plugins" / "obsidian-git" / "data.json"
    data.parent.mkdir(parents=True, exist_ok=True)
    data.write_text(
        json.dumps({"autoSaveInterval": 0, "autoPullOnBoot": False}),
        encoding="utf-8",
    )
    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "obsidian_git")["status"] == "ok"


# PATH, idempotency, dry-run, render


def test_path_warns_when_lexicon_dir_missing():
    step = setup_mod.check_path(
        lexicon_exe="/home/testuser/.local/bin/lexicon",
        path_env="/usr/bin:/bin",
    )
    assert step["status"] == "warn"
    assert ".local/bin" in step["detail"]
    assert "uv tool update-shell" in step["fix"]
    assert 'export PATH="' in step["fix"]

    ok = setup_mod.check_path(
        lexicon_exe="/home/testuser/.local/bin/lexicon",
        path_env="/home/testuser/.local/bin:/usr/bin:/bin",
    )
    assert ok["status"] == "ok"


def test_path_prefers_invoked_executable_over_path_copy(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["/opt/lexicon/bin/lexicon"])
    real_which = shutil.which
    monkeypatch.setattr(
        shutil, "which",
        lambda name, *a, **k: (
            "/usr/bin/lexicon" if name == "lexicon"
            else real_which(name, *a, **k)
        ),
    )
    step = setup_mod.check_path(path_env="/usr/bin:/bin")
    assert step["status"] == "warn"
    assert "/opt/lexicon/bin" in step["detail"]


def test_second_run_is_noop(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    (env["tmp"] / "canned.json").write_text("{}", encoding="utf-8")
    bare, _ = _make_bare(env)
    target = env["tmp"] / "clone"

    first, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target), capsys=capsys,
    )
    assert code == 0
    assert any(step["status"] == "changed" for step in first["steps"])
    service = env["home"] / ".config/systemd/user/lexicon-sync-setup-vault.service"
    timer = env["home"] / ".config/systemd/user/lexicon-sync-setup-vault.timer"
    assert service.is_file() and timer.is_file()
    before = {path: path.read_bytes() for path in (service, timer)}
    head_before = _git(["rev-parse", "HEAD"], cwd=target).stdout.strip()
    status_before = _git(["status", "--porcelain"], cwd=target).stdout

    second, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target), capsys=capsys,
    )
    assert code == 0
    assert [step["status"] for step in second["steps"]].count("changed") == 0
    for path, content in before.items():
        assert path.read_bytes() == content
    assert _git(["rev-parse", "HEAD"], cwd=target).stdout.strip() == head_before
    assert _git(["status", "--porcelain"], cwd=target).stdout == status_before == ""


def test_dry_run_performs_no_writes(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "dry-vault"
    init_vault(local, "dry-vault")
    before_home = _tree(env["home"])
    before_config = _tree(env["config"])
    before_cache = _tree(env["cache"])
    before_vault = _tree(local)

    result, code = _run_setup_json(
        "--path", str(local), "--dry-run", capsys=capsys,
    )
    assert code == 0
    assert result["dry_run"] is True
    assert _tree(env["home"]) == before_home
    assert _tree(env["config"]) == before_config
    assert _tree(env["cache"]) == before_cache
    assert _tree(local) == before_vault


def test_dry_run_does_not_clone_or_call_npm(setup_env, capsys, monkeypatch):
    env = setup_env
    _write_exe(env["bin"] / "node", _fake_node("v22.14.0"))
    _write_exe(env["bin"] / "npm", _fake_npm_recording())
    _write_exe(env["bin"] / "systemctl", _fake_systemctl())
    npm_log = env["tmp"] / "npm.log"
    monkeypatch.setenv("FAKE_NPM_LOG", str(npm_log))
    bare, _ = _make_bare(env)
    target = env["tmp"] / "would-clone"

    result, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target),
        "--dry-run", capsys=capsys,
    )
    assert code == 0
    assert not target.exists()
    assert not (env["home"] / ".local" / "bin" / "qmd").exists()
    if npm_log.exists():
        assert "install" not in npm_log.read_text(encoding="utf-8")


def test_clone_dry_run_reports_all_planned_steps(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare, _ = _make_bare(env)
    target = env["tmp"] / "would-clone"
    before_home = _tree(env["home"])
    before_config = _tree(env["config"])
    before_cache = _tree(env["cache"])

    result, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target),
        "--dry-run", capsys=capsys,
    )
    assert code == 0
    assert result["dry_run"] is True
    assert [step["name"] for step in result["steps"]] == [
        "prereqs", "qmd", "vault", "default_vault",
        "index", "timer", "obsidian_git", "deny_rules", "path",
    ]
    assert _step(result, "vault")["status"] == "changed"
    assert "would clone" in _step(result, "vault")["detail"]
    assert _step(result, "default_vault")["status"] == "changed"
    assert _step(result, "index")["status"] == "changed"
    assert _step(result, "timer")["status"] == "changed"
    assert _step(result, "obsidian_git")["status"] == "skipped"
    assert result["root"] == str(target)
    assert result["vault_id"] is None
    assert not target.exists()
    assert _tree(env["home"]) == before_home
    assert _tree(env["config"]) == before_config
    assert _tree(env["cache"]) == before_cache


def test_clone_dry_run_respects_skip_flags(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare, _ = _make_bare(env)
    target = env["tmp"] / "would-clone"

    result, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(target),
        "--dry-run", "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "index")["status"] == "skipped"
    assert _step(result, "timer")["status"] == "skipped"


def test_human_render_lists_steps_vault_and_next(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "render-vault"
    init_vault(local, "render-vault")

    code = main(["setup", "--path", str(local), "--no-index", "--no-timer"])
    assert code == 0
    out = capsys.readouterr().out
    for name in ("prereqs", "qmd", "vault", "default_vault", "timer", "obsidian_git", "deny_rules", "path"):
        assert name in out
    assert f"vault: {local}" in out
    assert "vault_id: render-vault" in out
    assert "lexicon doctor" in out
    assert 'lexicon search "..."' in out
    assert "claude mcp add lexicon" in out
    assert "--scope user" in out
    assert 'lexicon setup --agent claude --path' in out


def test_qmd_pin_constant_matches_hint():
    from lexicon.index import QMD_INSTALL_HINT

    assert QMD_VERSION == "2.9.0"
    assert QMD_VERSION in QMD_INSTALL_HINT
    assert "@tobilu/qmd@2.9.0" in QMD_INSTALL_HINT


# Marker qmd_bin override (effective binary after vault resolution)


def _fake_qmd_full(version_str: str) -> str:
    return (
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "from pathlib import Path\n"
        f"VERSION = {version_str!r}\n"
        "if '--version' in sys.argv:\n"
        "    print(VERSION)\n"
        "elif len(sys.argv) > 1 and sys.argv[1] == 'update':\n"
        "    cache = os.environ.get('XDG_CACHE_HOME', '')\n"
        "    t = Path(cache) / 'qmd' / 'index.sqlite'\n"
        "    t.parent.mkdir(parents=True, exist_ok=True)\n"
        "    t.touch(exist_ok=True)\n"
        "else:\n"
        "    print('fake-qmd')\n"
    )


def _vault_with_marker_qmd_bin(vault_dir: Path, vault_id: str, qmd_bin: str) -> Path:
    init_vault(vault_dir, vault_id)
    marker = vault_dir / ".lexicon.toml"
    with marker.open("a", encoding="utf-8") as fh:
        fh.write(f'\n[search]\nqmd_bin = "{qmd_bin}"\n')
    return marker


def test_marker_qmd_bin_mismatch_fails_with_no_index(setup_env, capsys):
    env = setup_env
    _install_basics(env)
    _write_exe(env["bin"] / "qmd", _fake_qmd_full(f"qmd {QMD_VERSION} (aa247d0)"))
    old_qmd = _write_exe(env["tmp"] / "qmd28", _fake_qmd_full("qmd 2.8.0 (old)"))
    local = env["tmp"] / "marker-vault"
    marker = _vault_with_marker_qmd_bin(local, "marker-vault", str(old_qmd))
    before_marker = marker.read_bytes()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 1
    assert result["ok"] is False
    step = _step(result, "qmd")
    assert step["status"] == "fail"
    assert "qmd_bin" in step["detail"]
    assert "2.8.0" in step["detail"]
    assert QMD_VERSION in step["detail"]
    assert ".lexicon.toml" in step["fix"]
    assert marker.read_bytes() == before_marker


def test_marker_qmd_bin_mismatch_skips_index_build(setup_env, capsys):
    env = setup_env
    _install_basics(env)
    _write_exe(env["bin"] / "qmd", _fake_qmd_full(f"qmd {QMD_VERSION} (aa247d0)"))
    old_qmd = _write_exe(env["tmp"] / "qmd28", _fake_qmd_full("qmd 2.8.0 (old)"))
    local = env["tmp"] / "marker-vault"
    marker = _vault_with_marker_qmd_bin(local, "marker-vault", str(old_qmd))
    before_marker = marker.read_bytes()
    db = env["cache"] / "lexicon" / "marker-vault" / "qmd" / "index.sqlite"
    assert not db.exists()

    result, code = _run_setup_json(
        "--path", str(local), "--no-timer", capsys=capsys,
    )
    assert code == 1
    assert _step(result, "qmd")["status"] == "fail"
    index_step = _step(result, "index")
    assert index_step["status"] == "skipped"
    assert "QMD mismatch" in index_step["detail"]
    assert not db.exists()
    assert marker.read_bytes() == before_marker


def test_marker_qmd_bin_matching_pin_succeeds(setup_env, capsys):
    env = setup_env
    _install_basics(env)
    pinned = _write_exe(
        env["bin"] / "qmd", _fake_qmd_full(f"qmd {QMD_VERSION} (aa247d0)")
    )
    local = env["tmp"] / "marker-ok"
    _vault_with_marker_qmd_bin(local, "marker-ok", str(pinned))

    result, code = _run_setup_json(
        "--path", str(local), "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "qmd")["status"] in ("skipped", "ok")
    assert _step(result, "index")["status"] == "changed"
    assert (env["cache"] / "lexicon" / "marker-ok" / "qmd" / "index.sqlite").is_file()


def test_marker_qmd_bin_missing_fails(setup_env, capsys):
    env = setup_env
    _install_basics(env)
    _write_exe(env["bin"] / "qmd", _fake_qmd_full(f"qmd {QMD_VERSION} (aa247d0)"))
    local = env["tmp"] / "marker-missing"
    missing = str(env["tmp"] / "no-such-qmd")
    _vault_with_marker_qmd_bin(local, "marker-missing", missing)

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 1
    step = _step(result, "qmd")
    assert step["status"] == "fail"
    assert "not found" in step["detail"]
    assert ".lexicon.toml" in step["fix"]


def test_marker_mismatch_dry_run_reports_fail_without_writes(
    setup_env, capsys
):
    env = setup_env
    _install_basics(env)
    _write_exe(env["bin"] / "qmd", _fake_qmd_full(f"qmd {QMD_VERSION} (aa247d0)"))
    old_qmd = _write_exe(env["tmp"] / "qmd28", _fake_qmd_full("qmd 2.8.0 (old)"))
    local = env["tmp"] / "marker-dry"
    _vault_with_marker_qmd_bin(local, "marker-dry", str(old_qmd))
    before_home = _tree(env["home"])
    before_config = _tree(env["config"])
    before_cache = _tree(env["cache"])
    before_vault = _tree(local)

    result, code = _run_setup_json(
        "--path", str(local), "--dry-run", capsys=capsys,
    )
    assert code == 1
    assert result["dry_run"] is True
    assert _step(result, "qmd")["status"] == "fail"
    assert _tree(env["home"]) == before_home
    assert _tree(env["config"]) == before_config
    assert _tree(env["cache"]) == before_cache
    assert _tree(local) == before_vault


def test_env_qmd_bin_overrides_wrong_marker(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch, version=f"qmd {QMD_VERSION} (aa247d0)")
    old_qmd = _write_exe(env["tmp"] / "qmd28", _fake_qmd_full("qmd 2.8.0 (old)"))
    local = env["tmp"] / "env-wins"
    _vault_with_marker_qmd_bin(local, "env-wins", str(old_qmd))

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "qmd")["status"] == "skipped"


# LEXICON_QMD_BIN override must be pinned (effective binary has top precedence)


def _plant_local_pinned_qmd(env: dict) -> Path:
    target = env["home"] / ".local" / "bin" / "qmd"
    target.parent.mkdir(parents=True, exist_ok=True)
    _write_exe(target, _fake_qmd_full(f"qmd {QMD_VERSION} (aa247d0)"))
    return target


def test_env_qmd_bin_non_pinned_fails_with_no_index(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _write_exe(env["bin"] / "node", _fake_node("v22.14.0"))
    _write_exe(env["bin"] / "npm", _fake_npm_recording())
    _write_exe(env["bin"] / "systemctl", _fake_systemctl())
    npm_log = env["tmp"] / "npm.log"
    monkeypatch.setenv("FAKE_NPM_LOG", str(npm_log))
    _plant_local_pinned_qmd(env)
    old_qmd = _write_exe(env["tmp"] / "qmd28", _fake_qmd_full("qmd 2.8.0 (old)"))
    monkeypatch.setenv("LEXICON_QMD_BIN", str(old_qmd))
    local = env["tmp"] / "env-old"
    init_vault(local, "env-old")
    before_marker = (local / ".lexicon.toml").read_bytes()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 1
    assert result["ok"] is False
    step = _step(result, "qmd")
    assert step["status"] == "fail"
    assert "LEXICON_QMD_BIN" in step["detail"]
    assert "2.8.0" in step["detail"]
    assert QMD_VERSION in step["detail"]
    assert "unset LEXICON_QMD_BIN" in step["fix"]
    # No npm install: the override is authoritative, another binary
    # would not be effective.
    if npm_log.exists():
        assert "install" not in npm_log.read_text(encoding="utf-8")
    assert (local / ".lexicon.toml").read_bytes() == before_marker


def test_env_qmd_bin_non_pinned_skips_index_build(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _plant_local_pinned_qmd(env)
    old_qmd = _write_exe(env["tmp"] / "qmd28", _fake_qmd_full("qmd 2.8.0 (old)"))
    monkeypatch.setenv("LEXICON_QMD_BIN", str(old_qmd))
    local = env["tmp"] / "env-old-index"
    init_vault(local, "env-old-index")
    db = env["cache"] / "lexicon" / "env-old-index" / "qmd" / "index.sqlite"
    assert not db.exists()

    result, code = _run_setup_json(
        "--path", str(local), "--no-timer", capsys=capsys,
    )
    assert code == 1
    assert _step(result, "qmd")["status"] == "fail"
    index_step = _step(result, "index")
    assert index_step["status"] == "skipped"
    assert "QMD mismatch" in index_step["detail"]
    assert not db.exists()


def test_env_qmd_bin_invalid_path_fails_without_npm(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _write_exe(env["bin"] / "node", _fake_node("v22.14.0"))
    _write_exe(env["bin"] / "npm", _fake_npm_recording())
    _write_exe(env["bin"] / "systemctl", _fake_systemctl())
    npm_log = env["tmp"] / "npm.log"
    monkeypatch.setenv("FAKE_NPM_LOG", str(npm_log))
    missing = str(env["tmp"] / "no-such-qmd")
    monkeypatch.setenv("LEXICON_QMD_BIN", missing)
    local = env["tmp"] / "env-missing"
    init_vault(local, "env-missing")

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 1
    step = _step(result, "qmd")
    assert step["status"] == "fail"
    assert "LEXICON_QMD_BIN" in step["detail"]
    assert "not found" in step["detail"]
    assert "unset LEXICON_QMD_BIN" in step["fix"]
    if npm_log.exists():
        assert "install" not in npm_log.read_text(encoding="utf-8")


def test_env_qmd_bin_mismatch_dry_run_reports_fail_without_writes(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _plant_local_pinned_qmd(env)
    old_qmd = _write_exe(env["tmp"] / "qmd28", _fake_qmd_full("qmd 2.8.0 (old)"))
    monkeypatch.setenv("LEXICON_QMD_BIN", str(old_qmd))
    local = env["tmp"] / "env-dry"
    init_vault(local, "env-dry")
    before_home = _tree(env["home"])
    before_config = _tree(env["config"])
    before_cache = _tree(env["cache"])
    before_vault = _tree(local)

    result, code = _run_setup_json(
        "--path", str(local), "--dry-run", capsys=capsys,
    )
    assert code == 1
    assert result["dry_run"] is True
    assert _step(result, "qmd")["status"] == "fail"
    assert _tree(env["home"]) == before_home
    assert _tree(env["config"]) == before_config
    assert _tree(env["cache"]) == before_cache
    assert _tree(local) == before_vault


# Index provenance: a content-fresh index built by an older QMD rebuilds once


def test_index_old_qmd_version_rebuilds_once_then_noop(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    pinned = _write_exe(
        env["bin"] / "qmd", _fake_qmd_full(f"qmd {QMD_VERSION} (aa247d0)")
    )
    assert pinned.is_file()
    local = env["tmp"] / "upgrade-vault"
    init_vault(local, "upgrade-vault")
    state_file = (
        env["cache"] / "lexicon" / "upgrade-vault" / "qmd" / "state.json"
    )

    first, code = _run_setup_json(
        "--path", str(local), "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(first, "index")["status"] == "changed"
    assert state_file.is_file()

    # Simulate an upgrade: content-fresh index whose provenance is old.
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state["qmd_version"] = "qmd 2.8.0 (old)"
    state_file.write_text(json.dumps(state), encoding="utf-8")

    second, code = _run_setup_json(
        "--path", str(local), "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "qmd")["status"] in ("skipped", "ok")
    assert _step(second, "index")["status"] == "changed"
    refreshed = json.loads(state_file.read_text(encoding="utf-8"))
    assert QMD_VERSION in refreshed["qmd_version"]

    third, code = _run_setup_json(
        "--path", str(local), "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert [step["status"] for step in third["steps"]].count("changed") == 0


def test_index_missing_qmd_version_rebuilds(setup_env, capsys):
    env = setup_env
    _install_basics(env)
    _write_exe(
        env["bin"] / "qmd", _fake_qmd_full(f"qmd {QMD_VERSION} (aa247d0)")
    )
    local = env["tmp"] / "noversion-vault"
    init_vault(local, "noversion-vault")
    state_file = (
        env["cache"] / "lexicon" / "noversion-vault" / "qmd" / "state.json"
    )

    first, code = _run_setup_json(
        "--path", str(local), "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(first, "index")["status"] == "changed"

    state = json.loads(state_file.read_text(encoding="utf-8"))
    del state["qmd_version"]
    state_file.write_text(json.dumps(state), encoding="utf-8")

    second, code = _run_setup_json(
        "--path", str(local), "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "index")["status"] == "changed"
    refreshed = json.loads(state_file.read_text(encoding="utf-8"))
    assert QMD_VERSION in refreshed["qmd_version"]


# Shadowed PATH qmd: pinned local stays effective and idempotent


def test_shadowed_path_qmd_uses_pinned_local_and_stays_fresh(
    setup_env, capsys
):
    from lexicon.index import resolve_qmd_bin
    from lexicon.vault import Vault

    env = setup_env
    _install_basics(env)
    _write_exe(env["bin"] / "qmd", _fake_qmd_full("qmd 2.8.0 (old)"))
    local_bin = _plant_local_pinned_qmd(env)
    local = env["tmp"] / "shadow-vault"
    init_vault(local, "shadow-vault")
    state_file = (
        env["cache"] / "lexicon" / "shadow-vault" / "qmd" / "state.json"
    )

    first, code = _run_setup_json(
        "--path", str(local), "--no-timer", capsys=capsys,
    )
    assert code == 0
    qmd_step = _step(first, "qmd")
    assert qmd_step["status"] == "warn"
    assert "shadows" in qmd_step["detail"]
    assert _step(first, "index")["status"] == "changed"
    recorded = json.loads(state_file.read_text(encoding="utf-8"))
    assert QMD_VERSION in recorded["qmd_version"]
    assert resolve_qmd_bin(Vault(local)) == str(local_bin)

    second, code = _run_setup_json(
        "--path", str(local), "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "qmd")["status"] == "warn"
    assert _step(second, "index")["status"] == "skipped"
    assert [step["status"] for step in second["steps"]].count("changed") == 0
    again = json.loads(state_file.read_text(encoding="utf-8"))
    assert QMD_VERSION in again["qmd_version"]


# --vault adoption requires a git checkout


def test_vault_with_marker_but_no_git_fails(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare, _ = _make_bare(env)
    plain = env["tmp"] / "marker-only"
    init_vault(plain, "marker-only")

    result, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(plain),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 1
    step = _step(result, "vault")
    assert step["status"] == "fail"
    assert "not a git checkout" in step["detail"]
    assert "git clone" in step["fix"]


def test_vault_nested_under_unrelated_checkout_fails(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare, _ = _make_bare(env)
    outer = env["tmp"] / "outer-repo"
    outer.mkdir()
    _git(["init", "-b", "main"], cwd=outer)
    nested = outer / "nested-vault"
    init_vault(nested, "nested-vault")

    result, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(nested),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 1
    step = _step(result, "vault")
    assert step["status"] == "fail"
    assert "not a git checkout" in step["detail"]


def test_vault_linked_worktree_adopts(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare, src = _make_bare(env, vault_id="linked-vault")
    linked = env["tmp"] / "linked"
    try:
        _git(["worktree", "add", "--detach", str(linked)], cwd=src)
    except subprocess.CalledProcessError:
        pytest.skip("git worktree not supported")
    assert (linked / ".git").is_file()
    assert (linked / ".lexicon.toml").is_file()

    result, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(linked),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "vault")["status"] in ("skipped", "warn")


def test_read_git_origin_linked_worktree_resolves_common_config(setup_env):
    env = setup_env
    bare, src = _make_bare(env, vault_id="origin-vault")
    linked = env["tmp"] / "linked-origin"
    try:
        _git(["worktree", "add", "--detach", str(linked)], cwd=src)
    except subprocess.CalledProcessError:
        pytest.skip("git worktree not supported")
    assert (linked / ".git").is_file()
    # Remotes live in the common config, not the per-worktree config.
    assert setup_mod._read_git_origin(linked) == str(bare)


def test_vault_linked_worktree_origin_differs_warns(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare_one, src = _make_bare(env, name="wl-one.git", vault_id="wl-vault")
    bare_two, _ = _make_bare(env, name="wl-two.git", vault_id="wl-other")
    linked = env["tmp"] / "linked-diff"
    try:
        _git(["worktree", "add", "--detach", str(linked)], cwd=src)
    except subprocess.CalledProcessError:
        pytest.skip("git worktree not supported")
    assert setup_mod._read_git_origin(linked) == str(bare_one)

    result, code = _run_setup_json(
        "--vault", f"file://{bare_two}", "--path", str(linked),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    step = _step(result, "vault")
    assert step["status"] == "warn"
    assert "differs" in step["detail"]


def test_vault_linked_worktree_same_origin_skips(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare, src = _make_bare(env, vault_id="wl-same")
    linked = env["tmp"] / "linked-same"
    try:
        _git(["worktree", "add", "--detach", str(linked)], cwd=src)
    except subprocess.CalledProcessError:
        pytest.skip("git worktree not supported")

    result, code = _run_setup_json(
        "--vault", str(bare), "--path", str(linked),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "vault")["status"] == "skipped"


def test_vault_linked_worktree_missing_origin_skips(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare, src = _make_bare(env, vault_id="wl-no-origin")
    linked = env["tmp"] / "linked-no-origin"
    try:
        _git(["worktree", "add", "--detach", str(linked)], cwd=src)
    except subprocess.CalledProcessError:
        pytest.skip("git worktree not supported")
    _git(["remote", "remove", "origin"], cwd=src)
    assert setup_mod._read_git_origin(linked) is None

    result, code = _run_setup_json(
        "--vault", f"file://{bare}", "--path", str(linked),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "vault")["status"] == "skipped"


def test_vault_linked_worktree_per_worktree_origin_override_warns(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    bare_one, src = _make_bare(env, name="wt-one.git", vault_id="wt-override")
    bare_two, _ = _make_bare(env, name="wt-two.git", vault_id="wt-other")
    linked = env["tmp"] / "linked-override"
    try:
        _git(["worktree", "add", "--detach", str(linked)], cwd=src)
    except subprocess.CalledProcessError:
        pytest.skip("git worktree not supported")
    try:
        _git(["config", "extensions.worktreeConfig", "true"], cwd=src)
        _git(
            ["config", "--worktree", "remote.origin.url", str(bare_two)],
            cwd=linked,
        )
    except subprocess.CalledProcessError:
        pytest.skip("git per-worktree config not supported")
    # The override lives in config.worktree, outside the common config.
    worktree_configs = list((src / ".git" / "worktrees").rglob("config.worktree"))
    assert worktree_configs, "expected a per-worktree config file"
    assert str(bare_two) in worktree_configs[0].read_text(encoding="utf-8")
    # Common origin still matches --vault, but the per-worktree override wins.
    assert setup_mod._read_git_origin(src) == str(bare_one)
    assert setup_mod._read_git_origin(linked) == str(bare_two)

    result, code = _run_setup_json(
        "--vault", str(bare_one), "--path", str(linked),
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    step = _step(result, "vault")
    assert step["status"] == "warn"
    assert "differs" in step["detail"]


def test_default_root_seeded_table_config_stays_noop(
    setup_env, capsys, monkeypatch
):
    import tomllib

    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    (env["tmp"] / "canned.json").write_text("{}", encoding="utf-8")
    config_file = env["config"] / "lexicon" / "config.toml"
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text('[other]\nkey = "keep"\n', encoding="utf-8")
    local = env["tmp"] / "table-vault"
    init_vault(local, "table-vault")

    first, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(first, "default_vault")["status"] == "changed"
    with config_file.open("rb") as fh:
        data = tomllib.load(fh)
    assert data["default_root"] == str(local)
    assert data["other"]["key"] == "keep"

    second, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "default_vault")["status"] == "ok"
    assert [step["status"] for step in second["steps"]].count("changed") == 0
    with config_file.open("rb") as fh:
        data = tomllib.load(fh)
    assert data["default_root"] == str(local)
    assert data["other"]["key"] == "keep"


# Optional plugins (--with)


def test_setup_with_fireflies_creates_template_once(setup_env, capsys, monkeypatch):
    import stat

    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "plugin-vault"
    init_vault(local, "plugin-vault")
    before_vault = _tree(local)

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--with", "fireflies", capsys=capsys,
    )
    assert code == 0
    step = _step(result, "plugin_fireflies")
    assert step["status"] == "changed"

    plugins = env["config"] / "lexicon" / "plugins"
    template = plugins / "fireflies.env"
    assert stat.S_IMODE(plugins.stat().st_mode) == 0o700
    assert stat.S_IMODE(template.stat().st_mode) == 0o600
    text = template.read_text(encoding="utf-8")
    assert "FIREFLIES_API_KEY_personal=" in text
    assert "EMAIL_personal=" not in text  # organizer email no longer needed
    assert "AREA_personal=" in text
    # Nothing credential-shaped lands in the vault.
    assert _tree(local) == before_vault

    # A user-edited file is never overwritten.
    edited = (
        "# my accounts\n"
        "FIREFLIES_API_KEY_personal=fake-key-1\n"
        "EMAIL_personal=me@example.com\n"
        "AREA_personal=personal\n"
    )
    template.write_text(edited, encoding="utf-8")
    second, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--with", "fireflies", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "plugin_fireflies")["status"] == "skipped"
    assert template.read_text(encoding="utf-8") == edited
    assert stat.S_IMODE(template.stat().st_mode) == 0o600


def test_setup_with_hidock_reports_organizer_root(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "hidock-vault"
    init_vault(local, "hidock-vault")

    monkeypatch.setenv("HIDOCK_ORGANIZER_ROOT", str(env["tmp"] / "organizer"))
    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--with", "hidock", capsys=capsys,
    )
    assert code == 0
    step = _step(result, "plugin_hidock")
    assert step["status"] == "ok"
    assert "HIDOCK_ORGANIZER_ROOT=" in step["detail"]
    assert "lexicon hidock run" in step["detail"]

    monkeypatch.delenv("HIDOCK_ORGANIZER_ROOT")
    unset, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--with", "hidock", capsys=capsys,
    )
    assert code == 0
    missing = _step(unset, "plugin_hidock")
    assert missing["status"] == "warn"
    assert "lexicon hidock run" in missing["detail"]
    assert "HIDOCK_ORGANIZER_ROOT" in missing["fix"]


def test_setup_with_is_repeatable_and_dry_run_writes_nothing(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "both-vault"
    init_vault(local, "both-vault")

    dry, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", "--dry-run",
        "--with", "fireflies", "--with", "hidock", capsys=capsys,
    )
    assert code == 0
    assert _step(dry, "plugin_fireflies")["status"] == "changed"
    assert "would create" in _step(dry, "plugin_fireflies")["detail"]
    assert _step(dry, "plugin_hidock")["name"] == "plugin_hidock"
    assert not (env["config"] / "lexicon" / "plugins").exists()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--with", "fireflies", "--with", "hidock", capsys=capsys,
    )
    assert code == 0
    names = [step["name"] for step in result["steps"]]
    assert "plugin_fireflies" in names
    assert "plugin_hidock" in names
    assert (env["config"] / "lexicon" / "plugins" / "fireflies.env").is_file()


# Triage deny rules (--fix-deny)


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
    """Eight global-flag token combinations before ``triage <verb>``."""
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


def _fake_lexicon_bin(env: dict) -> Path:
    path = env["bin"] / "lexicon"
    _write_exe(path, "#!/bin/sh\nexit 0\n")
    return path


def _deny_paths(home: Path) -> tuple[Path, Path]:
    return (
        home / ".claude" / "settings.json",
        home / ".codex" / "rules" / "lexicon.rules",
    )


def _expected_codex_lines(abs_exe: str, vault: str) -> list[str]:
    lines: list[str] = []
    for exe in ("lexicon", abs_exe):
        for verb in ("approve", "reject", "supersede"):
            for suffix in _codex_token_suffixes(verb, vault):
                lines.append(_format_codex_line([exe, *suffix]))
    return lines


def _assert_codex_variants(text: str, abs_exe: str, vault: str) -> None:
    for verb in ("approve", "reject", "supersede"):
        # Bare command.
        assert _format_codex_line(["lexicon", "triage", verb]) in text
        # Global --json.
        assert _format_codex_line(["lexicon", "--json", "triage", verb]) in text
        # Global --root <vault> (space and = forms, both --json orders).
        for suffix in _codex_token_suffixes(verb, vault)[2:]:
            assert _format_codex_line(["lexicon", *suffix]) in text
        # Resolved absolute executable (bare + flag combinations).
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
    """Deny all approve/reject/supersede variants; allow the rest."""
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
        ["lexicon", "--json", "search", "hello"],
        # Attested supersede puts evidence flags before the verb, so the
        # plain prefix rules above must not block the verified route.
        ["lexicon", "triage", "--owner-quote", "yes", "--channel",
         "leader-chat", "supersede", "op-1"],
    ):
        _assert_codex_allowed(rules_path, cmd)


def test_setup_fix_deny_absent_files_creates_nothing(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-vault"
    init_vault(local, "deny-vault")
    claude_path, codex_path = _deny_paths(env["home"])
    assert not claude_path.exists()
    assert not codex_path.exists()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--fix-deny", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "deny_rules")["status"] == "ok"
    assert not claude_path.exists()
    assert not codex_path.exists()
    assert not Path(f"{claude_path}.lexicon-bak").exists()
    assert not Path(f"{codex_path}.lexicon-bak").exists()

    second, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--fix-deny", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "deny_rules")["status"] == "ok"
    assert not claude_path.exists()
    assert not codex_path.exists()


def test_setup_fix_deny_preserves_existing_and_backs_up(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-keep"
    init_vault(local, "deny-keep")
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)
    claude_path.write_text(
        json.dumps(
            {
                "permissions": {
                    "allow": ["Bash(ls*)"],
                    "deny": ["Bash(rm -rf*)", *_DENY_EXPECTED_CLAUDE],
                },
                "model": "opus",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        "# my header\n"
        "# BEGIN lexicon-managed\n"
        'prefix_rule(pattern = ["lexicon", "triage", "approve"],'
        ' decision = "forbidden")\n'
        "# END lexicon-managed\n"
        f"{_CODEX_ALLOW_LINE}\n",
        encoding="utf-8",
    )
    before_claude = claude_path.read_bytes()
    before_codex = codex_path.read_bytes()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--fix-deny", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "deny_rules")["status"] == "changed"

    assert Path(f"{claude_path}.lexicon-bak").read_bytes() == before_claude
    assert Path(f"{codex_path}.lexicon-bak").read_bytes() == before_codex
    data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert data["model"] == "opus"
    assert data["permissions"]["allow"] == ["Bash(ls*)"]
    assert data["permissions"]["deny"] == ["Bash(rm -rf*)"]
    text = codex_path.read_text(encoding="utf-8")
    assert text.startswith("# my header\n")
    assert "forbidden" not in text
    assert _CODEX_ALLOW_LINE in text

    # Repeat leaves both files byte-for-byte stable (backups untouched).
    before = (claude_path.read_bytes(), codex_path.read_bytes())
    before_backups = (
        Path(f"{claude_path}.lexicon-bak").read_bytes(),
        Path(f"{codex_path}.lexicon-bak").read_bytes(),
    )
    second, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--fix-deny", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "deny_rules")["status"] == "ok"
    assert (claude_path.read_bytes(), codex_path.read_bytes()) == before
    assert (
        Path(f"{claude_path}.lexicon-bak").read_bytes(),
        Path(f"{codex_path}.lexicon-bak").read_bytes(),
    ) == before_backups


def test_setup_fix_deny_backups_are_private(
    setup_env, capsys, monkeypatch
):
    """Deny-rule backups are byte-identical and owner-only (umask 022)."""
    import stat

    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-perms"
    init_vault(local, "deny-perms")
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)
    claude_path.write_text(
        json.dumps({"permissions": {"deny": ["Bash(rm -rf*)", *_DENY_EXPECTED_CLAUDE]}}) + "\n",
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        "# my header\n"
        "# BEGIN lexicon-managed\n"
        'prefix_rule(pattern = ["lexicon", "triage", "approve"],'
        ' decision = "forbidden")\n'
        "# END lexicon-managed\n"
        f"{_CODEX_ALLOW_LINE}\n",
        encoding="utf-8",
    )
    paths = (claude_path, codex_path)
    for path in paths:
        path.chmod(0o600)
        # A stale permissive backup from an older version must be both
        # overwritten and tightened, not left world-readable.
        stale = Path(f"{path}.lexicon-bak")
        stale.write_bytes(b"stale")
        stale.chmod(0o644)
    before = tuple(path.read_bytes() for path in paths)
    old_umask = os.umask(0o022)
    try:
        result, code = _run_setup_json(
            "--path", str(local), "--no-index", "--no-timer",
            "--fix-deny", capsys=capsys,
        )
    finally:
        os.umask(old_umask)
    assert code == 0
    assert _step(result, "deny_rules")["status"] == "changed"
    for path, original in zip(paths, before):
        backup = Path(f"{path}.lexicon-bak")
        assert backup.read_bytes() == original, path
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600, path


def test_setup_fix_deny_codex_update_backup_is_private(
    setup_env, capsys, monkeypatch
):
    """The Codex managed-block update branch also writes 0600 backups."""
    import stat

    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-update"
    init_vault(local, "deny-update")
    _, codex_path = _deny_paths(env["home"])
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        "# my header\n"
        "# BEGIN lexicon-managed\n"
        "# stale managed block\n"
        "# END lexicon-managed\n",
        encoding="utf-8",
    )
    codex_path.chmod(0o600)
    stale = Path(f"{codex_path}.lexicon-bak")
    stale.write_bytes(b"stale")
    stale.chmod(0o644)
    before = codex_path.read_bytes()
    old_umask = os.umask(0o022)
    try:
        result, code = _run_setup_json(
            "--path", str(local), "--no-index", "--no-timer",
            "--fix-deny", capsys=capsys,
        )
    finally:
        os.umask(old_umask)
    assert code == 0
    assert _step(result, "deny_rules")["status"] == "changed"
    backup = Path(f"{codex_path}.lexicon-bak")
    assert backup.read_bytes() == before
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600


def test_private_backup_replaces_symlink_without_following(tmp_path):
    """The shared writer replaces a backup symlink; the target is untouched."""
    import stat

    from lexicon.private_backup import write_private_backup

    source = tmp_path / "settings.json"
    source.write_bytes(b'{"a": 1}\n')
    target = tmp_path / "elsewhere.txt"
    target.write_bytes(b"sentinel")
    link = tmp_path / "settings.json.lexicon-bak"
    link.symlink_to(target)
    old_umask = os.umask(0o022)
    try:
        backup = write_private_backup(source, b'{"a": 1}\n')
    finally:
        os.umask(old_umask)
    assert backup == link
    assert not backup.is_symlink()
    assert backup.read_bytes() == b'{"a": 1}\n'
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert target.read_bytes() == b"sentinel"
    # No leftover temp files next to the backup.
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "elsewhere.txt", "settings.json", "settings.json.lexicon-bak",
    ]


def test_install_codex_mcp_backup_symlink_replaced_not_followed(tmp_path):
    """The Codex installer replaces a backup symlink instead of following it."""
    from lexicon import mcp_clients as mcp_clients_mod

    home = tmp_path / "home"
    vault = tmp_path / "vault"
    vault.mkdir()
    path = mcp_clients_mod.codex_config_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    original = '[mcp_servers.other]\ncommand = "other"\n'
    path.write_text(original, encoding="utf-8")
    target = tmp_path / "target.txt"
    target.write_bytes(b"sentinel")
    link = Path(f"{path}.lexicon-bak")
    link.symlink_to(target)
    result = mcp_clients_mod.install_codex_mcp(vault, home=home)
    assert result["ok"] and result["changed"]
    assert not link.is_symlink()
    assert link.read_bytes() == original.encode("utf-8")
    assert target.read_bytes() == b"sentinel"


def test_setup_without_fix_deny_writes_nothing(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-off"
    init_vault(local, "deny-off")
    claude_path, codex_path = _deny_paths(env["home"])

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "deny_rules")["status"] == "skipped"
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
    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "deny_rules")["status"] == "skipped"
    assert (claude_path.read_bytes(), codex_path.read_bytes()) == before
    assert not Path(f"{claude_path}.lexicon-bak").exists()
    assert not Path(f"{codex_path}.lexicon-bak").exists()


def test_setup_fix_deny_dry_run_writes_nothing(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-dry"
    init_vault(local, "deny-dry")
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)
    claude_path.write_text(
        json.dumps({"permissions": {"deny": list(_DENY_EXPECTED_CLAUDE)}}),
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        "# BEGIN lexicon-managed\n"
        'prefix_rule(pattern = ["lexicon", "triage", "approve"],'
        ' decision = "forbidden")\n'
        "# END lexicon-managed\n",
        encoding="utf-8",
    )
    before_home = _tree(env["home"])
    before_config = _tree(env["config"])
    before_cache = _tree(env["cache"])

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--fix-deny", "--dry-run", capsys=capsys,
    )
    assert code == 0
    assert result["dry_run"] is True
    assert _step(result, "deny_rules")["status"] == "changed"
    assert "would remove" in _step(result, "deny_rules")["detail"]
    assert "forbidden" in codex_path.read_text(encoding="utf-8")
    assert _tree(env["home"]) == before_home
    assert _tree(env["config"]) == before_config
    assert _tree(env["cache"]) == before_cache


def test_setup_fix_deny_partial_claude_strips_legacy(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-partial"
    init_vault(local, "deny-partial")
    claude_path, _ = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)
    claude_path.write_text(
        json.dumps({"permissions": {"deny": ["Bash(rm*)", *_DENY_EXPECTED_CLAUDE[:4]]}}),
        encoding="utf-8",
    )
    before = claude_path.read_bytes()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--fix-deny", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "deny_rules")["status"] == "changed"
    assert Path(f"{claude_path}.lexicon-bak").read_bytes() == before
    data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert data["permissions"]["deny"] == ["Bash(rm*)"]


def test_setup_fix_deny_codex_updates_stale_managed_block(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    fake_lexicon = _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-stale"
    init_vault(local, "deny-stale")
    _, codex_path = _deny_paths(env["home"])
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
    before = codex_path.read_bytes()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--fix-deny", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "deny_rules")["status"] == "changed"
    assert Path(f"{codex_path}.lexicon-bak").read_bytes() == before
    text = codex_path.read_text(encoding="utf-8")
    assert text.startswith("# before\n")
    assert text.endswith("# after\n")
    assert "forbidden" not in text


def test_setup_fix_deny_equivalent_to_doctor_fix(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-equiv"
    init_vault(local, "deny-equiv")
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)
    claude_path.write_text(
        json.dumps({"permissions": {"deny": list(_DENY_EXPECTED_CLAUDE)}}),
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        "# BEGIN lexicon-managed\n"
        'prefix_rule(pattern = ["lexicon", "triage", "approve"],'
        ' decision = "forbidden")\n'
        "# END lexicon-managed\n",
        encoding="utf-8",
    )

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--fix-deny", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "deny_rules")["status"] == "changed"
    before = (claude_path.read_bytes(), codex_path.read_bytes())

    code = main(["--root", str(local), "--json", "doctor", "--fix"])
    assert code in (0, 1)
    payload = json.loads(capsys.readouterr().out)
    assert payload["fix"]["changed"] is False
    assert payload["fix"]["ok"] is True
    assert (claude_path.read_bytes(), codex_path.read_bytes()) == before
    assert "forbidden" not in codex_path.read_text(encoding="utf-8")
    data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert data["permissions"]["deny"] == []


def test_setup_fix_deny_malformed_claude_preserved_and_fails(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-bad"
    init_vault(local, "deny-bad")
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)

    for bad in (
        b"\xff\xfenot-utf8",
        b"{not json",
        b"[]",
        b'"just a string"',
        b"42",
        b"null",
    ):
        claude_path.write_bytes(bad)
        if Path(f"{claude_path}.lexicon-bak").exists():
            Path(f"{claude_path}.lexicon-bak").unlink()
        if codex_path.exists():
            codex_path.unlink()
            bak = Path(f"{codex_path}.lexicon-bak")
            if bak.exists():
                bak.unlink()

        result, code = _run_setup_json(
            "--path", str(local), "--no-index", "--no-timer",
            "--fix-deny", capsys=capsys,
        )
        assert code == 1
        assert result["ok"] is False
        step = _step(result, "deny_rules")
        assert step["status"] == "fail"
        assert "original left unchanged" in step["detail"]
        # Original preserved byte-for-byte; no backup on failure.
        assert claude_path.read_bytes() == bad
        assert not Path(f"{claude_path}.lexicon-bak").exists()


def test_setup_fix_deny_paths_with_spaces_removes_legacy(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    spaced_bin = env["tmp"] / "bin with space"
    spaced_bin.mkdir()
    spaced_lexicon = spaced_bin / "lexicon"
    _write_exe(spaced_lexicon, "#!/bin/sh\nexit 0\n")
    monkeypatch.setenv(
        "PATH",
        f"{spaced_bin}{os.pathsep}{os.environ.get('PATH', '')}",
    )
    local = env["tmp"] / "vault with space"
    init_vault(local, "deny-space")
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)
    claude_path.write_text(
        json.dumps({"permissions": {"deny": list(_DENY_EXPECTED_CLAUDE)}}),
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        "# BEGIN lexicon-managed\n"
        f'prefix_rule(pattern = ["{os.path.abspath(str(spaced_lexicon))}", "triage", "approve"],'
        ' decision = "forbidden")\n'
        "# END lexicon-managed\n",
        encoding="utf-8",
    )

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--fix-deny", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "deny_rules")["status"] == "changed"
    data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert data["permissions"]["deny"] == []
    assert "forbidden" not in codex_path.read_text(encoding="utf-8")
    # Repeat is byte-stable.
    before = (claude_path.read_bytes(), codex_path.read_bytes())
    second, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--fix-deny", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "deny_rules")["status"] == "ok"
    assert (claude_path.read_bytes(), codex_path.read_bytes()) == before


def test_setup_fix_deny_wrong_type_nested_claude_preserved_and_fails(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-nested"
    init_vault(local, "deny-nested")
    claude_path, codex_path = _deny_paths(env["home"])
    claude_path.parent.mkdir(parents=True, exist_ok=True)

    for payload in (
        {"permissions": "custom"},
        {"permissions": ["Bash(rm*)"]},
        {"permissions": {"deny": "Bash(rm*)"}},
        {"permissions": {"deny": {"rule": 1}}},
        {"permissions": {"deny": None}},
    ):
        bad = (json.dumps(payload) + "\n").encode("utf-8")
        claude_path.write_bytes(bad)
        bak = Path(f"{claude_path}.lexicon-bak")
        if bak.exists():
            bak.unlink()
        if codex_path.exists():
            codex_path.unlink()
            cbak = Path(f"{codex_path}.lexicon-bak")
            if cbak.exists():
                cbak.unlink()

        result, code = _run_setup_json(
            "--path", str(local), "--no-index", "--no-timer",
            "--fix-deny", capsys=capsys,
        )
        assert code == 1
        assert result["ok"] is False
        step = _step(result, "deny_rules")
        assert step["status"] == "fail"
        assert "original left unchanged" in step["detail"]
        assert claude_path.read_bytes() == bad
        assert not Path(f"{claude_path}.lexicon-bak").exists()

        # Repeat fails the same way without touching the file.
        again, code = _run_setup_json(
            "--path", str(local), "--no-index", "--no-timer",
            "--fix-deny", capsys=capsys,
        )
        assert code == 1
        assert _step(again, "deny_rules")["status"] == "fail"
        assert claude_path.read_bytes() == bad
        assert not Path(f"{claude_path}.lexicon-bak").exists()

    # Missing keys stay untouched: removal never creates rules.
    for payload in ({}, {"permissions": {}}, {"model": "opus"}):
        claude_path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
        result, code = _run_setup_json(
            "--path", str(local), "--no-index", "--no-timer",
            "--fix-deny", capsys=capsys,
        )
        assert code == 0
        assert _step(result, "deny_rules")["status"] == "ok"
        data = json.loads(claude_path.read_text(encoding="utf-8"))
        assert data == payload


def test_setup_fix_deny_broken_codex_markers_preserved_and_fails(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _fake_lexicon_bin(env)
    local = env["tmp"] / "deny-markers"
    init_vault(local, "deny-markers")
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
        "# my header\nunrelated-user-line\n# END lexicon-managed\n",
        # Duplicated markers / blocks.
        f"# BEGIN lexicon-managed\n{stale}",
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

        result, code = _run_setup_json(
            "--path", str(local), "--no-index", "--no-timer",
            "--fix-deny", capsys=capsys,
        )
        assert code == 1
        assert result["ok"] is False
        step = _step(result, "deny_rules")
        assert step["status"] == "fail"
        assert "original left unchanged" in step["detail"]
        assert codex_path.read_bytes() == raw
        if "unrelated-user-line" in bad:
            assert "unrelated-user-line" in codex_path.read_text(
                encoding="utf-8"
            )
        assert not Path(f"{codex_path}.lexicon-bak").exists()

        # Repeat fails the same way without touching the file.
        again, code = _run_setup_json(
            "--path", str(local), "--no-index", "--no-timer",
            "--fix-deny", capsys=capsys,
        )
        assert code == 1
        assert _step(again, "deny_rules")["status"] == "fail"
        assert codex_path.read_bytes() == raw
        assert not Path(f"{codex_path}.lexicon-bak").exists()


# MCP clients (--agent)


def _fake_claude_script() -> str:
    return (
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "log = os.environ.get('FAKE_CLAUDE_LOG')\n"
        "if log:\n"
        "    Path(log).parent.mkdir(parents=True, exist_ok=True)\n"
        "    with open(log, 'a', encoding='utf-8') as fh:\n"
        "        fh.write(json.dumps(sys.argv) + '\\n')\n"
        "args = sys.argv[1:]\n"
        "is_add = (\n"
        "    len(args) == 10 and args[0] == 'mcp' and args[1] == 'add'\n"
        "    and args[2] == 'lexicon' and args[3] == '--scope'\n"
        "    and args[4] == 'user' and args[5] == '--'\n"
        "    and args[6] == 'lexicon' and args[7] == '--root'\n"
        "    and args[9] == 'mcp'\n"
        ")\n"
        "is_remove = (\n"
        "    len(args) == 5 and args[0] == 'mcp' and args[1] == 'remove'\n"
        "    and args[2] == 'lexicon' and args[3] == '--scope'\n"
        "    and args[4] == 'user'\n"
        ")\n"
        "if not (is_add or is_remove):\n"
        "    print(f'fake-claude: unexpected argv {sys.argv}', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "config_dir = (os.environ.get('CLAUDE_CONFIG_DIR') or '').strip()\n"
        "if config_dir:\n"
        "    path = Path(config_dir) / '.claude.json'\n"
        "else:\n"
        "    home = Path(os.environ.get('HOME', ''))\n"
        "    path = home / '.claude.json'\n"
        "data = {}\n"
        "if path.is_file():\n"
        "    try:\n"
        "        data = json.loads(path.read_bytes().decode('utf-8'))\n"
        "    except ValueError:\n"
        "        data = {}\n"
        "if not isinstance(data, dict):\n"
        "    data = {}\n"
        "servers = data.get('mcpServers')\n"
        "if not isinstance(servers, dict):\n"
        "    servers = {}\n"
        "    data['mcpServers'] = servers\n"
        "if is_remove:\n"
        "    servers.pop('lexicon', None)\n"
        "    path.parent.mkdir(parents=True, exist_ok=True)\n"
        "    path.write_text(json.dumps(data, indent=2) + '\\n', encoding='utf-8')\n"
        "    sys.exit(0)\n"
        "# add: the real CLI exits when the server already exists.\n"
        "if 'lexicon' in servers:\n"
        "    print('fake-claude: server lexicon already exists', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "vault = args[8]\n"
        "servers['lexicon'] = {\n"
        "    'command': 'lexicon', 'args': ['--root', vault, 'mcp']}\n"
        "path.parent.mkdir(parents=True, exist_ok=True)\n"
        "path.write_text(json.dumps(data, indent=2) + '\\n', encoding='utf-8')\n"
    )


def _install_fake_claude(env: dict, monkeypatch) -> Path:
    path = _write_exe(env["bin"] / "claude", _fake_claude_script())
    log = env["tmp"] / "claude.log"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    return path


def _claude_calls(env: dict) -> list[list[str]]:
    log = env["tmp"] / "claude.log"
    if not log.is_file():
        return []
    return [
        json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _agent_paths(home: Path) -> tuple[Path, Path, Path]:
    return (
        home / ".claude.json",
        home / ".codex" / "config.toml",
        home / ".cursor" / "mcp.json",
    )


def _read_toml_lexicon(path: Path) -> dict | None:
    import tomllib

    with path.open("rb") as fh:
        data = tomllib.load(fh)
    servers = data.get("mcp_servers")
    if not isinstance(servers, dict):
        return None
    entry = servers.get("lexicon")
    return entry if isinstance(entry, dict) else None


def test_setup_agent_absent_files_registers_all(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    local = env["tmp"] / "agent-vault"
    init_vault(local, "agent-vault")
    claude_path, codex_path, cursor_path = _agent_paths(env["home"])
    assert not claude_path.exists()
    assert not codex_path.exists()
    assert not cursor_path.exists()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", "--agent", "codex", "--agent", "cursor",
        capsys=capsys,
    )
    assert code == 0
    assert _step(result, "agent_claude")["status"] == "changed"
    assert _step(result, "agent_codex")["status"] == "changed"
    assert _step(result, "agent_cursor")["status"] == "changed"

    vault = os.path.abspath(str(local))
    want_args = ["--root", vault, "mcp"]
    claude_data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert claude_data["mcpServers"]["lexicon"] == {
        "command": "lexicon", "args": want_args}
    assert _read_toml_lexicon(codex_path) == {
        "command": "lexicon", "args": want_args}
    cursor_data = json.loads(cursor_path.read_text(encoding="utf-8"))
    assert cursor_data["mcpServers"]["lexicon"] == {
        "command": "lexicon", "args": want_args}
    # No backups when nothing existed before.
    for path in (claude_path, codex_path, cursor_path):
        assert not Path(f"{path}.lexicon-bak").exists(), path
    # Nothing is written into the vault.
    assert not (local / ".cursor" / "mcp.json").exists()
    assert not (local / ".codex").exists()
    assert not (local / ".claude.json").exists()
    # Claude went through `claude mcp add --scope user -- ...`.
    calls = _claude_calls(env)
    assert len(calls) == 1
    assert calls[0][1:] == [
        "mcp", "add", "lexicon", "--scope", "user", "--",
        "lexicon", "--root", vault, "mcp",
    ]


def test_setup_agent_repeat_is_noop_and_byte_stable(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    local = env["tmp"] / "agent-repeat"
    init_vault(local, "agent-repeat")
    claude_path, codex_path, cursor_path = _agent_paths(env["home"])

    first, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", "--agent", "codex", "--agent", "cursor",
        capsys=capsys,
    )
    assert code == 0
    before = (
        claude_path.read_bytes(), codex_path.read_bytes(),
        cursor_path.read_bytes(),
    )
    assert len(_claude_calls(env)) == 1

    second, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", "--agent", "codex", "--agent", "cursor",
        capsys=capsys,
    )
    assert code == 0
    assert _step(second, "agent_claude")["status"] == "ok"
    assert _step(second, "agent_codex")["status"] == "ok"
    assert _step(second, "agent_cursor")["status"] == "ok"
    assert (
        claude_path.read_bytes(), codex_path.read_bytes(),
        cursor_path.read_bytes(),
    ) == before
    for path in (claude_path, codex_path, cursor_path):
        assert not Path(f"{path}.lexicon-bak").exists(), path
    # The repeat never re-invokes the Claude CLI.
    assert len(_claude_calls(env)) == 1


def test_setup_agent_preserves_existing_and_backs_up(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    local = env["tmp"] / "agent-keep"
    init_vault(local, "agent-keep")
    claude_path, codex_path, cursor_path = _agent_paths(env["home"])
    claude_path.write_text(
        json.dumps({
            "mcpServers": {"other": {"command": "other", "args": []}},
            "theme": "dark",
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        'model = "o3"\n'
        '\n'
        '[mcp_servers.other]\n'
        'command = "other"\n'
        'args = []\n',
        encoding="utf-8",
    )
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    cursor_path.write_text(
        json.dumps({
            "mcpServers": {"other": {"command": "other", "args": []}},
            "otherTop": True,
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    before = (
        claude_path.read_bytes(), codex_path.read_bytes(),
        cursor_path.read_bytes(),
    )

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", "--agent", "codex", "--agent", "cursor",
        capsys=capsys,
    )
    assert code == 0
    assert _step(result, "agent_claude")["status"] == "changed"
    assert _step(result, "agent_codex")["status"] == "changed"
    assert _step(result, "agent_cursor")["status"] == "changed"

    for path, original in zip(
        (claude_path, codex_path, cursor_path), before
    ):
        assert Path(f"{path}.lexicon-bak").read_bytes() == original, path
    vault = os.path.abspath(str(local))
    want = {"command": "lexicon", "args": ["--root", vault, "mcp"]}
    claude_data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert claude_data["theme"] == "dark"
    assert claude_data["mcpServers"]["other"] == {
        "command": "other", "args": []}
    assert claude_data["mcpServers"]["lexicon"] == want
    codex_text = codex_path.read_text(encoding="utf-8")
    assert 'model = "o3"' in codex_text
    assert "[mcp_servers.other]" in codex_text
    assert _read_toml_lexicon(codex_path) == want
    cursor_data = json.loads(cursor_path.read_text(encoding="utf-8"))
    assert cursor_data["otherTop"] is True
    assert cursor_data["mcpServers"]["other"] == {
        "command": "other", "args": []}
    assert cursor_data["mcpServers"]["lexicon"] == want

    # Repeat is byte-stable and leaves backups untouched.
    after = (
        claude_path.read_bytes(), codex_path.read_bytes(),
        cursor_path.read_bytes(),
    )
    after_backups = tuple(
        Path(f"{path}.lexicon-bak").read_bytes()
        for path in (claude_path, codex_path, cursor_path)
    )
    calls_before = len(_claude_calls(env))
    second, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", "--agent", "codex", "--agent", "cursor",
        capsys=capsys,
    )
    assert code == 0
    assert _step(second, "agent_claude")["status"] == "ok"
    assert _step(second, "agent_codex")["status"] == "ok"
    assert _step(second, "agent_cursor")["status"] == "ok"
    assert (
        claude_path.read_bytes(), codex_path.read_bytes(),
        cursor_path.read_bytes(),
    ) == after
    assert tuple(
        Path(f"{path}.lexicon-bak").read_bytes()
        for path in (claude_path, codex_path, cursor_path)
    ) == after_backups
    assert len(_claude_calls(env)) == calls_before


def test_setup_agent_backups_preserve_private_permissions(
    setup_env, capsys, monkeypatch
):
    """Backups of 0600 configs stay owner-only on every agent path."""
    import stat

    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    local = env["tmp"] / "agent-perms"
    init_vault(local, "agent-perms")
    claude_path, codex_path, cursor_path = _agent_paths(env["home"])
    claude_path.write_text(
        json.dumps({
            "mcpServers": {"other": {"command": "other", "args": []}},
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        "[mcp_servers.other]\ncommand = \"other\"\nargs = []\n",
        encoding="utf-8",
    )
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    cursor_path.write_text(
        json.dumps({"mcpServers": {}}) + "\n", encoding="utf-8",
    )
    paths = (claude_path, codex_path, cursor_path)
    for path in paths:
        path.chmod(0o600)
        # A stale permissive backup from an older version must be both
        # overwritten and tightened, not left world-readable.
        stale = Path(f"{path}.lexicon-bak")
        stale.write_bytes(b"stale")
        stale.chmod(0o644)
    before = tuple(path.read_bytes() for path in paths)
    old_umask = os.umask(0o022)
    try:
        result, code = _run_setup_json(
            "--path", str(local), "--no-index", "--no-timer",
            "--agent", "claude", "--agent", "codex", "--agent", "cursor",
            capsys=capsys,
        )
    finally:
        os.umask(old_umask)
    assert code == 0
    assert _step(result, "agent_claude")["status"] == "changed"
    assert _step(result, "agent_codex")["status"] == "changed"
    assert _step(result, "agent_cursor")["status"] == "changed"
    for path, original in zip(paths, before):
        backup = Path(f"{path}.lexicon-bak")
        assert backup.read_bytes() == original, path
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600, path


def test_setup_agent_spaced_vault_path(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    local = env["tmp"] / "vault with space"
    init_vault(local, "spaced-vault")
    claude_path, codex_path, cursor_path = _agent_paths(env["home"])

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", "--agent", "codex", "--agent", "cursor",
        capsys=capsys,
    )
    assert code == 0
    vault = os.path.abspath(str(local))
    assert " " in vault
    want = {"command": "lexicon", "args": ["--root", vault, "mcp"]}
    assert json.loads(claude_path.read_text(encoding="utf-8"))[
        "mcpServers"]["lexicon"] == want
    assert _read_toml_lexicon(codex_path) == want
    assert json.loads(cursor_path.read_text(encoding="utf-8"))[
        "mcpServers"]["lexicon"] == want
    calls = _claude_calls(env)
    assert len(calls) == 1
    # The spaced vault travels as one argv element.
    assert calls[0][1:] == [
        "mcp", "add", "lexicon", "--scope", "user", "--",
        "lexicon", "--root", vault, "mcp",
    ]

    # Repeat still no-ops with the spaced path.
    before = (
        claude_path.read_bytes(), codex_path.read_bytes(),
        cursor_path.read_bytes(),
    )
    second, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", "--agent", "codex", "--agent", "cursor",
        capsys=capsys,
    )
    assert code == 0
    assert _step(second, "agent_claude")["status"] == "ok"
    assert _step(second, "agent_codex")["status"] == "ok"
    assert _step(second, "agent_cursor")["status"] == "ok"
    assert (
        claude_path.read_bytes(), codex_path.read_bytes(),
        cursor_path.read_bytes(),
    ) == before
    assert len(_claude_calls(env)) == 1


def test_setup_without_agent_writes_nothing(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    local = env["tmp"] / "agent-off"
    init_vault(local, "agent-off")
    claude_path, codex_path, cursor_path = _agent_paths(env["home"])

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert [step["name"] for step in result["steps"]
            if step["name"].startswith("agent_")] == []
    assert not claude_path.exists()
    assert not codex_path.exists()
    assert not cursor_path.exists()
    assert _claude_calls(env) == []

    # Existing agent files stay untouched without --agent.
    claude_path.write_text('{"mcpServers": {}}\n', encoding="utf-8")
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text("[mcp_servers.other]\n", encoding="utf-8")
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    cursor_path.write_text('{"mcpServers": {}}\n', encoding="utf-8")
    before = (
        claude_path.read_bytes(), codex_path.read_bytes(),
        cursor_path.read_bytes(),
    )
    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 0
    assert (
        claude_path.read_bytes(), codex_path.read_bytes(),
        cursor_path.read_bytes(),
    ) == before
    for path in (claude_path, codex_path, cursor_path):
        assert not Path(f"{path}.lexicon-bak").exists(), path
    assert _claude_calls(env) == []


def test_setup_agent_dry_run_writes_nothing(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    local = env["tmp"] / "agent-dry"
    init_vault(local, "agent-dry")
    claude_path, codex_path, cursor_path = _agent_paths(env["home"])
    before_home = _tree(env["home"])

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", "--agent", "codex", "--agent", "cursor",
        "--dry-run", capsys=capsys,
    )
    assert code == 0
    assert result["dry_run"] is True
    for name in ("agent_claude", "agent_codex", "agent_cursor"):
        step = _step(result, name)
        assert step["status"] == "changed", name
        assert "would" in step["detail"], name
    assert not claude_path.exists()
    assert not codex_path.exists()
    assert not cursor_path.exists()
    assert _tree(env["home"]) == before_home
    assert _claude_calls(env) == []


def test_setup_agent_unknown_fails_without_writes(setup_env, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "agent-unknown"
    init_vault(local, "agent-unknown")
    before_home = _tree(env["home"])

    result = setup_mod.run_setup(
        path=str(local), no_timer=True, no_index=True, agents=["nope"])

    assert result["ok"] is False
    step = _step(result, "agent_nope")
    assert step["status"] == "fail"
    assert "unknown agent" in step["detail"]
    assert _tree(env["home"]) == before_home


def test_setup_agent_no_vault_fails_without_writes(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    claude_path, codex_path, cursor_path = _agent_paths(env["home"])
    before_home = _tree(env["home"])

    result, code = _run_setup_json(
        "--agent", "claude", "--agent", "codex", "--agent", "cursor",
        "--no-index", "--no-timer", capsys=capsys,
    )
    assert code == 1
    assert result["ok"] is False
    for name in ("agent_claude", "agent_codex", "agent_cursor"):
        step = _step(result, name)
        assert step["status"] == "fail", name
        assert "no vault" in step["detail"], name
    assert not claude_path.exists()
    assert not codex_path.exists()
    assert not cursor_path.exists()
    assert _tree(env["home"]) == before_home
    assert _claude_calls(env) == []


def test_setup_agent_malformed_codex_and_cursor_fail_safe(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "agent-bad"
    init_vault(local, "agent-bad")
    _, codex_path, cursor_path = _agent_paths(env["home"])
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text("[mcp_servers.lexicon\nbroken\n", encoding="utf-8")
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    cursor_path.write_text("{not json", encoding="utf-8")
    before = (codex_path.read_bytes(), cursor_path.read_bytes())

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "codex", "--agent", "cursor", capsys=capsys,
    )
    assert code == 1
    assert result["ok"] is False
    assert _step(result, "agent_codex")["status"] == "fail"
    assert "original left unchanged" in _step(result, "agent_codex")["detail"]
    assert _step(result, "agent_cursor")["status"] == "fail"
    assert "original left unchanged" in _step(result, "agent_cursor")["detail"]
    assert (codex_path.read_bytes(), cursor_path.read_bytes()) == before
    assert not Path(f"{codex_path}.lexicon-bak").exists()
    assert not Path(f"{cursor_path}.lexicon-bak").exists()


def test_setup_agent_cursor_wrong_type_fails_without_backup(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "agent-wrongtype"
    init_vault(local, "agent-wrongtype")
    _, _, cursor_path = _agent_paths(env["home"])
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    for bad in ('{"mcpServers": []}', "[]"):
        cursor_path.write_text(bad, encoding="utf-8")
        raw = cursor_path.read_bytes()
        bak = Path(f"{cursor_path}.lexicon-bak")
        if bak.exists():
            bak.unlink()

        result, code = _run_setup_json(
            "--path", str(local), "--no-index", "--no-timer",
            "--agent", "cursor", capsys=capsys,
        )
        assert code == 1, bad
        assert _step(result, "agent_cursor")["status"] == "fail", bad
        assert "original left unchanged" in _step(
            result, "agent_cursor")["detail"], bad
        assert cursor_path.read_bytes() == raw, bad
        assert not bak.exists(), bad


def test_setup_agent_claude_missing_cli_fails_without_writes(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "agent-noclaude"
    init_vault(local, "agent-noclaude")
    claude_path, _, _ = _agent_paths(env["home"])
    real_which = shutil.which
    monkeypatch.setattr(
        shutil, "which",
        lambda name, *a, **k: None if name == "claude"
        else real_which(name, *a, **k),
    )
    before_home = _tree(env["home"])

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", capsys=capsys,
    )
    assert code == 1
    step = _step(result, "agent_claude")
    assert step["status"] == "fail"
    assert "claude CLI not found" in step["detail"]
    assert not claude_path.exists()
    assert _tree(env["home"]) == before_home


def test_setup_agent_updates_stale_entries(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    old_vault = env["tmp"] / "agent-old"
    init_vault(old_vault, "agent-old")
    new_vault = env["tmp"] / "agent-new"
    init_vault(new_vault, "agent-new")
    claude_path, codex_path, cursor_path = _agent_paths(env["home"])
    old = os.path.abspath(str(old_vault))
    stale = {"command": "lexicon", "args": ["--root", old, "mcp"]}
    claude_path.write_text(
        json.dumps({"mcpServers": {
            "lexicon": stale,
            "other": {"command": "other", "args": []}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        "[mcp_servers.other]\n"
        'command = "other"\n'
        "args = []\n"
        "\n"
        "[mcp_servers.lexicon]\n"
        'command = "lexicon"\n'
        f'args = ["--root", "{old}", "mcp"]\n',
        encoding="utf-8",
    )
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    cursor_path.write_text(
        json.dumps({"mcpServers": {"lexicon": stale}}, indent=2) + "\n",
        encoding="utf-8",
    )
    before = (
        claude_path.read_bytes(), codex_path.read_bytes(),
        cursor_path.read_bytes(),
    )

    result, code = _run_setup_json(
        "--path", str(new_vault), "--no-index", "--no-timer",
        "--agent", "claude", "--agent", "codex", "--agent", "cursor",
        capsys=capsys,
    )
    assert code == 0
    assert _step(result, "agent_claude")["status"] == "changed"
    assert _step(result, "agent_codex")["status"] == "changed"
    assert _step(result, "agent_cursor")["status"] == "changed"
    for path, original in zip(
        (claude_path, codex_path, cursor_path), before
    ):
        assert Path(f"{path}.lexicon-bak").read_bytes() == original, path
    new = os.path.abspath(str(new_vault))
    want = {"command": "lexicon", "args": ["--root", new, "mcp"]}
    claude_data = json.loads(claude_path.read_text(encoding="utf-8"))
    assert claude_data["mcpServers"]["lexicon"] == want
    assert claude_data["mcpServers"]["other"] == {
        "command": "other", "args": []}
    assert _read_toml_lexicon(codex_path) == want
    assert "[mcp_servers.other]" in codex_path.read_text(encoding="utf-8")
    assert json.loads(cursor_path.read_text(encoding="utf-8"))[
        "mcpServers"]["lexicon"] == want
    # Stale Claude entries reconcile via remove-then-add (plain add
    # exits when the server already exists).
    calls = _claude_calls(env)
    assert len(calls) == 2
    assert calls[0][1:] == [
        "mcp", "remove", "lexicon", "--scope", "user"]
    assert calls[1][1:] == [
        "mcp", "add", "lexicon", "--scope", "user", "--",
        "lexicon", "--root", new, "mcp",
    ]


def test_setup_agent_claude_real_shape_is_noop(
    setup_env, capsys, monkeypatch
):
    """Entries with real ``type``/``env`` keys still count as configured."""
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    local = env["tmp"] / "agent-real-shape"
    init_vault(local, "agent-real-shape")
    claude_path, _, _ = _agent_paths(env["home"])
    vault = os.path.abspath(str(local))
    claude_path.write_text(
        json.dumps({
            "mcpServers": {
                "lexicon": {
                    "type": "stdio",
                    "command": "lexicon",
                    "args": ["--root", vault, "mcp"],
                    "env": {},
                },
                "other": {"command": "other", "args": []},
            },
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    before = claude_path.read_bytes()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "agent_claude")["status"] == "ok"
    assert claude_path.read_bytes() == before
    assert not Path(f"{claude_path}.lexicon-bak").exists()
    assert _claude_calls(env) == []


def test_setup_agent_claude_real_shape_stale_is_reconciled(
    setup_env, capsys, monkeypatch
):
    """A real-shaped entry for another vault updates via remove+add."""
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    old_vault = env["tmp"] / "agent-real-old"
    init_vault(old_vault, "agent-real-old")
    new_vault = env["tmp"] / "agent-real-new"
    init_vault(new_vault, "agent-real-new")
    claude_path, _, _ = _agent_paths(env["home"])
    old = os.path.abspath(str(old_vault))
    claude_path.write_text(
        json.dumps({"mcpServers": {
            "lexicon": {
                "type": "stdio",
                "command": "lexicon",
                "args": ["--root", old, "mcp"],
                "env": {},
            },
            "other": {"command": "other", "args": []}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    before = claude_path.read_bytes()

    result, code = _run_setup_json(
        "--path", str(new_vault), "--no-index", "--no-timer",
        "--agent", "claude", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "agent_claude")["status"] == "changed"
    assert Path(f"{claude_path}.lexicon-bak").read_bytes() == before
    new = os.path.abspath(str(new_vault))
    data = json.loads(claude_path.read_text(encoding="utf-8"))
    entry = data["mcpServers"]["lexicon"]
    assert entry["command"] == "lexicon"
    assert entry["args"] == ["--root", new, "mcp"]
    assert data["mcpServers"]["other"] == {
        "command": "other", "args": []}
    calls = _claude_calls(env)
    assert len(calls) == 2
    assert calls[0][1:4] == ["mcp", "remove", "lexicon"]
    assert calls[1][1:3] == ["mcp", "add"]

    # Repeat is a no-op (the fresh entry matches by command/args).
    second, code = _run_setup_json(
        "--path", str(new_vault), "--no-index", "--no-timer",
        "--agent", "claude", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "agent_claude")["status"] == "ok"
    assert len(_claude_calls(env)) == 2


def test_setup_agent_claude_config_dir_registers_there(
    setup_env, capsys, monkeypatch
):
    """With CLAUDE_CONFIG_DIR, setup reads/writes/backups that location."""
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    local = env["tmp"] / "agent-config-dir"
    init_vault(local, "agent-config-dir")
    config_dir = env["tmp"] / "claude-cfg"
    config_dir.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))
    config_path = config_dir / ".claude.json"
    home_path = env["home"] / ".claude.json"
    # A stale HOME entry must be ignored while the override is set.
    home_path.write_text(
        json.dumps({"mcpServers": {
            "lexicon": {"command": "lexicon",
                        "args": ["--root", "/stale", "mcp"]}}}) + "\n",
        encoding="utf-8",
    )
    home_before = home_path.read_bytes()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "agent_claude")["status"] == "changed"
    vault = os.path.abspath(str(local))
    data = json.loads(config_path.read_text(encoding="utf-8"))
    assert data["mcpServers"]["lexicon"] == {
        "command": "lexicon", "args": ["--root", vault, "mcp"]}
    assert home_path.read_bytes() == home_before
    assert not Path(f"{home_path}.lexicon-bak").exists()
    assert not Path(f"{config_path}.lexicon-bak").exists()
    assert len(_claude_calls(env)) == 1

    # Repeat is a no-op against the config-dir file.
    before = config_path.read_bytes()
    second, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "agent_claude")["status"] == "ok"
    assert config_path.read_bytes() == before
    assert len(_claude_calls(env)) == 1


def test_setup_agent_claude_config_dir_existing_is_recognized(
    setup_env, capsys, monkeypatch
):
    """A matching config-dir entry is a no-op; HOME is never backed up."""
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _install_fake_claude(env, monkeypatch)
    local = env["tmp"] / "agent-config-hit"
    init_vault(local, "agent-config-hit")
    config_dir = env["tmp"] / "claude-cfg-hit"
    config_dir.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config_dir))
    config_path = config_dir / ".claude.json"
    vault = os.path.abspath(str(local))
    config_path.write_text(
        json.dumps({"mcpServers": {
            "lexicon": {
                "type": "stdio",
                "command": "lexicon",
                "args": ["--root", vault, "mcp"],
                "env": {},
            },
            "other": {"command": "other", "args": []}}}, indent=2) + "\n",
        encoding="utf-8",
    )
    before = config_path.read_bytes()
    home_path = env["home"] / ".claude.json"

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "claude", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "agent_claude")["status"] == "ok"
    assert config_path.read_bytes() == before
    assert not home_path.exists()
    assert not Path(f"{config_path}.lexicon-bak").exists()
    assert _claude_calls(env) == []


def test_setup_agent_codex_commented_header_is_replaced(
    setup_env, capsys, monkeypatch
):
    """A stale ``[mcp_servers.lexicon] # comment`` table updates cleanly."""
    import tomllib

    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "agent-codex-comment"
    init_vault(local, "agent-codex-comment")
    _, codex_path, _ = _agent_paths(env["home"])
    codex_path.parent.mkdir(parents=True, exist_ok=True)
    codex_path.write_text(
        'model = "o3"\n'
        "\n"
        "[mcp_servers.lexicon] # existing server\n"
        'command = "lexicon"\n'
        'args = ["--root", "/stale/vault", "mcp"]\n'
        "\n"
        "[mcp_servers.other]\n"
        'command = "other"\n'
        "args = []\n",
        encoding="utf-8",
    )
    before = codex_path.read_bytes()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "codex", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "agent_codex")["status"] == "changed"
    assert Path(f"{codex_path}.lexicon-bak").read_bytes() == before
    text = codex_path.read_text(encoding="utf-8")
    # The proposed file parses: no duplicate-table error.
    data = tomllib.loads(text)
    vault = os.path.abspath(str(local))
    assert data["mcp_servers"]["lexicon"] == {
        "command": "lexicon", "args": ["--root", vault, "mcp"]}
    assert data["mcp_servers"]["other"] == {
        "command": "other", "args": []}
    assert data["model"] == "o3"
    assert len([
        line for line in text.splitlines()
        if line.strip().startswith("[mcp_servers.lexicon")
    ]) == 1

    # Repeat is byte-stable.
    after = codex_path.read_bytes()
    second, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "codex", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "agent_codex")["status"] == "ok"
    assert codex_path.read_bytes() == after


def test_setup_agent_cursor_real_shape_is_noop(
    setup_env, capsys, monkeypatch
):
    """Entries with real ``type``/``env`` keys still count as configured."""
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "agent-cursor-real-shape"
    init_vault(local, "agent-cursor-real-shape")
    _, _, cursor_path = _agent_paths(env["home"])
    vault = os.path.abspath(str(local))
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    cursor_path.write_text(
        json.dumps({
            "mcpServers": {
                "lexicon": {
                    "type": "stdio",
                    "command": "lexicon",
                    "args": ["--root", vault, "mcp"],
                    "env": {},
                },
                "other": {"command": "other", "args": []},
            },
            "otherTop": True,
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    before = cursor_path.read_bytes()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "cursor", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "agent_cursor")["status"] == "ok"
    assert cursor_path.read_bytes() == before
    assert not Path(f"{cursor_path}.lexicon-bak").exists()


def test_setup_agent_cursor_real_shape_stale_merges_preserving_extras(
    setup_env, capsys, monkeypatch
):
    """A stale real-shaped entry updates command/args and keeps extras."""
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    old_vault = env["tmp"] / "agent-cursor-real-old"
    init_vault(old_vault, "agent-cursor-real-old")
    new_vault = env["tmp"] / "agent-cursor-real-new"
    init_vault(new_vault, "agent-cursor-real-new")
    _, _, cursor_path = _agent_paths(env["home"])
    old = os.path.abspath(str(old_vault))
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    cursor_path.write_text(
        json.dumps({
            "mcpServers": {
                "lexicon": {
                    "type": "stdio",
                    "command": "lexicon",
                    "args": ["--root", old, "mcp"],
                    "env": {"LEXICON_EXTRA": "keep"},
                    "customField": "keep-me",
                },
                "other": {"command": "other", "args": []},
            },
            "otherTop": True,
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    before = cursor_path.read_bytes()

    result, code = _run_setup_json(
        "--path", str(new_vault), "--no-index", "--no-timer",
        "--agent", "cursor", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "agent_cursor")["status"] == "changed"
    assert Path(f"{cursor_path}.lexicon-bak").read_bytes() == before
    new = os.path.abspath(str(new_vault))
    data = json.loads(cursor_path.read_text(encoding="utf-8"))
    entry = data["mcpServers"]["lexicon"]
    assert entry["command"] == "lexicon"
    assert entry["args"] == ["--root", new, "mcp"]
    assert entry["type"] == "stdio"
    assert entry["env"] == {"LEXICON_EXTRA": "keep"}
    assert entry["customField"] == "keep-me"
    assert data["mcpServers"]["other"] == {
        "command": "other", "args": []}
    assert data["otherTop"] is True

    # Repeat is a byte-stable no-op (matching command/args plus extras).
    after = cursor_path.read_bytes()
    second, code = _run_setup_json(
        "--path", str(new_vault), "--no-index", "--no-timer",
        "--agent", "cursor", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "agent_cursor")["status"] == "ok"
    assert cursor_path.read_bytes() == after


def test_setup_agent_cursor_missing_servers_key_is_created(
    setup_env, capsys, monkeypatch
):
    """A config without ``mcpServers`` gains the lexicon server."""
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    local = env["tmp"] / "agent-cursor-no-servers"
    init_vault(local, "agent-cursor-no-servers")
    _, _, cursor_path = _agent_paths(env["home"])
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    cursor_path.write_text(
        json.dumps({"otherTop": True}, indent=2) + "\n", encoding="utf-8"
    )
    before = cursor_path.read_bytes()

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--agent", "cursor", capsys=capsys,
    )
    assert code == 0
    assert _step(result, "agent_cursor")["status"] == "changed"
    assert Path(f"{cursor_path}.lexicon-bak").read_bytes() == before
    vault = os.path.abspath(str(local))
    data = json.loads(cursor_path.read_text(encoding="utf-8"))
    assert data["otherTop"] is True
    assert data["mcpServers"]["lexicon"] == {
        "command": "lexicon", "args": ["--root", vault, "mcp"]}


# Audio plugin (--with audio)


def _fake_uv_audio() -> str:
    return (
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "log = os.environ.get('FAKE_UV_LOG')\n"
        "if log:\n"
        "    Path(log).parent.mkdir(parents=True, exist_ok=True)\n"
        "    with open(log, 'a', encoding='utf-8') as fh:\n"
        "        fh.write(json.dumps(sys.argv) + '\\n')\n"
        "mode = os.environ.get('FAKE_UV_MODE') or 'ok'\n"
        "if mode == 'fail':\n"
        "    print('fake-uv: install boom', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "if (\n"
        "    mode == 'ok'\n"
        "    and len(sys.argv) == 4\n"
        "    and sys.argv[1:3] == ['tool', 'install']\n"
        "    and (target := os.environ.get('FAKE_AUDIO_TARGET_DIR'))\n"
        "):\n"
        "    stub = Path(target) / 'audio-transcribe'\n"
        "    stub.write_text(\n"
        "        '#!/bin/sh\\n'\n"
        "        'if [ \"$1\" = \"--version\" ]; then echo'\n"
        "        ' \"audio-transcribe 9.9.9 (installed)\"; fi\\n',\n"
        "        encoding='utf-8')\n"
        "    stub.chmod(0o755)\n"
        "    print(f'fake-uv: installed {sys.argv[3]}')\n"
        "    sys.exit(0)\n"
        "# 'noverify' and anything unexpected: success without a binary.\n"
        "print('fake-uv: ok')\n"
        "sys.exit(0)\n"
    )


def _hide_audio_transcribe(monkeypatch, directory: Path) -> None:
    """Resolve audio-transcribe only from the test bin dir (hermetic)."""
    real_which = shutil.which

    def fake_which(name: str, *args, **kwargs):
        if name == "audio-transcribe":
            candidate = directory / "audio-transcribe"
            return str(candidate) if candidate.is_file() else None
        return real_which(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", fake_which)


def _uv_calls(path: Path) -> list:
    if not path.is_file():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_setup_with_audio_installs_via_uv_and_repeats(
    setup_env, capsys, monkeypatch
):
    from lexicon.plugins import audio as audio_mod

    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _write_exe(env["bin"] / "uv", _fake_uv_audio())
    _hide_audio_transcribe(monkeypatch, env["bin"])
    monkeypatch.delenv("AUDIO_TRANSCRIBE_BIN", raising=False)
    uv_log = env["tmp"] / "uv.log"
    monkeypatch.setenv("FAKE_UV_LOG", str(uv_log))
    monkeypatch.setenv("FAKE_AUDIO_TARGET_DIR", str(env["bin"]))
    local = env["tmp"] / "audio-vault"
    init_vault(local, "audio-vault")

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--with", "audio", capsys=capsys,
    )
    assert code == 0
    step = _step(result, "plugin_audio")
    assert step["status"] == "changed"
    assert "installed audio-transcribe at" in step["detail"]
    assert "lexicon audio transcribe" in step["detail"]
    calls = _uv_calls(uv_log)
    assert len(calls) == 1
    assert calls[0][1:] == ["tool", "install", audio_mod.processor_spec()]
    assert "git+" in calls[0][3] and "#subdirectory=" in calls[0][3]

    second, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--with", "audio", capsys=capsys,
    )
    assert code == 0
    assert _step(second, "plugin_audio")["status"] == "ok"
    assert _uv_calls(uv_log) == calls


def test_setup_with_audio_dry_run_writes_nothing(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _write_exe(env["bin"] / "uv", _fake_uv_audio())
    _hide_audio_transcribe(monkeypatch, env["bin"])
    monkeypatch.delenv("AUDIO_TRANSCRIBE_BIN", raising=False)
    uv_log = env["tmp"] / "uv.log"
    monkeypatch.setenv("FAKE_UV_LOG", str(uv_log))
    monkeypatch.setenv("FAKE_AUDIO_TARGET_DIR", str(env["bin"]))
    local = env["tmp"] / "audio-dry-vault"
    init_vault(local, "audio-dry-vault")
    before_home = _tree(env["home"])
    before_config = _tree(env["config"])
    before_cache = _tree(env["cache"])

    dry, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer", "--dry-run",
        "--with", "audio", capsys=capsys,
    )
    assert code == 0
    step = _step(dry, "plugin_audio")
    assert step["status"] == "changed"
    assert "would install" in step["detail"]
    assert "via uv" in step["detail"]
    assert _uv_calls(uv_log) == []
    assert not (env["bin"] / "audio-transcribe").exists()
    assert _tree(env["home"]) == before_home
    assert _tree(env["config"]) == before_config
    assert _tree(env["cache"]) == before_cache


def test_setup_with_audio_present_is_ok_without_uv(
    setup_env, capsys, monkeypatch
):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _write_exe(env["bin"] / "audio-transcribe", "#!/bin/sh\necho ok\n")
    _hide_audio_transcribe(monkeypatch, env["bin"])
    monkeypatch.delenv("AUDIO_TRANSCRIBE_BIN", raising=False)
    real_which = shutil.which

    def no_uv(name: str, *args, **kwargs):
        if name == "uv":
            return None
        return real_which(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", no_uv)
    local = env["tmp"] / "audio-present-vault"
    init_vault(local, "audio-present-vault")

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--with", "audio", capsys=capsys,
    )
    assert code == 0
    step = _step(result, "plugin_audio")
    assert step["status"] == "ok"
    assert "audio-transcribe at" in step["detail"]


def test_setup_with_audio_fails_without_uv(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _hide_audio_transcribe(monkeypatch, env["bin"])
    monkeypatch.delenv("AUDIO_TRANSCRIBE_BIN", raising=False)
    real_which = shutil.which

    def no_uv(name: str, *args, **kwargs):
        if name == "uv":
            return None
        return real_which(name, *args, **kwargs)

    monkeypatch.setattr(shutil, "which", no_uv)
    local = env["tmp"] / "audio-nouv-vault"
    init_vault(local, "audio-nouv-vault")

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--with", "audio", capsys=capsys,
    )
    assert code == 1
    step = _step(result, "plugin_audio")
    assert step["status"] == "fail"
    assert "uv not found" in step["detail"]
    assert "astral.sh/uv" in step["fix"]

    macos = setup_mod.check_plugin_audio(platform="darwin")
    assert macos["status"] == "fail"
    assert "brew install uv" in macos["fix"]


def test_setup_with_audio_install_failure(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _write_exe(env["bin"] / "uv", _fake_uv_audio())
    _hide_audio_transcribe(monkeypatch, env["bin"])
    monkeypatch.delenv("AUDIO_TRANSCRIBE_BIN", raising=False)
    monkeypatch.setenv("FAKE_UV_MODE", "fail")
    monkeypatch.setenv("FAKE_UV_LOG", str(env["tmp"] / "uv.log"))
    monkeypatch.setenv("FAKE_AUDIO_TARGET_DIR", str(env["bin"]))
    local = env["tmp"] / "audio-fail-vault"
    init_vault(local, "audio-fail-vault")

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--with", "audio", capsys=capsys,
    )
    assert code == 1
    step = _step(result, "plugin_audio")
    assert step["status"] == "fail"
    assert "fake-uv: install boom" in step["detail"]


def test_setup_with_audio_verify_failure(setup_env, capsys, monkeypatch):
    env = setup_env
    _install_basics(env)
    _use_fake_qmd_env(env, monkeypatch)
    _write_exe(env["bin"] / "uv", _fake_uv_audio())
    _hide_audio_transcribe(monkeypatch, env["bin"])
    monkeypatch.delenv("AUDIO_TRANSCRIBE_BIN", raising=False)
    monkeypatch.setenv("FAKE_UV_MODE", "noverify")
    monkeypatch.setenv("FAKE_UV_LOG", str(env["tmp"] / "uv.log"))
    monkeypatch.setenv("FAKE_AUDIO_TARGET_DIR", str(env["bin"]))
    local = env["tmp"] / "audio-noverify-vault"
    init_vault(local, "audio-noverify-vault")

    result, code = _run_setup_json(
        "--path", str(local), "--no-index", "--no-timer",
        "--with", "audio", capsys=capsys,
    )
    assert code == 1
    step = _step(result, "plugin_audio")
    assert step["status"] == "fail"
    assert "verify failed" in step["detail"]
