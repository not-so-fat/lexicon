"""HiDock ingestion plugin for Lexicon (optional).

Converts hinotes_organizer Markdown output into transcript capture records
and feeds them to the engine. The plugin owns device access (via the
organizer) and the vendor format; the engine owns paths, validation, dedupe
of stored notes, and indexing.

Two-host flow (device host and vault host may differ):

  lexicon hidock export --organizer-output DIR --out DIR
  lexicon hidock capture-dir DIR

  `export` runs on the device-connected host. It reads hinotes_organizer
  Markdown output from DIR (outside the vault) and writes one record JSON
  per recording to --out. Move that directory to any host, then
  `capture-dir` captures every record file through the engine.

One-host flow (device and vault on the same machine):

  lexicon hidock run [--limit N]

  Runs the organizer into a temp output directory, then exports and
  captures. Requires HIDOCK_ORGANIZER_ROOT (and optionally HIDOCK_CONFIG)
  in the environment.

The global --root selects the vault for capture (otherwise the engine
resolves LEXICON_ROOT or walks up).

Each recording becomes one record::

  {"kind": "transcript", "origin": "hidock", "stable_id": <signature or file hash>,
   "timestamp": <ISO>?, "title": <title>, "body": <markdown>}

`stable_id` is the recording signature from the organizer frontmatter when
present, else a hash of the file name. Notes land under
`Sources/Transcripts/HiDock/`; rerunning dedupes through the engine.

Stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from lexicon.capture import capture as engine_capture
from lexicon.commands import capture as capture_cmd
from lexicon.errors import LexiconError
from lexicon.vault import Vault

ORIGIN = "hidock"

#: Pipeline entry points inside the organizer checkout, legacy first.
#: Post-NOT-741 checkouts moved the script under ``src/``; older
#: checkouts keep ``scripts/pipeline.py``. Both take the same
#: ``--config <file> run [--limit N]`` arguments.
PIPELINE_CANDIDATES = (
    "scripts/pipeline.py",
    "src/hinotes_organizer/pipeline.py",
    "hinotes_organizer/pipeline.py",
)

#: Installed console scripts, used when no in-checkout pipeline exists.
ORGANIZER_CONSOLE_SCRIPTS = ("hinotes-organize", "hinotes_organizer")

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
        raise LexiconError(
            "not_found",
            f"Organizer output is not a directory: {organizer_output}",
        )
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


def capture_file(path: str, vault: Vault) -> tuple[bool, str]:
    """Capture one record file through the engine (in-process)."""
    try:
        with open(path, encoding="utf-8") as fh:
            raw = fh.read()
    except OSError as exc:
        return False, f"error [not_found]: cannot read {path}: {exc}"
    try:
        result = engine_capture(
            vault, kind="transcript", origin=ORIGIN, raw=raw, fmt="record"
        )
    except LexiconError as exc:
        return False, f"error [{exc.code}]: {exc.message}"
    return True, capture_cmd.render(result)


def capture_dir(records_dir: str, vault: Vault) -> int:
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
        ok, output = capture_file(os.path.join(records_dir, name), vault)
        if output:
            print(output)
        if not ok:
            failures += 1
    return 1 if failures else 0


def _resolve_organizer_root() -> str:
    root = (os.getenv("HIDOCK_ORGANIZER_ROOT") or "").strip()
    if not root:
        raise LexiconError(
            "missing_config",
            "Configuration error: set HIDOCK_ORGANIZER_ROOT to your "
            "hinotes_organizer checkout.",
        )
    root = os.path.expanduser(root)
    if not os.path.isdir(root):
        raise LexiconError(
            "not_found", f"HIDOCK_ORGANIZER_ROOT is not a directory: {root}"
        )
    return root


def _resolve_config(organizer_root: str) -> str:
    config = (os.getenv("HIDOCK_CONFIG") or "").strip()
    if not config:
        config = os.path.join(organizer_root, "config.yaml")
    else:
        config = os.path.expanduser(config)
    if not os.path.isfile(config):
        raise LexiconError(
            "not_found",
            f"Missing config: {config} "
            "(copy config.example.yaml to config.yaml in hinotes_organizer).",
        )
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
        raise LexiconError(
            "invalid_config",
            f"Could not find output.dir in {config_path}; "
            "set output.dir in the organizer config.",
        )
    with open(dest_path, "w", encoding="utf-8") as fh:
        fh.writelines(lines)


def resolve_pipeline_entry(organizer_root: str) -> list[str] | None:
    """Return the organizer pipeline argv prefix, or None when missing.

    Prefers the in-checkout pipeline (legacy ``scripts/pipeline.py``,
    then the post-NOT-741 ``src/`` layout) run with the checkout's venv
    Python, else an installed organizer console script on PATH.
    """
    for candidate in PIPELINE_CANDIDATES:
        pipeline = os.path.join(organizer_root, candidate)
        if os.path.isfile(pipeline):
            return [_python_for_organizer(organizer_root), pipeline]
    for script in ORGANIZER_CONSOLE_SCRIPTS:
        found = shutil.which(script)
        if found is not None:
            return [found]
    return None


def run_pipeline(limit: int | None, vault: Vault) -> int:
    """Run the organizer into a temp output, then export and capture."""
    organizer_root = _resolve_organizer_root()
    entry = resolve_pipeline_entry(organizer_root)
    if entry is None:
        tried = ", ".join(PIPELINE_CANDIDATES)
        scripts = " or ".join(ORGANIZER_CONSOLE_SCRIPTS)
        print(
            f"Missing organizer pipeline in {organizer_root}"
            f" (tried {tried}; {scripts} on PATH)."
            " Check HIDOCK_ORGANIZER_ROOT.",
            file=sys.stderr,
        )
        return 1
    config = _resolve_config(organizer_root)

    with tempfile.TemporaryDirectory(prefix="lexicon-hidock-") as tmp:
        org_out = os.path.join(tmp, "organizer")
        records = os.path.join(tmp, "records")
        os.makedirs(org_out, exist_ok=True)
        temp_config = os.path.join(tmp, "config.yaml")
        _write_temp_config(config, org_out, temp_config)

        cmd = [*entry, "--config", temp_config, "run"]
        if limit is not None:
            cmd.extend(["--limit", str(limit)])
        print(f"Running hinotes_organizer from {organizer_root}", file=sys.stderr)
        result = subprocess.run(cmd, cwd=organizer_root)
        if result.returncode != 0:
            return result.returncode

        export_records(org_out, records)
        return capture_dir(records, vault)
