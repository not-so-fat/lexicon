"""Every ``lexicon`` command shown in the docs must exist on this branch.

Scans fenced code blocks in ``docs/*.md``, ``adapters/**``, and
``plugins/*/README.md`` for shell lines starting with ``lexicon ``, then
probes ``python -m lexicon <subcommand path> --help`` for each one, so no
documented subcommand can go missing.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _doc_files() -> list[Path]:
    files: list[Path] = sorted((ROOT / "docs").glob("*.md"))
    adapters = ROOT / "adapters"
    if adapters.is_dir():
        files.extend(sorted(p for p in adapters.rglob("*") if p.is_file()))
    files.extend(sorted((ROOT / "plugins").glob("*/README.md")))
    return files


def _fenced_lexicon_lines(path: Path) -> list[tuple[int, str]]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    found: list[tuple[int, str]] = []
    in_fence = False
    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            continue
        line = stripped
        if line.startswith("$ "):
            line = line[2:].strip()
        if line == "lexicon" or line.startswith("lexicon "):
            found.append((lineno, line))
    return found


def _subcommand_path(line: str) -> list[str]:
    try:
        tokens = shlex.split(line)
    except ValueError:
        tokens = line.split()
    assert tokens and tokens[0] == "lexicon"
    rest = tokens[1:]
    # Global flags may precede the subcommand; drop them and their values.
    filtered: list[str] = []
    skip_next = False
    for token in rest:
        if skip_next:
            skip_next = False
            continue
        if token == "--root":
            skip_next = True
            continue
        if token == "--json":
            continue
        filtered.append(token)
    path: list[str] = []
    for token in filtered:
        if token.startswith("-"):
            break
        path.append(token)
    return path


def test_documented_lexicon_subcommands_exist():
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    checked = 0
    failures: list[str] = []
    for path in _doc_files():
        for lineno, line in _fenced_lexicon_lines(path):
            subpath = _subcommand_path(line)
            probe = [sys.executable, "-m", "lexicon", *subpath, "--help"]
            proc = subprocess.run(
                probe, capture_output=True, text=True, cwd=ROOT, env=env, timeout=60
            )
            checked += 1
            if proc.returncode != 0:
                rel = path.relative_to(ROOT)
                failures.append(
                    f"{rel}:{lineno}: `{line}` -> "
                    f"`{' '.join(probe[2:])}` exited {proc.returncode}: "
                    f"{proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ''}"
                )
    assert checked > 0, "no fenced `lexicon` lines found in docs/adapters/plugins"
    assert not failures, "documented commands with no such subcommand:\n" + "\n".join(
        failures
    )
