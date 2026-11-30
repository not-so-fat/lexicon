#!/usr/bin/env python3
"""Fake QMD binary for tests. Records argv/env and returns canned JSON.

Environment:
  FAKE_QMD_LOG: append one JSON object per call
    {argv, qmd_config_dir, xdg_cache_home}.
  FAKE_QMD_CANNED: JSON file mapping collection name -> list of hit dicts,
    returned by the ``search`` subcommand.
  FAKE_QMD_VERSION: version string for ``--version`` (default "2.9.0").
  FAKE_QMD_FAIL: when set to a subcommand name, that subcommand exits 1.

``update`` emulates real QMD by creating ``$XDG_CACHE_HOME/qmd/index.sqlite``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def _log(argv: list[str]) -> None:
    log_path = os.environ.get("FAKE_QMD_LOG")
    if not log_path:
        return
    entry = {
        "argv": argv,
        "qmd_config_dir": os.environ.get("QMD_CONFIG_DIR"),
        "xdg_cache_home": os.environ.get("XDG_CACHE_HOME"),
    }
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def _canned() -> dict:
    path = os.environ.get("FAKE_QMD_CANNED")
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def main() -> int:
    argv = sys.argv[1:]
    _log(argv)
    if not argv:
        print("fake-qmd: missing subcommand", file=sys.stderr)
        return 1
    verb = argv[0]
    if os.environ.get("FAKE_QMD_FAIL") == verb:
        print(f"fake-qmd: {verb} failed on purpose", file=sys.stderr)
        return 1
    if verb == "--version":
        print(os.environ.get("FAKE_QMD_VERSION", "2.9.0"))
        return 0
    if verb == "update":
        cache = os.environ.get("XDG_CACHE_HOME", "")
        target = Path(cache) / "qmd" / "index.sqlite"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch(exist_ok=True)
        return 0
    if verb in ("search", "query"):
        collection = None
        count = 10
        args = argv[1:]
        pos = 0
        while pos < len(args):
            if args[pos] == "-c" and pos + 1 < len(args):
                collection = args[pos + 1]
                pos += 2
            elif args[pos] == "-n" and pos + 1 < len(args):
                try:
                    count = int(args[pos + 1])
                except ValueError:
                    count = 10
                pos += 2
            else:
                pos += 1
        hits = _canned().get(collection, [])
        print(json.dumps(hits[:count]))
        return 0
    print(f"fake-qmd: unknown subcommand {verb}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
