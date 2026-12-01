"""Version flag, dynamic version wiring, and release check on the tree."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from lexicon import __version__
from lexicon.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]
RELEASE_PY = ROOT / "scripts" / "release.py"

MINIMAL_TREE = ("pyproject.toml", "CHANGELOG.md", "src/lexicon/__init__.py")


def load_release():
    spec = importlib.util.spec_from_file_location("release_util", RELEASE_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def copy_minimal_tree(dest: Path) -> Path:
    for rel in MINIMAL_TREE:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, target)
    return dest


def run_check(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(RELEASE_PY), "check"],
        cwd=root,
        capture_output=True,
        text=True,
    )


def test_version_flag_prints_name_and_version(capsys: pytest.CaptureFixture) -> None:
    parser, _ = build_parser()
    with pytest.raises(SystemExit) as exc:
        parser.parse_args(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"lexicon {__version__}\n"


def test_version_flag_from_anywhere_without_vault(tmp_path: Path) -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    env.pop("LEXICON_ROOT", None)
    proc = subprocess.run(
        [sys.executable, "-m", "lexicon", "--version"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 0
    assert proc.stdout == f"lexicon {__version__}\n"


def test_pyproject_takes_version_dynamically() -> None:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'name = "lexicon-kb"' in text
    assert 'lexicon = "lexicon.cli:main"' in text
    assert __version__ not in text
    assert "lexicon.__version__" in text


def test_check_passes_on_tree() -> None:
    proc = run_check(ROOT)
    assert proc.returncode == 0, proc.stderr


def test_check_fails_on_changelog_drift(tmp_path: Path) -> None:
    root = copy_minimal_tree(tmp_path / "tree")
    changelog = root / "CHANGELOG.md"
    changelog.write_text(
        changelog.read_text(encoding="utf-8").replace(f"## [{__version__}]", "## [0.0.0]"),
        encoding="utf-8",
    )
    proc = run_check(root)
    assert proc.returncode == 1
    assert "CHANGELOG.md" in proc.stderr


def test_check_fails_on_static_pyproject_version(tmp_path: Path) -> None:
    root = copy_minimal_tree(tmp_path / "tree")
    pyproject = root / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace(
            'dynamic = ["version"]', f'version = "{__version__}"'
        ),
        encoding="utf-8",
    )
    proc = run_check(root)
    assert proc.returncode == 1
    assert "pyproject.toml" in proc.stderr


def test_check_rejects_dynamic_outside_project_table(tmp_path: Path) -> None:
    root = copy_minimal_tree(tmp_path / "tree")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "lexicon-kb"\n'
        "\n[tool.other]\n"
        'dynamic = ["version"]\n'
        'version = {attr = "lexicon.__version__"}\n',
        encoding="utf-8",
    )
    proc = run_check(root)
    assert proc.returncode == 1
    assert "pyproject.toml" in proc.stderr


def test_check_rejects_attr_outside_setuptools_dynamic(tmp_path: Path) -> None:
    root = copy_minimal_tree(tmp_path / "tree")
    (root / "pyproject.toml").write_text(
        '[project]\nname = "lexicon-kb"\ndynamic = ["version"]\n'
        "\n[tool.other]\n"
        'version = {attr = "lexicon.__version__"}\n',
        encoding="utf-8",
    )
    proc = run_check(root)
    assert proc.returncode == 1
    assert "pyproject.toml" in proc.stderr


def test_check_rejects_changelog_mention_without_heading(tmp_path: Path) -> None:
    root = copy_minimal_tree(tmp_path / "tree")
    changelog = root / "CHANGELOG.md"
    changelog.write_text(
        changelog.read_text(encoding="utf-8").replace(
            f"## [{__version__}]",
            f"notes mention ## [{__version__}] inline",
        ),
        encoding="utf-8",
    )
    proc = run_check(root)
    assert proc.returncode == 1
    assert "CHANGELOG.md" in proc.stderr


def test_check_rejects_indented_changelog_heading(tmp_path: Path) -> None:
    root = copy_minimal_tree(tmp_path / "tree")
    changelog = root / "CHANGELOG.md"
    changelog.write_text(
        changelog.read_text(encoding="utf-8").replace(
            f"## [{__version__}]", f"  ## [{__version__}]"
        ),
        encoding="utf-8",
    )
    proc = run_check(root)
    assert proc.returncode == 1
    assert "CHANGELOG.md" in proc.stderr


def test_check_fails_on_pin_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = load_release()
    root = copy_minimal_tree(tmp_path / "tree")
    (root / "pinned.txt").write_text('version = "9.9.9"\n', encoding="utf-8")
    monkeypatch.setattr(
        release, "PINNED_FILES", [("pinned.txt", r'version = "(?P<v>[^"]+)"')]
    )
    errors = release.check_tree(root)
    assert any("pinned.txt" in error for error in errors)
    (root / "pinned.txt").write_text(f'version = "{__version__}"\n', encoding="utf-8")
    assert release.check_tree(root) == []
