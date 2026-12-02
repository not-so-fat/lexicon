"""Release prepare/finish logic on temp git repos (no network, no gh)."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RELEASE_PY = ROOT / "scripts" / "release.py"

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is required")

PYPROJECT = """\
[project]
name = "lexicon-kb"
dynamic = ["version"]

[tool.setuptools.dynamic]
version = {attr = "lexicon.__version__"}
"""

CHANGELOG_HEAD = "# Changelog\n\n## [Unreleased]\n\n"

INSTALL_SH_TEMPLATE = """\
#!/bin/sh
set -eu

LEXICON_VERSION="{version}"
"""


def load_release():
    spec = importlib.util.spec_from_file_location("release_util", RELEASE_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git_run(root: Path, *args: str) -> str:
    proc = subprocess.run(
        [
            "git",
            "-c",
            "user.email=test@example.com",
            "-c",
            "user.name=test",
            *args,
        ],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"git {' '.join(args)}: {proc.stderr}"
    return proc.stdout.strip()


def make_repo(base: Path, *, version: str = "0.1.0", section: bool = True) -> Path:
    """A clean main checkout with a local bare remote (offline)."""
    root = base / "repo"
    (root / "src" / "lexicon").mkdir(parents=True)
    (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (root / "src" / "lexicon" / "__init__.py").write_text(
        f'__version__ = "{version}"\n', encoding="utf-8"
    )
    changelog = CHANGELOG_HEAD
    if section:
        changelog += f"## [{version}] - 2026-12-01\n\nEarlier release.\n"
    (root / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    (root / "install.sh").write_text(
        INSTALL_SH_TEMPLATE.format(version=version), encoding="utf-8"
    )
    git_run(root, "init", "-b", "main", "-q", ".")
    # Persistent local identity: release.py runs plain `git commit` / `git tag`,
    # which fail on machines without a global git identity (e.g. CI runners).
    git_run(root, "config", "user.email", "test@example.com")
    git_run(root, "config", "user.name", "test")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-qm", "seed")
    remote = base / "remote.git"
    git_run(base, "init", "--bare", "-q", str(remote))
    git_run(root, "remote", "add", "origin", str(remote))
    git_run(root, "push", "-qu", "origin", "main")
    return root


def forbid_gh(monkeypatch: pytest.MonkeyPatch, release) -> None:
    def _no_gh(root: Path, *args: str) -> str:
        raise AssertionError(f"gh must not run in tests: {args}")

    monkeypatch.setattr(release, "gh", _no_gh)


def remote_refs(root: Path) -> str:
    return git_run(root, "ls-remote", "origin")


@needs_git
def test_prepare_dry_first_release_without_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = load_release()
    forbid_gh(monkeypatch, release)
    root = make_repo(tmp_path, section=False)

    target = release.cmd_prepare(
        root, "0.1.0", "first packaged release", dry=True, run_validation_steps=False
    )

    assert target == "0.1.0"
    assert git_run(root, "branch", "--show-current") == "release/0.1.0"
    assert git_run(root, "log", "-1", "--format=%s").startswith("Ship 0.1.0: ")
    assert "## [0.1.0]" in (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "release/0.1.0" not in remote_refs(root)


@needs_git
def test_prepare_cli_dry_run_without_tags(tmp_path: Path) -> None:
    root = make_repo(tmp_path, section=False)
    env = dict(os.environ)
    env["LEXICON_RELEASE_SKIP_VALIDATION"] = "1"
    proc = subprocess.run(
        [
            sys.executable,
            str(RELEASE_PY),
            "--root",
            str(root),
            "prepare",
            "0.1.0",
            "--summary",
            "first packaged release",
            "--dry",
        ],
        capture_output=True,
        text=True,
        env=env,
    )
    assert proc.returncode == 0, proc.stderr
    assert git_run(root, "branch", "--show-current") == "release/0.1.0"
    assert "release/0.1.0" not in remote_refs(root)


@needs_git
def test_prepare_dry_bump_after_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = load_release()
    forbid_gh(monkeypatch, release)
    root = make_repo(tmp_path)
    git_run(root, "tag", "v0.1.0")
    (root / "notes.txt").write_text("more work\n", encoding="utf-8")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-qm", "more work")
    git_run(root, "push", "-q", "origin", "main")

    target = release.cmd_prepare(
        root, "patch", "bug fixes", dry=True, run_validation_steps=False
    )

    assert target == "0.1.1"
    init = root / "src" / "lexicon" / "__init__.py"
    assert '__version__ = "0.1.1"' in init.read_text(encoding="utf-8")
    assert "## [0.1.1]" in (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert git_run(root, "branch", "--show-current") == "release/0.1.1"


@needs_git
def test_prepare_refuses_empty_range_after_tag(tmp_path: Path) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    git_run(root, "tag", "v0.1.0")
    with pytest.raises(release.ReleaseError, match="empty range"):
        release.cmd_prepare(
            root, "patch", "nothing new", dry=True, run_validation_steps=False
        )


@needs_git
def test_prepare_refuses_same_version_when_tagged(tmp_path: Path) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    git_run(root, "tag", "v0.1.0")
    with pytest.raises(release.ReleaseError, match="already current"):
        release.cmd_prepare(
            root, "0.1.0", "re-release", dry=True, run_validation_steps=False
        )


@needs_git
def test_prepare_requires_clean_main(tmp_path: Path) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    (root / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    with pytest.raises(release.ReleaseError, match="not clean"):
        release.cmd_prepare(
            root, "patch", "dirty", dry=True, run_validation_steps=False
        )
    git_run(root, "checkout", "-qb", "feature")
    with pytest.raises(release.ReleaseError, match="must run from"):
        release.cmd_prepare(
            root, "patch", "wrong branch", dry=True, run_validation_steps=False
        )


@needs_git
def test_finish_requires_release_branch(tmp_path: Path) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    with pytest.raises(release.ReleaseError, match="release/X.Y.Z"):
        release.cmd_finish(root)


@needs_git
def test_finish_resumes_when_pr_already_merged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    git_run(root, "checkout", "-qb", "release/0.1.0")
    (root / "notes.txt").write_text("ship\n", encoding="utf-8")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-qm", "Ship 0.1.0: first")
    oid = git_run(root, "rev-parse", "HEAD")
    calls: list[tuple[str, ...]] = []

    def _gh(root_arg: Path, *args: str) -> str:
        calls.append(args)
        if args[:2] == ("pr", "view") and "mergeCommit" in args:
            return oid
        if args[:2] == ("pr", "view") and "number" in args:
            return "7"
        if args[:2] == ("pr", "view"):
            return "MERGED"
        raise AssertionError(f"unexpected gh call: {args}")

    monkeypatch.setattr(release, "gh", _gh)

    assert release.cmd_finish(root) == "0.1.0"
    assert git_run(root, "branch", "--show-current") == "main"
    assert git_run(root, "rev-parse", "v0.1.0^{}") == oid
    assert "refs/tags/v0.1.0" in remote_refs(root)
    assert any("checks" in args for args in calls) is False


@needs_git
def test_finish_merges_open_pr_then_tags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    git_run(root, "checkout", "-qb", "release/0.1.1")
    (root / "notes.txt").write_text("ship\n", encoding="utf-8")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-qm", "Ship 0.1.1: fixes")
    calls: list[tuple[str, ...]] = []

    def _gh(root_arg: Path, *args: str) -> str:
        calls.append(args)
        if args[:2] == ("pr", "view") and "mergeCommit" in args:
            return git_run(root, "rev-parse", "origin/main")
        if args[:2] == ("pr", "view") and "number" in args:
            return "8"
        if args[:2] == ("pr", "view"):
            return "OPEN"
        if args[:2] == ("pr", "checks"):
            return ""
        if args[:2] == ("pr", "merge"):
            return ""
        raise AssertionError(f"unexpected gh call: {args}")

    monkeypatch.setattr(release, "gh", _gh)

    assert release.cmd_finish(root) == "0.1.1"
    assert ("pr", "checks", "--watch") in calls
    assert ("pr", "merge", "--squash") in calls
    assert "refs/tags/v0.1.1" in remote_refs(root)


@needs_git
def test_finish_tags_merge_commit_not_later_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    git_run(root, "checkout", "-qb", "release/0.1.1")
    (root / "notes.txt").write_text("ship\n", encoding="utf-8")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-qm", "Ship 0.1.1: fixes")
    # Simulate the squash merge landing on main, then an unrelated commit.
    git_run(root, "checkout", "-q", "main")
    (root / "merge.txt").write_text("squash merge\n", encoding="utf-8")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-qm", "Ship 0.1.1: fixes (#7)")
    merge_oid = git_run(root, "rev-parse", "HEAD")
    git_run(root, "push", "-q", "origin", "main")
    (root / "later.txt").write_text("later\n", encoding="utf-8")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-qm", "unrelated later commit")
    git_run(root, "push", "-q", "origin", "main")
    assert git_run(root, "rev-parse", "origin/main") != merge_oid
    git_run(root, "checkout", "-q", "release/0.1.1")
    queried_branch: list[str] = []

    def _gh(root_arg: Path, *args: str) -> str:
        if args[:2] == ("pr", "view") and "mergeCommit" in args:
            queried_branch.append(git_run(root, "branch", "--show-current"))
            assert "7" in args, f"mergeCommit query must name the PR: {args}"
            return merge_oid
        if args[:2] == ("pr", "view") and "number" in args:
            return "7"
        if args[:2] == ("pr", "view"):
            return "MERGED"
        raise AssertionError(f"unexpected gh call: {args}")

    monkeypatch.setattr(release, "gh", _gh)

    assert release.cmd_finish(root) == "0.1.1"
    assert queried_branch == ["release/0.1.1"]
    assert git_run(root, "rev-list", "-n", "1", "v0.1.1") == merge_oid
    assert "refs/tags/v0.1.1" in remote_refs(root)


@needs_git
def test_finish_refuses_existing_tag_at_wrong_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    git_run(root, "checkout", "-qb", "release/0.1.0")
    (root / "notes.txt").write_text("ship\n", encoding="utf-8")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-qm", "Ship 0.1.0: first")
    oid = git_run(root, "rev-parse", "HEAD")
    wrong = git_run(root, "rev-parse", "main")
    assert wrong != oid
    git_run(root, "tag", "-a", "v0.1.0", "-m", "v0.1.0", wrong)

    def _gh(root_arg: Path, *args: str) -> str:
        if args[:2] == ("pr", "view") and "mergeCommit" in args:
            return oid
        if args[:2] == ("pr", "view") and "number" in args:
            return "7"
        if args[:2] == ("pr", "view"):
            return "MERGED"
        raise AssertionError(f"unexpected gh call: {args}")

    monkeypatch.setattr(release, "gh", _gh)

    with pytest.raises(release.ReleaseError, match="already exists"):
        release.cmd_finish(root)
    assert "refs/tags/v0.1.0" not in remote_refs(root)


@needs_git
def test_finish_reuses_matching_existing_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    git_run(root, "checkout", "-qb", "release/0.1.0")
    (root / "notes.txt").write_text("ship\n", encoding="utf-8")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-qm", "Ship 0.1.0: first")
    oid = git_run(root, "rev-parse", "HEAD")
    git_run(root, "tag", "-a", "v0.1.0", "-m", "v0.1.0", oid)

    def _gh(root_arg: Path, *args: str) -> str:
        if args[:2] == ("pr", "view") and "mergeCommit" in args:
            return oid
        if args[:2] == ("pr", "view") and "number" in args:
            return "7"
        if args[:2] == ("pr", "view"):
            return "MERGED"
        raise AssertionError(f"unexpected gh call: {args}")

    monkeypatch.setattr(release, "gh", _gh)

    assert release.cmd_finish(root) == "0.1.0"
    assert git_run(root, "rev-list", "-n", "1", "v0.1.0") == oid
    assert "refs/tags/v0.1.0" in remote_refs(root)


@needs_git
def test_finish_refuses_without_merge_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    git_run(root, "checkout", "-qb", "release/0.1.0")
    (root / "notes.txt").write_text("ship\n", encoding="utf-8")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-qm", "Ship 0.1.0: first")

    def _gh(root_arg: Path, *args: str) -> str:
        if args[:2] == ("pr", "view") and "mergeCommit" in args:
            return "null"
        if args[:2] == ("pr", "view") and "number" in args:
            return "7"
        if args[:2] == ("pr", "view"):
            return "MERGED"
        raise AssertionError(f"unexpected gh call: {args}")

    monkeypatch.setattr(release, "gh", _gh)

    with pytest.raises(release.ReleaseError, match="refusing to tag"):
        release.cmd_finish(root)
    assert git_run(root, "tag", "--list", "v0.1.0") == ""


@needs_git
def test_check_fails_on_install_sh_drift(tmp_path: Path) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    (root / "install.sh").write_text(
        INSTALL_SH_TEMPLATE.format(version="0.9.9"), encoding="utf-8"
    )
    errors = release.check_tree(root)
    assert any("install.sh" in error for error in errors)


@needs_git
def test_check_passes_with_matching_install_sh_pin(tmp_path: Path) -> None:
    release = load_release()
    root = make_repo(tmp_path)
    assert release.check_tree(root) == []


@needs_git
def test_prepare_dry_rewrites_install_sh_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = load_release()
    forbid_gh(monkeypatch, release)
    root = make_repo(tmp_path)
    git_run(root, "tag", "v0.1.0")
    (root / "notes.txt").write_text("more work\n", encoding="utf-8")
    git_run(root, "add", "-A")
    git_run(root, "commit", "-qm", "more work")
    git_run(root, "push", "-q", "origin", "main")

    target = release.cmd_prepare(
        root, "0.1.1", "pin rewrite", dry=True, run_validation_steps=False
    )

    assert target == "0.1.1"
    install_sh = (root / "install.sh").read_text(encoding="utf-8")
    assert 'LEXICON_VERSION="0.1.1"' in install_sh
