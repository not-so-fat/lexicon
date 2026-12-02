#!/usr/bin/env python3
"""Repo-owned release script for the ``lexicon-kb`` distribution (stdlib only).

Each release phase is one command, run from the repository root::

    python3 scripts/release.py check
    python3 scripts/release.py prepare <patch|minor|major|X.Y.Z> --summary "<why>" [--dry]
    python3 scripts/release.py finish

``check`` passes only when the packaged version is single-sourced from
``lexicon.__version__``: ``pyproject.toml`` must take its version dynamically
from that attribute, ``CHANGELOG.md`` must carry a section for it, and every
registered version pin must agree with it.

``prepare`` cuts a ``release/X.Y.Z`` branch holding one ``Ship X.Y.Z: <why>``
commit, pushes it, and opens the release PR. ``finish`` waits for PR checks,
squash-merges the PR, and tags ``vX.Y.Z`` on the merge commit. Publishing is
owned by ``.github/workflows/release.yml`` on the tag push; this script never
publishes and never creates the GitHub Release.

Requires Python >= 3.11, git, and (for push/PR/merge steps) the ``gh`` CLI.
"""

from __future__ import annotations

import argparse
import datetime
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

INIT_REL = Path("src/lexicon/__init__.py")
PYPROJECT_REL = Path("pyproject.toml")
CHANGELOG_REL = Path("CHANGELOG.md")

INIT_VERSION_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"[ \t]*$', re.M)
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
RELEASE_BRANCH_RE = re.compile(r"^release/(\d+\.\d+\.\d+)$")

# Registered version pins: (relative path, regex with a (?P<v>...) group).
# ``check`` fails when the captured group differs from ``__version__`` and
# ``prepare`` rewrites the group to the new version. Later tickets register
# more pins here instead of scattering version strings.
PINNED_FILES: list[tuple[str, str]] = [
    ("install.sh", r'^LEXICON_VERSION="(?P<v>[^"]+)"$'),
]


class ReleaseError(Exception):
    """A release step refused to continue; the message names the cause."""


def run(
    cmd: list[str],
    *,
    cwd: Path,
    capture: bool = False,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run ``cmd`` in ``cwd``; raise ReleaseError (not CalledProcessError)."""
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            text=True,
            capture_output=capture,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ReleaseError(f"command not found: {cmd[0]} ({exc})") from exc
    if check and proc.returncode != 0:
        detail = (proc.stderr or "").strip() if capture else ""
        raise ReleaseError(
            f"command failed ({proc.returncode}): {' '.join(cmd)}"
            + (f": {detail}" if detail else "")
        )
    return proc


def git(root: Path, *args: str, capture: bool = True) -> str:
    """Run a git command; return stripped stdout."""
    proc = run(["git", *args], cwd=root, capture=capture)
    return (proc.stdout or "").strip()


def gh(root: Path, *args: str) -> str:
    """Run a gh command; return stripped stdout."""
    proc = run(["gh", *args], cwd=root, capture=True)
    return (proc.stdout or "").strip()


def read_version(root: Path) -> str:
    """Read the single-sourced version from ``src/lexicon/__init__.py``."""
    path = root / INIT_REL
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ReleaseError(f"missing version source: {INIT_REL}") from exc
    match = INIT_VERSION_RE.search(text)
    if match is None:
        raise ReleaseError(f"no __version__ assignment found in {INIT_REL}")
    if not VERSION_RE.match(match.group(1)):
        raise ReleaseError(f"malformed __version__ in {INIT_REL}: {match.group(1)!r}")
    return match.group(1)


def check_tree(root: Path) -> list[str]:
    """Return a list of version-drift errors (empty when the tree is clean)."""
    errors: list[str] = []
    try:
        version = read_version(root)
    except ReleaseError as exc:
        return [str(exc)]

    pyproject_path = root / PYPROJECT_REL
    try:
        with pyproject_path.open("rb") as handle:
            pyproject_data = tomllib.load(handle)
    except FileNotFoundError:
        errors.append(f"missing {PYPROJECT_REL}")
        pyproject_data = None
    except tomllib.TOMLDecodeError as exc:
        errors.append(f"{PYPROJECT_REL} is not valid TOML: {exc}")
        pyproject_data = None
    if pyproject_data is not None:
        project = pyproject_data.get("project", {})
        tool = pyproject_data.get("tool", {})
        setuptools = tool.get("setuptools", {}) if isinstance(tool, dict) else {}
        dynamic_table = (
            setuptools.get("dynamic", {}) if isinstance(setuptools, dict) else {}
        )
        version_attr = (
            dynamic_table.get("version") if isinstance(dynamic_table, dict) else None
        )
        dynamic_ok = (
            isinstance(project, dict)
            and isinstance(project.get("dynamic"), list)
            and "version" in project["dynamic"]
        )
        attr_ok = (
            isinstance(version_attr, dict)
            and version_attr.get("attr") == "lexicon.__version__"
        )
        static_ok = not (
            isinstance(project, dict) and "version" in project
        )
        if not (dynamic_ok and attr_ok and static_ok):
            errors.append(
                f"{PYPROJECT_REL} must take version dynamically from "
                'lexicon.__version__ (dynamic = ["version"] with '
                '[tool.setuptools.dynamic] version = {attr = '
                '"lexicon.__version__"}, no static version)'
            )

    changelog_path = root / CHANGELOG_REL
    try:
        changelog = changelog_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        errors.append(f"missing {CHANGELOG_REL}")
        changelog = ""
    section_re = re.compile(rf"^## \[{re.escape(version)}\]", re.M)
    if changelog and section_re.search(changelog) is None:
        errors.append(f"{CHANGELOG_REL} has no '## [{version}]' section")

    for rel, pattern in PINNED_FILES:
        pin_path = root / rel
        try:
            content = pin_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            errors.append(f"missing pinned file: {rel}")
            continue
        match = re.search(pattern, content, re.M)
        if match is None:
            errors.append(f"pinned file has no version match: {rel}")
        elif match.group("v") != version:
            errors.append(
                f"pinned file {rel} says {match.group('v')}, "
                f"expected {version} from {INIT_REL}"
            )
    return errors


def cmd_check(root: Path) -> int:
    errors = check_tree(root)
    if errors:
        for error in errors:
            print(f"release check failed: {error}", file=sys.stderr)
        return 1
    print(f"release check passed: lexicon-kb {read_version(root)}")
    return 0


def _version_tuple(version: str) -> tuple[int, int, int]:
    major, minor, patch = version.split(".")
    return (int(major), int(minor), int(patch))


def resolve_target(current: str, spec: str) -> str:
    """Resolve ``patch|minor|major|X.Y.Z`` against the current version."""
    if spec in ("patch", "minor", "major"):
        major, minor, patch = _version_tuple(current)
        if spec == "patch":
            return f"{major}.{minor}.{patch + 1}"
        if spec == "minor":
            return f"{major}.{minor + 1}.0"
        return f"{major + 1}.0.0"
    if not VERSION_RE.match(spec):
        raise ReleaseError(
            f"bad version spec {spec!r}: want patch|minor|major|X.Y.Z"
        )
    return spec


def previous_tag(root: Path) -> str | None:
    """Return the highest ``vX.Y.Z`` tag, or None when no tag exists yet."""
    out = git(root, "tag", "--list", "v*")
    tags = [line for line in out.splitlines() if TAG_RE.match(line.strip())]
    if not tags:
        return None
    tags.sort(key=lambda t: _version_tuple(t[1:]))
    return tags[-1]


def log_lines(root: Path, rev_range: str) -> list[str]:
    out = git(root, "log", rev_range, "--oneline", "--no-decorate")
    return [line for line in out.splitlines() if line.strip()]


def rewrite_version(root: Path, old: str, new: str) -> list[Path]:
    """Rewrite ``__version__`` and every registered pin; return touched files."""
    touched: list[Path] = []
    init_path = root / INIT_REL
    text = init_path.read_text(encoding="utf-8")
    updated, count = INIT_VERSION_RE.subn(f'__version__ = "{new}"', text, count=1)
    if count != 1:
        raise ReleaseError(f"cannot rewrite __version__ in {INIT_REL}")
    if updated != text:
        init_path.write_text(updated, encoding="utf-8")
    touched.append(init_path)
    for rel, pattern in PINNED_FILES:
        pin_path = root / rel
        content = pin_path.read_text(encoding="utf-8")
        match = re.search(pattern, content, re.M)
        if match is None or match.group("v") != old:
            raise ReleaseError(
                f"cannot rewrite pin in {rel}: expected version {old}"
            )
        start, end = match.span("v")
        pin_path.write_text(content[:start] + new + content[end:], encoding="utf-8")
        touched.append(pin_path)
    return touched


def update_changelog(
    root: Path, version: str, summary: str, lines: list[str]
) -> bool:
    """Insert the ``## [version]`` section; return False when already present."""
    path = root / CHANGELOG_REL
    text = path.read_text(encoding="utf-8")
    if re.search(rf"^## \[{re.escape(version)}\]", text, re.M) is not None:
        print(f"CHANGELOG already has a '## [{version}]' section; leaving it")
        return False
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    section = [f"## [{version}] - {today}", "", summary.strip(), ""]
    section.extend(f"- {line}" for line in lines)
    section.append("")
    block = "\n".join(section)
    match = re.search(r"^## \[\d+\.\d+\.\d+\]", text, re.M)
    if match is None:
        updated = text.rstrip("\n") + "\n\n" + block
    else:
        updated = text[: match.start()] + block + "\n" + text[match.start() :]
    path.write_text(updated, encoding="utf-8")
    return True


def run_validation(root: Path) -> None:
    """Run pytest, build sdist+wheel, and validate metadata with twine."""
    print(f"+ {sys.executable} -m pytest -q")
    run([sys.executable, "-m", "pytest", "-q"], cwd=root)
    dist = root / "dist"
    if dist.exists():
        shutil.rmtree(dist)
    print(f"+ {sys.executable} -m build")
    run([sys.executable, "-m", "build"], cwd=root)
    try:
        run(
            [sys.executable, "-m", "twine", "--version"],
            cwd=root,
            capture=True,
        )
    except ReleaseError:
        print("note: twine is not installed; skipping 'twine check dist/*'")
        return
    artifacts = sorted(str(p) for p in dist.iterdir())
    print(f"+ {sys.executable} -m twine check {' '.join(artifacts)}")
    run([sys.executable, "-m", "twine", "check", *artifacts], cwd=root)


def require_clean_main(root: Path) -> None:
    branch = git(root, "branch", "--show-current")
    if branch != "main":
        raise ReleaseError(
            f"prepare must run from a clean, up-to-date main (on {branch!r})"
        )
    if git(root, "status", "--porcelain"):
        raise ReleaseError("working tree is not clean; commit or stash first")
    git(root, "fetch", "origin", capture=False)
    head = git(root, "rev-parse", "HEAD")
    upstream = git(root, "rev-parse", "origin/main")
    if head != upstream:
        raise ReleaseError("main is not up to date with origin/main; pull first")


def cmd_prepare(
    root: Path,
    spec: str,
    summary: str,
    *,
    dry: bool = False,
    run_validation_steps: bool = True,
) -> str:
    """Cut ``release/X.Y.Z`` with one Ship commit; return the new version."""
    if not summary.strip():
        raise ReleaseError("prepare needs --summary \"<why this release>\"")
    require_clean_main(root)
    current = read_version(root)
    target = resolve_target(current, spec)
    prev = previous_tag(root)
    if target == current and prev is not None:
        raise ReleaseError(
            f"version {target} is already current (previous tag {prev}); "
            "versions change only in a Ship commit"
        )
    if prev is not None and _version_tuple(target) <= _version_tuple(prev[1:]):
        raise ReleaseError(
            f"target {target} is not newer than previous tag {prev}"
        )
    rev_range = f"{prev}..HEAD" if prev is not None else "HEAD"
    lines = log_lines(root, rev_range)
    if prev is not None and not lines:
        raise ReleaseError(
            f"empty range {prev}..HEAD: nothing to release "
            "(versions change only in a Ship commit)"
        )
    if prev is None:
        print(f"no v* tag yet; stubbing CHANGELOG from the whole history")

    rewrite_version(root, current, target)
    update_changelog(root, target, summary, lines)

    skip_env = os.environ.get("LEXICON_RELEASE_SKIP_VALIDATION", "")
    if run_validation_steps and not skip_env:
        run_validation(root)
    elif skip_env:
        print("note: LEXICON_RELEASE_SKIP_VALIDATION is set; skipping pytest/build")

    branch = f"release/{target}"
    message = f"Ship {target}: {summary.strip()}"
    git(root, "checkout", "-b", branch)
    stage = [str(INIT_REL), str(CHANGELOG_REL)]
    stage.extend(rel for rel, _ in PINNED_FILES)
    git(root, "add", "--", *stage)
    if git(root, "status", "--porcelain"):
        git(root, "commit", "-m", message)
    else:
        git(root, "commit", "--allow-empty", "-m", message)
    sha = git(root, "rev-parse", "--short", "HEAD")
    print(f"created {branch} with {sha}: {message}")
    if dry:
        print(f"dry run: skipping 'git push -u origin {branch}' and 'gh pr create'")
        return target
    git(root, "push", "-u", "origin", branch, capture=False)
    body_lines = [summary.strip(), "", f"Range: {rev_range}", ""]
    body_lines.extend(f"- {line}" for line in lines)
    gh(root, "pr", "create", "--title", message, "--body", "\n".join(body_lines))
    print(f"opened the release PR for {branch}")
    return target


def cmd_finish(root: Path) -> str:
    """Squash-merge the release PR and tag ``vX.Y.Z``; return the version."""
    branch = git(root, "branch", "--show-current")
    match = RELEASE_BRANCH_RE.match(branch)
    if match is None:
        raise ReleaseError(
            f"finish must run from a release/X.Y.Z branch (on {branch!r})"
        )
    version = match.group(1)
    tag = f"v{version}"

    state = gh(root, "pr", "view", "--json", "state", "--jq", ".state")
    try:
        pr_number = gh(root, "pr", "view", "--json", "number", "--jq", ".number")
    except ReleaseError:
        pr_number = ""
    if state == "MERGED":
        print("release PR is already merged; continuing at the tag step")
    else:
        print("+ gh pr checks --watch")
        gh(root, "pr", "checks", "--watch")
        print("+ gh pr merge --squash")
        gh(root, "pr", "merge", "--squash")
    # Resolve the merge commit while still on the release branch, where
    # `gh pr view` resolves the release PR. Tagging `origin/main` after the
    # checkout would tag whatever landed latest, not the release merge.
    if pr_number and pr_number != "null":
        view_args: tuple[str, ...] = (
            "pr",
            "view",
            pr_number,
            "--json",
            "mergeCommit",
            "--jq",
            ".mergeCommit.oid",
        )
    else:
        view_args = ("pr", "view", "--json", "mergeCommit", "--jq", ".mergeCommit.oid")
    try:
        oid = gh(root, *view_args)
    except ReleaseError:
        oid = ""
    if not oid or oid == "null":
        raise ReleaseError(
            "cannot resolve the release PR merge commit; refusing to tag "
            "origin/main (re-run finish once the merge commit is available)"
        )
    git(root, "checkout", "main")
    git(root, "pull", "--ff-only", "origin", "main", capture=False)

    # Bring a remote tag into view so a re-run verifies it instead of
    # duplicating it; ignore the fetch when the tag does not exist yet.
    run(["git", "fetch", "origin", "tag", tag], cwd=root, check=False)
    existing = git(root, "tag", "--list", tag)
    if existing == tag:
        actual = git(root, "rev-list", "-n", "1", tag)
        expected = git(root, "rev-parse", oid)
        if actual != expected:
            raise ReleaseError(
                f"tag {tag} already exists at {actual}, not the release "
                f"merge commit {expected}; refusing to push it"
            )
        print(f"tag {tag} already exists at {actual}; pushing it")
        git(root, "push", "origin", tag, capture=False)
        return version
    git(root, "tag", "-a", tag, "-m", tag, oid)
    git(root, "push", "origin", tag, capture=False)
    print(f"tagged {tag} on {oid[:12]}; release.yml publishes from the tag")
    return version


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="release.py", description="lexicon-kb release script (check/prepare/finish)"
    )
    parser.add_argument(
        "--root", default=".", help="repository root (default: current directory)"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="fail when version pins drift from __version__")
    prep = sub.add_parser("prepare", help="cut release/X.Y.Z and open the PR")
    prep.add_argument("spec", help="patch|minor|major|X.Y.Z")
    prep.add_argument("--summary", required=True, help="why this release exists")
    prep.add_argument(
        "--dry", action="store_true", help="do everything except push and PR"
    )
    sub.add_parser("finish", help="merge the PR and push the vX.Y.Z tag")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    root = Path(args.root).resolve()
    try:
        if args.command == "check":
            return cmd_check(root)
        if args.command == "prepare":
            cmd_prepare(root, args.spec, args.summary, dry=args.dry)
            return 0
        if args.command == "finish":
            cmd_finish(root)
            return 0
    except ReleaseError as exc:
        print(f"release {args.command} failed: {exc}", file=sys.stderr)
        return 1
    raise AssertionError(f"unknown command {args.command}")  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
