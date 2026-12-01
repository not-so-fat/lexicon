#!/usr/bin/env python3
"""HiDock ingestion plugin for Lexicon (optional).

Converts hinotes_organizer Markdown output into transcript capture records
and feeds them to the engine. The plugin owns device access (via the
organizer) and the vendor format; the engine owns paths, validation, dedupe
of stored notes, and indexing.

Two-host flow (device host and vault host may differ):

  python3 plugins/hidock/lexicon_hidock.py export --organizer-output DIR --out DIR
  python3 plugins/hidock/lexicon_hidock.py capture-dir DIR [--root PATH]

  `export` runs on the device-connected host. It reads hinotes_organizer
  Markdown output from DIR (outside the vault) and writes one record JSON
  per recording to --out. Move that directory to any host, then
  `capture-dir` captures every record file through `lexicon capture`.

One-host flow (device and vault on the same machine):

  python3 plugins/hidock/lexicon_hidock.py run [--limit N] [--root PATH]

  Runs the organizer into a temp output directory, then exports and
  captures. Requires HIDOCK_ORGANIZER_ROOT (and optionally HIDOCK_CONFIG)
  in the environment.

Each recording becomes one record::

  {"kind": "transcript", "origin": "hidock", "stable_id": <signature or file hash>,
   "timestamp": <ISO>?, "title": <title>, "body": <markdown>}

`stable_id` is the recording signature from the organizer frontmatter when
present, else a hash of the file name. Notes land under
`Sources/Transcripts/HiDock/`; rerunning dedupes through the engine.

Stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

ORIGIN = "hidock"

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(PLUGIN_DIR))

FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---", re.DOTALL)
DATE_RE = re.compile(r"^(\d{4})[/-](\d{2})[/-](\d{2})")


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    if len(value) >= 2 and value.startswith("'") and value.endswith("'"):
        return value[1:-1]
    return value


def split_frontmatter(text: str) -> tuple[dict, str]:
    """Split organizer Markdown into (frontmatter dict, body)."""
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    fields: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, value = line.partition(":")
        if not sep or not key.strip():
            continue
        fields[key.strip()] = _strip_quotes(value)
    return fields, text[match.end():]


def stable_id_for(basename: str, fields: dict) -> str:
    """Recording signature when present, else a filename hash."""
    signature = (fields.get("signature") or "").strip()
    if signature:
        return signature
    digest = hashlib.sha256(basename.encode("utf-8")).hexdigest()[:16]
    return f"file-{digest}"


def timestamp_for(date_raw: str) -> str | None:
    """Normalize an organizer date to an ISO timestamp, or None."""
    match = DATE_RE.match((date_raw or "").strip())
    if not match:
        return None
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}T00:00:00Z"


def build_record(basename: str, text: str) -> dict | None:
    """Build a transcript capture record from one organizer file."""
    fields, body = split_frontmatter(text)
    body = body.strip()
    if not body:
        return None
    stem = basename[:-3] if basename.endswith(".md") else basename
    record: dict = {
        "kind": "transcript",
        "origin": ORIGIN,
        "stable_id": stable_id_for(basename, fields),
        "title": (fields.get("title") or "").strip() or stem,
        "body": body + "\n",
    }
    timestamp = timestamp_for(fields.get("date") or "")
    if timestamp is not None:
        record["timestamp"] = timestamp
    return record


def export_records(organizer_output: str, out_dir: str) -> list[str]:
    """Write one record JSON per organizer Markdown file. Returns paths."""
    if not os.path.isdir(organizer_output):
        print(f"Organizer output is not a directory: {organizer_output}", file=sys.stderr)
        raise SystemExit(1)
    os.makedirs(out_dir, exist_ok=True)
    written: list[str] = []
    for name in sorted(os.listdir(organizer_output)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(organizer_output, name)
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as fh:
            record = build_record(name, fh.read())
        if record is None:
            print(f"warning: {name} has no body; skipping", file=sys.stderr)
            continue
        dest = os.path.join(out_dir, name[:-3] + ".json")
        with open(dest, "w", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        written.append(dest)
    print(f"Exported {len(written)} record(s) to {out_dir}", file=sys.stderr)
    return written


def _lexicon_env() -> dict:
    """Subprocess env where `python -m lexicon` resolves from this checkout.

    The plugin ships with the engine, so the checkout's `src/` always wins
    when present; otherwise fall back to whatever `lexicon` is installed.
    """
    env = dict(os.environ)
    src = os.path.join(REPO_ROOT, "src")
    if os.path.isdir(src):
        parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
        if not parts or parts[0] != src:
            parts.insert(0, src)
        env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def capture_file(path: str, root: str | None) -> tuple[bool, str]:
    """Capture one record file through `lexicon capture`."""
    cmd = [sys.executable, "-m", "lexicon"]
    if root:
        cmd += ["--root", root]
    cmd += [
        "capture",
        "--kind",
        "transcript",
        "--origin",
        ORIGIN,
        "--format",
        "record",
        "--input",
        path,
    ]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, env=_lexicon_env()
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode == 0, output.strip()


def capture_dir(records_dir: str, root: str | None) -> int:
    """Capture every record JSON in DIR through the engine."""
    if not os.path.isdir(records_dir):
        print(f"Records directory not found: {records_dir}", file=sys.stderr)
        return 1
    names = sorted(
        name
        for name in os.listdir(records_dir)
        if name.endswith(".json")
        and os.path.isfile(os.path.join(records_dir, name))
    )
    if not names:
        print(f"No record files in {records_dir}.", file=sys.stderr)
        return 0
    failures = 0
    for name in names:
        ok, output = capture_file(os.path.join(records_dir, name), root)
        if output:
            print(output)
        if not ok:
            failures += 1
    return 1 if failures else 0


def _resolve_organizer_root() -> str:
    root = (os.getenv("HIDOCK_ORGANIZER_ROOT") or "").strip()
    if not root:
        print(
            "Configuration error: set HIDOCK_ORGANIZER_ROOT to your "
            "hinotes_organizer checkout.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    root = os.path.expanduser(root)
    if not os.path.isdir(root):
        print(f"HIDOCK_ORGANIZER_ROOT is not a directory: {root}", file=sys.stderr)
        raise SystemExit(1)
    return root


def _resolve_config(organizer_root: str) -> str:
    config = (os.getenv("HIDOCK_CONFIG") or "").strip()
    if not config:
        config = os.path.join(organizer_root, "config.yaml")
    else:
        config = os.path.expanduser(config)
    if not os.path.isfile(config):
        print(f"Missing config: {config}", file=sys.stderr)
        print("Copy config.example.yaml to config.yaml in hinotes_organizer.", file=sys.stderr)
        raise SystemExit(1)
    return config


def _python_for_organizer(organizer_root: str) -> str:
    venv_python = os.path.join(organizer_root, ".venv", "bin", "python")
    if os.path.isfile(venv_python):
        return venv_python
    return sys.executable


def _write_temp_config(config_path: str, output_dir: str, dest_path: str) -> None:
    """Copy the organizer config with output.dir pointed at output_dir."""
    with open(config_path, encoding="utf-8") as fh:
        lines = fh.read().splitlines(keepends=True)
    in_output = False
    patched = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if re.match(r"^output\s*:", stripped):
            in_output = True
            continue
        if in_output:
            if stripped and not line.startswith((" ", "\t")) and not stripped.startswith("#"):
                break
            match = re.match(r"^(\s*)dir\s*:(.*)$", line)
            if match:
                lines[index] = f'{match.group(1)}dir: "{output_dir}"\n'
                patched = True
                break
    if not patched:
        print(
            f"Could not find output.dir in {config_path}; "
            "set output.dir in the organizer config.",
            file=sys.stderr,
        )
        raise SystemExit(1)
    with open(dest_path, "w", encoding="utf-8") as fh:
        fh.writelines(lines)


def run_pipeline(limit: int | None, root: str | None) -> int:
    """Run the organizer into a temp output, then export and capture."""
    organizer_root = _resolve_organizer_root()
    pipeline = os.path.join(organizer_root, "scripts", "pipeline.py")
    if not os.path.isfile(pipeline):
        print(f"Missing {pipeline}. Check HIDOCK_ORGANIZER_ROOT.", file=sys.stderr)
        return 1
    config = _resolve_config(organizer_root)

    with tempfile.TemporaryDirectory(prefix="lexicon-hidock-") as tmp:
        org_out = os.path.join(tmp, "organizer")
        records = os.path.join(tmp, "records")
        os.makedirs(org_out, exist_ok=True)
        temp_config = os.path.join(tmp, "config.yaml")
        _write_temp_config(config, org_out, temp_config)

        cmd = [
            _python_for_organizer(organizer_root),
            pipeline,
            "--config",
            temp_config,
            "run",
        ]
        if limit is not None:
            cmd.extend(["--limit", str(limit)])
        print(f"Running hinotes_organizer from {organizer_root}", file=sys.stderr)
        result = subprocess.run(cmd, cwd=organizer_root)
        if result.returncode != 0:
            return result.returncode

        export_records(org_out, records)
        return capture_dir(records, root)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="HiDock ingestion plugin for Lexicon.")
    sub = parser.add_subparsers(dest="command", required=True)
    export_p = sub.add_parser(
        "export", help="Convert organizer Markdown to record JSON files."
    )
    export_p.add_argument(
        "--organizer-output", required=True, help="Organizer Markdown dir (outside the vault)."
    )
    export_p.add_argument("--out", required=True, help="Record JSON output dir.")
    cap_p = sub.add_parser("capture-dir", help="Capture every record file in DIR.")
    cap_p.add_argument("dir", help="Record JSON directory")
    cap_p.add_argument("--root", default=None, help="Vault root for capture.")
    run_p = sub.add_parser("run", help="Run organizer, export, and capture.")
    run_p.add_argument("--limit", type=int, default=None, help="Max files per phase (testing)")
    run_p.add_argument("--root", default=None, help="Vault root for capture.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "export":
        export_records(args.organizer_output, args.out)
        return 0
    if args.command == "capture-dir":
        return capture_dir(args.dir, args.root)
    if args.command == "run":
        return run_pipeline(limit=args.limit, root=args.root)
    raise AssertionError(f"unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
