#!/usr/bin/env python3
"""Fireflies ingestion plugin for Lexicon (optional).

Fetches Fireflies transcripts over GraphQL and feeds them to the engine as
transcript capture records. The plugin owns credentials, the vendor format,
and the fetch/dedupe rules; the engine owns paths, validation, dedupe of
stored notes, and indexing.

Usage:
  python3 plugins/fireflies/lexicon_fireflies.py fetch-date YYYY-MM-DD --account ACCOUNT [--emit-only] [--root PATH]
  python3 plugins/fireflies/lexicon_fireflies.py fetch ID --account ACCOUNT [--emit-only] [--root PATH]

  --emit-only  Print records as JSON Lines instead of capturing them.
  --root PATH  Vault root passed through to `lexicon capture`
               (otherwise the engine resolves LEXICON_ROOT or walks up).

Credentials (per account) come from the environment, or from
`${XDG_CONFIG_HOME:-~/.config}/lexicon/plugins/fireflies.env`:

  FIREFLIES_API_KEY_<account>=...
  EMAIL_<account>=...
  AREA_<account>=...        # optional default area hint

The plugin never reads credentials from the vault and never writes them
anywhere.

Fetch rules (kept from the original collector):
  * One transcript per logical meeting: same title plus a 15-minute time
    bucket. When several recordings exist, prefer the one whose
    organizer_email matches EMAIL_<account>; otherwise keep the first.
  * Meetings under 5 minutes are skipped.

Each transcript becomes one record::

  {"kind": "transcript", "origin": "fireflies", "stable_id": <id>,
   "timestamp": <ISO UTC>, "title": <title>, "area": <area>?,
   "account": <account>, "body": <markdown>}

Without --emit-only, each record is piped to::

  lexicon capture --kind transcript --origin fireflies --format record --input -

Notes land under `Sources/Transcripts/Fireflies/<account>/`.

Requires: requests (see requirements.txt).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

import requests

URL = "https://api.fireflies.ai/graphql"
ORIGIN = "fireflies"
MIN_DURATION_MIN = 5
TIME_BUCKET_MS = 15 * 60 * 1000

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(PLUGIN_DIR))


def plugin_env_path() -> str:
    """Config file holding credentials. Always outside any vault."""
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config"
    )
    return os.path.join(base, "lexicon", "plugins", "fireflies.env")


def load_plugin_env(path: str | None = None) -> None:
    """Load KEY=VALUE lines from the plugin env file without overriding."""
    path = path or plugin_env_path()
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def get_config(account: str) -> dict:
    """Env: FIREFLIES_API_KEY_<account>, EMAIL_<account>; optional AREA_<account> (PROJECT_<account> fallback)."""
    key = account.lower()
    area = (os.getenv(f"AREA_{key}") or os.getenv(f"PROJECT_{key}") or "").strip()
    return {
        "api_key": (os.getenv(f"FIREFLIES_API_KEY_{key}") or "").strip(),
        "email": (os.getenv(f"EMAIL_{key}") or "").strip(),
        "area": area,
        "name": key,
    }


def validate_config(config: dict, account: str) -> None:
    """Exit with a friendly message when required variables are missing."""
    key = config["name"]
    missing = []
    if not config["api_key"]:
        missing.append(f"FIREFLIES_API_KEY_{key}")
    if not config["email"]:
        missing.append(f"EMAIL_{key}")
    if not missing:
        return
    print(f"Configuration error for account '{account}':", file=sys.stderr)
    print("  Missing or empty: " + ", ".join(missing), file=sys.stderr)
    print(
        f"  Set them in the environment or in {plugin_env_path()} "
        "(see plugins/fireflies/README.md).",
        file=sys.stderr,
    )
    sys.exit(1)


def run_query(query: str, config: dict, variables: dict | None = None) -> dict:
    """POST one GraphQL query. Exits 1 on transport or API errors."""
    if not config["api_key"]:
        validate_config(config, config["name"])
    headers = {
        "Authorization": f"Bearer {config['api_key']}",
        "Content-Type": "application/json",
    }
    try:
        response = requests.post(
            URL, json={"query": query, "variables": variables}, headers=headers
        )
        body = (
            response.json()
            if response.headers.get("content-type", "").startswith("application/json")
            else {}
        )
        if not response.ok:
            err = body.get("errors", body) or response.text
            print(
                f"API request failed ({response.status_code} {response.reason}).",
                file=sys.stderr,
            )
            print(err, file=sys.stderr)
            if response.status_code in (401, 403):
                print(
                    f"Check that FIREFLIES_API_KEY_{config['name']} is correct "
                    "and not expired.",
                    file=sys.stderr,
                )
            sys.exit(1)
        return body.get("data", {})
    except requests.exceptions.RequestException as exc:
        print(f"FATAL: API request failed. {exc}", file=sys.stderr)
        sys.exit(1)


def parse_date(date_str: str) -> datetime:
    """Return datetime for date_str. Exit with friendly error if format is wrong."""
    if not date_str or not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str.strip()):
        print("Invalid date. Use YYYY-MM-DD (e.g. 2026-02-17).", file=sys.stderr)
        sys.exit(1)
    try:
        return datetime.strptime(date_str.strip(), "%Y-%m-%d")
    except ValueError:
        print(
            f"Invalid date '{date_str}'. Use YYYY-MM-DD (e.g. 2026-02-17).",
            file=sys.stderr,
        )
        sys.exit(1)


def dedup_transcripts(
    transcripts: list[dict],
    priority_email: str,
    min_duration_min: int = MIN_DURATION_MIN,
    time_bucket_ms: int = TIME_BUCKET_MS,
) -> tuple[list[dict], list[str]]:
    """
    One transcript per logical meeting (same title + same 15-min time bucket).
    Prefer the recording where organizer_email == priority_email; else first in group.
    Returns (chosen_transcripts, ignored_short_descriptions).
    """
    ignored = []
    grouped: dict[tuple, list[dict]] = {}
    for item in transcripts:
        if item.get("duration") is not None and item["duration"] < min_duration_min:
            ignored.append(f"{item['title']} ({item['duration']} min)")
            continue
        bucket = (item["date"] // time_bucket_ms) * time_bucket_ms
        key = (item["title"], bucket)
        grouped.setdefault(key, []).append(item)
    chosen = [
        next(
            (m for m in meetings if m.get("organizer_email") == priority_email),
            meetings[0],
        )
        for meetings in grouped.values()
    ]
    return chosen, ignored


def build_record(
    detail: dict, area: str, account: str = "personal"
) -> dict | None:
    """Build a transcript capture record from a full transcript object."""
    sentences = detail.get("sentences") or []
    lines = [
        f"{s.get('speaker_name', '')}: {s.get('text', '')}" for s in sentences
    ]
    body = "\n".join(lines).strip()
    if not body:
        return None
    timestamp = datetime.fromtimestamp(
        detail["date"] / 1000, tz=timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    record: dict = {
        "kind": "transcript",
        "origin": ORIGIN,
        "stable_id": detail["id"],
        "timestamp": timestamp,
        "title": detail["title"],
        "body": body,
        "account": account,
    }
    if area:
        record["area"] = area
    return record


def fetch_detail(meeting_id: str, config: dict) -> dict | None:
    """Fetch one full transcript by Fireflies ID. Returns the detail or None."""
    query = """
    query GetTranscript($id: String!) {
      transcript(id: $id) {
        id, title, date, participants, transcript_url
        sentences { speaker_name, text }
      }
    }
    """
    data = run_query(query, config, {"id": meeting_id})
    return data.get("transcript")


def list_for_date(date_str: str, config: dict) -> list[dict]:
    """List transcript summaries for a date (paginated past the 50-row cap)."""
    dt = parse_date(date_str)
    from_date = dt.replace(hour=0, minute=0, second=0, microsecond=0).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z"
    )
    to_date = dt.replace(hour=23, minute=59, second=59, microsecond=999000).strftime(
        "%Y-%m-%dT%H:%M:%S.000Z"
    )
    query = """
    query GetTranscripts($fromDate: DateTime, $toDate: DateTime, $limit: Int!, $skip: Int!) {
      transcripts(fromDate: $fromDate, toDate: $toDate, limit: $limit, skip: $skip) {
        id, title, date, organizer_email, duration, transcript_url
      }
    }
    """
    page_size = 50
    transcripts: list[dict] = []
    skip = 0
    while True:
        data = run_query(
            query,
            config,
            {
                "fromDate": from_date,
                "toDate": to_date,
                "limit": page_size,
                "skip": skip,
            },
        )
        batch = data.get("transcripts") or []
        transcripts.extend(batch)
        if len(batch) < page_size:
            break
        skip += page_size
    return transcripts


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


def capture_record(record: dict, root: str | None) -> tuple[bool, str]:
    """Pipe one record through `lexicon capture`. Returns (ok, output)."""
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
        "-",
    ]
    proc = subprocess.run(
        cmd,
        input=json.dumps(record),
        capture_output=True,
        text=True,
        env=_lexicon_env(),
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode == 0, output.strip()


def emit_or_capture(
    records: list[dict], *, emit_only: bool, root: str | None
) -> int:
    """Print records as JSON Lines, or capture each through the engine."""
    if emit_only:
        for record in records:
            print(json.dumps(record))
        return 0
    failures = 0
    for record in records:
        ok, output = capture_record(record, root)
        if output:
            print(output)
        if not ok:
            failures += 1
    return 1 if failures else 0


def fetch_date_command(
    date_str: str, config: dict, *, emit_only: bool, root: str | None
) -> int:
    """Fetch every transcript for a date, dedupe, and emit or capture records."""
    transcripts = list_for_date(date_str, config)
    chosen, ignored_short = dedup_transcripts(transcripts, config["email"])
    records: list[dict] = []
    skipped_empty = 0
    for target in chosen:
        detail = fetch_detail(target["id"], config)
        if detail is None:
            print(
                f"warning: transcript {target['id']} not found; skipping",
                file=sys.stderr,
            )
            continue
        record = build_record(detail, config["area"], config["name"])
        if record is None:
            skipped_empty += 1
            continue
        records.append(record)
    if ignored_short:
        print(
            f"Ignored {len(ignored_short)} short meeting(s): "
            + ", ".join(ignored_short),
            file=sys.stderr,
        )
    if skipped_empty:
        print(
            f"Skipped {skipped_empty} transcript(s) with no sentences.",
            file=sys.stderr,
        )
    return emit_or_capture(records, emit_only=emit_only, root=root)


def fetch_command(
    meeting_id: str, config: dict, *, emit_only: bool, root: str | None
) -> int:
    """Fetch one transcript by ID and emit or capture its record."""
    detail = fetch_detail(meeting_id, config)
    if detail is None:
        print(f"Transcript not found: {meeting_id}", file=sys.stderr)
        return 1
    record = build_record(detail, config["area"], config["name"])
    if record is None:
        print(f"Transcript {meeting_id} has no sentences.", file=sys.stderr)
        return 1
    return emit_or_capture([record], emit_only=emit_only, root=root)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fireflies ingestion plugin for Lexicon."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    date_p = sub.add_parser("fetch-date", help="Fetch transcripts for a date.")
    date_p.add_argument("date", help="YYYY-MM-DD")
    date_p.add_argument("--account", default="personal", help="Credential suffix.")
    date_p.add_argument(
        "--emit-only", action="store_true", help="Print JSON Lines, do not capture."
    )
    date_p.add_argument("--root", default=None, help="Vault root for capture.")
    fetch_p = sub.add_parser("fetch", help="Fetch one transcript by ID.")
    fetch_p.add_argument("id", help="Fireflies transcript ID")
    fetch_p.add_argument("--account", default="personal", help="Credential suffix.")
    fetch_p.add_argument(
        "--emit-only", action="store_true", help="Print JSON Lines, do not capture."
    )
    fetch_p.add_argument("--root", default=None, help="Vault root for capture.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    load_plugin_env()
    config = get_config(args.account)
    validate_config(config, args.account)
    if args.command == "fetch-date":
        return fetch_date_command(
            args.date, config, emit_only=args.emit_only, root=args.root
        )
    if args.command == "fetch":
        return fetch_command(
            args.id, config, emit_only=args.emit_only, root=args.root
        )
    raise AssertionError(f"unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
