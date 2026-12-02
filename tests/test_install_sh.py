"""install.sh: uv bootstrap, legacy migration, source order, arg forwarding.

Runs the real ``install.sh`` with ``sh`` against a temp HOME and fake
binaries: a ``uv`` that records argv (install failures driven by a
``FAKE_UV_FAIL`` substring match), a ``lexicon`` launcher that records its
argv, and a ``curl`` that serves a stub uv installer.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lexicon import __version__ as VERSION

ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = ROOT / "install.sh"
UV_INSTALL_URL = "https://astral.sh/uv/install.sh"
REPO = "https://github.com/not-so-fat/lexicon"

PYPI_SPEC = f"lexicon-kb=={VERSION}"
TAG_SPEC = f"lexicon-kb @ git+{REPO}@v{VERSION}"


def _write_exe(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _fake_uv_src() -> str:
    return (
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "log = os.environ.get('FAKE_UV_LOG')\n"
        "if log:\n"
        "    Path(log).parent.mkdir(parents=True, exist_ok=True)\n"
        "    with open(log, 'a', encoding='utf-8') as fh:\n"
        "        fh.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "args = sys.argv[1:]\n"
        "fail = os.environ.get('FAKE_UV_FAIL', '')\n"
        "if fail and fail in ' '.join(args):\n"
        "    print(f'fake-uv: no match ({fail!r})', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "if args[:2] == ['tool', 'list']:\n"
        "    print(os.environ.get('FAKE_UV_TOOLS', ''))\n"
        "    sys.exit(0)\n"
        "if args[:2] == ['tool', 'dir']:\n"
        "    print(os.environ.get('FAKE_UV_BIN', ''))\n"
        "    sys.exit(0)\n"
        "sys.exit(0)\n"
    )


def _fake_launcher_src() -> str:
    return (
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "log = os.environ['FAKE_LAUNCHER_LOG']\n"
        "Path(log).parent.mkdir(parents=True, exist_ok=True)\n"
        "with open(log, 'a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print('fake-lexicon: setup complete')\n"
    )


def _fake_curl_src() -> str:
    return (
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "log = os.environ.get('FAKE_CURL_LOG')\n"
        "if log:\n"
        "    Path(log).parent.mkdir(parents=True, exist_ok=True)\n"
        "    with open(log, 'a', encoding='utf-8') as fh:\n"
        "        fh.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "args = sys.argv[1:]\n"
        "out = args[args.index('-o') + 1] if '-o' in args else None\n"
        "home = os.environ['HOME']\n"
        "template = os.environ['FAKE_UV_TEMPLATE']\n"
        "installer = (\n"
        "    '#!/bin/sh\\nset -eu\\n'\n"
        f"    f'mkdir -p \"{{home}}/.local/bin\"\\n'\n"
        f"    f'cp \"{{template}}\" \"{{home}}/.local/bin/uv\"\\n'\n"
        f"    f'chmod +x \"{{home}}/.local/bin/uv\"\\n'\n"
        ")\n"
        "if out is None:\n"
        "    sys.stdout.write(installer)\n"
        "else:\n"
        "    Path(out).write_text(installer, encoding='utf-8')\n"
    )


def _read_calls(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def _script_path(fake_bin: Path) -> str:
    """PATH for install.sh: fake bin first, then system dirs without a uv."""
    kept = [str(fake_bin)]
    for entry in ("/usr/bin", "/bin"):
        if entry in kept:
            continue
        if (Path(entry) / "uv").exists():
            continue
        kept.append(entry)
    system = kept[1:]
    assert any((Path(e) / "uname").exists() for e in system), "no uname on test PATH"
    assert not any((Path(e) / "uv").exists() for e in system), "real uv leaks into test PATH"
    return os.pathsep.join(kept)


class _Harness:
    """Temp HOME + fake bin + argv logs; ``uv`` on PATH unless removed."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.home = tmp_path / "home"
        (self.home / ".local" / "bin").mkdir(parents=True)
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.work = tmp_path / "work"
        self.work.mkdir()
        (tmp_path / "tmp").mkdir()
        self.uvbin = tmp_path / "uvbin"
        self.uvbin.mkdir()
        self.uv_log = tmp_path / "uv.log"
        self.launcher_log = tmp_path / "launcher.log"
        self.curl_log = tmp_path / "curl.log"
        self.uv_template = _write_exe(tmp_path / "fake_uv.py", _fake_uv_src())
        self.bin_uv = self.bin / "uv"
        shutil.copy(self.uv_template, self.bin_uv)
        self.bin_uv.chmod(0o755)
        _write_exe(self.uvbin / "lexicon", _fake_launcher_src())
        self.tools = ""
        self.fail = ""
        self.path = _script_path(self.bin)

    def install_curl(self) -> None:
        _write_exe(self.bin / "curl", _fake_curl_src())

    def env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            {
                "HOME": str(self.home),
                "PATH": self.path,
                "TMPDIR": str(self.tmp / "tmp"),
                "FAKE_UV_LOG": str(self.uv_log),
                "FAKE_UV_BIN": str(self.uvbin),
                "FAKE_UV_TOOLS": self.tools,
                "FAKE_UV_FAIL": self.fail,
                "FAKE_LAUNCHER_LOG": str(self.launcher_log),
                "FAKE_CURL_LOG": str(self.curl_log),
                "FAKE_UV_TEMPLATE": str(self.uv_template),
            }
        )
        env.pop("LEXICON_SOURCE", None)
        env.pop("LEXICON_REF", None)
        if extra:
            env.update(extra)
        return env

    def run(
        self,
        *args: str,
        sh: str = "sh",
        extra: dict[str, str] | None = None,
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sh, str(INSTALL_SH), *args],
            capture_output=True,
            text=True,
            env=self.env(extra),
            cwd=str(cwd or self.work),
        )

    def uv_calls(self) -> list[list[str]]:
        return _read_calls(self.uv_log)

    def launcher_calls(self) -> list[list[str]]:
        return _read_calls(self.launcher_log)

    def curl_calls(self) -> list[list[str]]:
        return _read_calls(self.curl_log)


@pytest.fixture
def harness(tmp_path: Path) -> _Harness:
    return _Harness(tmp_path)


def _installs(harness: _Harness) -> list[list[str]]:
    return [call for call in harness.uv_calls() if call[:2] == ["tool", "install"]]


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_help_exits_zero_without_calling_uv(harness: _Harness, flag: str) -> None:
    harness.bin_uv.unlink()
    proc = harness.run(flag)
    assert proc.returncode == 0, proc.stderr
    assert "Usage:" in proc.stdout
    assert "raw.githubusercontent.com/not-so-fat/lexicon/main/install.sh" in proc.stdout
    assert "LEXICON_SOURCE" in proc.stdout
    assert "LEXICON_REF" in proc.stdout
    assert not harness.uv_log.exists()
    assert not harness.curl_log.exists()


def test_help_among_other_args_still_exits_zero(harness: _Harness) -> None:
    harness.bin_uv.unlink()
    proc = harness.run("--vault", "x", "--help", "--path", "y")
    assert proc.returncode == 0, proc.stderr
    assert not harness.uv_log.exists()


def test_default_pypi_install_forwards_args_verbatim(harness: _Harness) -> None:
    proc = harness.run("--vault", "file:///tmp/x y.git", "--path", "/tmp/a b")
    assert proc.returncode == 0, proc.stderr
    assert harness.uv_calls() == [
        ["tool", "list"],
        ["tool", "install", "--python", "3.12", PYPI_SPEC],
        ["tool", "dir", "--bin"],
    ]
    assert harness.launcher_calls() == [
        ["setup", "--vault", "file:///tmp/x y.git", "--path", "/tmp/a b"]
    ]


def test_uv_reused_from_home_local_bin(harness: _Harness) -> None:
    harness.bin_uv.unlink()
    target = harness.home / ".local" / "bin" / "uv"
    shutil.copy(harness.uv_template, target)
    target.chmod(0o755)
    proc = harness.run("--vault", "v", "--path", "p")
    assert proc.returncode == 0, proc.stderr
    assert f"using uv: {target}" in proc.stdout
    assert harness.uv_calls() == [
        ["tool", "list"],
        ["tool", "install", "--python", "3.12", PYPI_SPEC],
        ["tool", "dir", "--bin"],
    ]
    assert not harness.curl_log.exists()


def test_uv_missing_installs_via_official_installer(harness: _Harness) -> None:
    harness.bin_uv.unlink()
    harness.install_curl()
    proc = harness.run("--vault", "v", "--path", "p")
    assert proc.returncode == 0, proc.stderr
    curl_calls = harness.curl_calls()
    assert len(curl_calls) == 1
    assert UV_INSTALL_URL in curl_calls[0]
    assert (harness.home / ".local" / "bin" / "uv").is_file()
    assert harness.uv_calls() == [
        ["tool", "list"],
        ["tool", "install", "--python", "3.12", PYPI_SPEC],
        ["tool", "dir", "--bin"],
    ]
    assert harness.launcher_calls() == [["setup", "--vault", "v", "--path", "p"]]


def test_legacy_uv_tool_uninstalled_first(harness: _Harness) -> None:
    harness.tools = "lexicon 0.0.9\n- lexicon"
    proc = harness.run()
    assert proc.returncode == 0, proc.stderr
    assert harness.uv_calls() == [
        ["tool", "list"],
        ["tool", "uninstall", "lexicon"],
        ["tool", "install", "--python", "3.12", PYPI_SPEC],
        ["tool", "dir", "--bin"],
    ]
    assert "legacy" in proc.stdout.lower()
    assert harness.launcher_calls() == [["setup"]]


def test_similar_tool_names_are_not_uninstalled(harness: _Harness) -> None:
    harness.tools = "lexicon-kb 0.1.0\n- lexicon\nlexicon2 1.0\n- lexicon2"
    proc = harness.run()
    assert proc.returncode == 0, proc.stderr
    assert ["tool", "uninstall", "lexicon"] not in harness.uv_calls()


def test_pypi_failure_falls_back_to_git_tag(harness: _Harness) -> None:
    harness.fail = PYPI_SPEC
    proc = harness.run("--vault", "v")
    assert proc.returncode == 0, proc.stderr
    assert harness.uv_calls() == [
        ["tool", "list"],
        ["tool", "install", "--python", "3.12", PYPI_SPEC],
        ["tool", "install", "--python", "3.12", TAG_SPEC],
        ["tool", "dir", "--bin"],
    ]
    assert harness.launcher_calls() == [["setup", "--vault", "v"]]


def test_git_tag_failure_suggests_lexicon_ref(harness: _Harness) -> None:
    harness.fail = "lexicon-kb"
    proc = harness.run()
    assert proc.returncode != 0
    assert "LEXICON_REF=main" in proc.stderr
    assert _installs(harness) == [
        ["tool", "install", "--python", "3.12", PYPI_SPEC],
        ["tool", "install", "--python", "3.12", TAG_SPEC],
    ]
    assert harness.launcher_calls() == []


def test_lexicon_source_directory(harness: _Harness) -> None:
    src = harness.tmp / "checkout"
    src.mkdir()
    proc = harness.run("--vault", "v", extra={"LEXICON_SOURCE": str(src)})
    assert proc.returncode == 0, proc.stderr
    assert _installs(harness) == [
        ["tool", "install", "--force", "--python", "3.12", f"lexicon-kb @ file://{src}"]
    ]
    assert harness.launcher_calls() == [["setup", "--vault", "v"]]


def test_lexicon_source_relative_directory_resolves_absolute(harness: _Harness) -> None:
    (harness.work / "checkout").mkdir()
    proc = harness.run(extra={"LEXICON_SOURCE": "checkout"})
    assert proc.returncode == 0, proc.stderr
    expected = f"lexicon-kb @ file://{harness.work}/checkout"
    assert _installs(harness) == [["tool", "install", "--force", "--python", "3.12", expected]]


def test_lexicon_source_spec_passed_verbatim(harness: _Harness) -> None:
    spec = "lexicon-kb @ git+https://example.com/fork.git@feature/x"
    proc = harness.run(extra={"LEXICON_SOURCE": spec})
    assert proc.returncode == 0, proc.stderr
    assert _installs(harness) == [["tool", "install", "--force", "--python", "3.12", spec]]


def test_lexicon_ref_override(harness: _Harness) -> None:
    proc = harness.run(extra={"LEXICON_REF": "main"})
    assert proc.returncode == 0, proc.stderr
    assert _installs(harness) == [
        ["tool", "install", "--force", "--python", "3.12", f"lexicon-kb @ git+{REPO}@main"]
    ]


def test_lexicon_source_beats_ref(harness: _Harness) -> None:
    spec = "lexicon-kb==0.2.0"
    proc = harness.run(extra={"LEXICON_SOURCE": spec, "LEXICON_REF": "main"})
    assert proc.returncode == 0, proc.stderr
    assert _installs(harness) == [["tool", "install", "--force", "--python", "3.12", spec]]


def test_install_sh_parses_under_sh() -> None:
    proc = subprocess.run(["sh", "-n", str(INSTALL_SH)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("dash") is None, reason="dash is required")
def test_install_sh_parses_under_dash() -> None:
    proc = subprocess.run(["dash", "-n", str(INSTALL_SH)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.skipif(shutil.which("dash") is None, reason="dash is required")
def test_default_flow_runs_under_dash(harness: _Harness) -> None:
    proc = harness.run("--vault", "v", "--path", "p", sh="dash")
    assert proc.returncode == 0, proc.stderr
    assert harness.uv_calls() == [
        ["tool", "list"],
        ["tool", "install", "--python", "3.12", PYPI_SPEC],
        ["tool", "dir", "--bin"],
    ]
    assert harness.launcher_calls() == [["setup", "--vault", "v", "--path", "p"]]


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck is required")
def test_install_sh_shellcheck_clean() -> None:
    proc = subprocess.run(
        ["shellcheck", "-s", "sh", str(INSTALL_SH)], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
